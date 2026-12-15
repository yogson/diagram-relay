"""Read and edit draw.io diagrams using small JSON commands."""
import argparse
import base64
import errno
from contextlib import contextmanager
import hashlib
from html import escape
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET
import zlib

from relay import MAX_BYTES, read_snapshot, validate_diagram

ROOT_PAGE = "main"
GAP = 32
ID_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
STYLES = {
    "client": ("rounded=1;arcSize=42;fillColor=#F1F5F9;strokeColor=#64748B;", 130, 62),
    "service": ("rounded=1;fillColor=#DBEAFE;strokeColor=#2563EB;", 160, 62),
    "database": ("shape=cylinder3;boundedLbl=1;fillColor=#EDE9FE;strokeColor=#6D28D9;", 150, 88),
    "cache": ("shape=process;fillColor=#FFE4E6;strokeColor=#BE123C;", 150, 72),
    "queue": ("shape=process;fillColor=#FEF3C7;strokeColor=#B45309;", 150, 72),
}
CELL_STYLE = "html=1;whiteSpace=wrap;fontColor=#172033;fontSize=14;strokeWidth=1.5;"
EDGE_STYLE = "edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;"


class EditError(ValueError):
    def __init__(self, message, code="invalid_edit", **details):
        super().__init__(message)
        self.code = code
        self.details = details


class LabelParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "div"}:
            self.parts.append(" ")


def xml_root(source):
    if "<!DOCTYPE" in source:
        raise EditError("Document type declarations are unsupported", "invalid_diagram")
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    return ET.fromstring(source, parser=parser)


class Document:
    def __init__(self, xml):
        self.root = xml_root(xml)
        if self.root.tag == "mxGraphModel":
            self.pages = {ROOT_PAGE: self.root}
        else:
            self.pages = {}
            for index, page in enumerate(self.root.findall("diagram"), 1):
                page_id = page.get("id") or f"page-{index}"
                if page_id in self.pages:
                    raise EditError(f"Duplicate page ID {page_id!r}", "invalid_diagram")
                self.pages[page_id] = page

    def model(self, page_id):
        if page_id not in self.pages:
            raise EditError(f"Unknown page {page_id!r}", "unknown_page", pages=list(self.pages))
        page = self.pages[page_id]
        if page.tag == "mxGraphModel":
            return Page(page, page, False)
        model = page.find("mxGraphModel")
        if model is not None:
            return Page(page, model, False)
        try:
            compressed = base64.b64decode("".join((page.text or "").split()), validate=True)
            uncompress = zlib.decompressobj(-15)
            raw = uncompress.decompress(compressed, MAX_BYTES + 1)
            if len(raw) > MAX_BYTES or not uncompress.eof or uncompress.unused_data:
                raise ValueError("Invalid compressed stream or size")
            model = xml_root(unquote(raw.decode("ascii"), encoding="utf-8", errors="strict"))
            return Page(page, model, True)
        except (ValueError, zlib.error, ET.ParseError) as error:
            raise EditError(f"Cannot read compressed page {page_id!r}", "invalid_diagram") from error


class Cell:
    def __init__(self, element, cell):
        self.element = element
        self.cell = cell
        self.id = element.get("id") or cell.get("id")
        self.label_owner = element if element is not cell else cell
        self.label_key = "label" if element is not cell else "value"

    @property
    def vertex(self):
        return self.cell.get("vertex") == "1"

    @property
    def edge(self):
        return self.cell.get("edge") == "1"

    def label(self):
        label = self.label_owner.get(self.label_key, "")
        if self.label_owner is not self.cell and self.label_key not in self.label_owner.attrib:
            label = self.cell.get("value", "")
        if "html=1" in self.cell.get("style", "").split(";"):
            parser = LabelParser()
            parser.feed(label)
            label = "".join(parser.parts)
        return " ".join(label.split())

    def set_label(self, label):
        if "html=1" in self.cell.get("style", "").split(";"):
            label = escape(label, quote=False).replace("\n", "<br>")
        previous = self.label_owner.get(self.label_key, "")
        if label == previous and (self.label_owner is self.cell or self.label_key in self.element.attrib):
            return False
        self.label_owner.set(self.label_key, label)
        return True

    def geometry(self):
        geometry = self.cell.find("mxGeometry")
        if geometry is None or geometry.get("relative") == "1":
            return None
        return geometry

    def bounds(self):
        geometry = self.geometry()
        if geometry is None:
            return None
        try:
            coordinates = tuple(float(geometry.get(key, "0")) for key in ("x", "y", "width", "height"))
        except ValueError:
            return None
        return coordinates if all(math.isfinite(value) for value in coordinates) else None


class Page:
    def __init__(self, container, model, compressed):
        self.container, self.model, self.compressed = container, model, compressed
        self.root = model.find("root")
        if model.tag != "mxGraphModel" or self.root is None:
            raise EditError("Expected a draw.io graph with a root", "invalid_diagram")
        self.cells = {}
        for element in self.root:
            cell = element if element.tag == "mxCell" else element.find("mxCell")
            if cell is not None:
                self.index(Cell(element, cell))

    def index(self, cell):
        if not cell.id or cell.id in self.cells:
            raise EditError(f"Missing or duplicate cell ID {cell.id!r}", "invalid_diagram")
        self.cells[cell.id] = cell

    def check_references(self):
        for cell in self.cells.values():
            for kind in ("parent", "source", "target"):
                reference = cell.cell.get(kind)
                if reference is not None and reference not in self.cells:
                    raise EditError(f"Cell {cell.id!r} has an unknown {kind} {reference!r}",
                                    "invalid_diagram")

    def get(self, cell_id):
        if cell_id not in self.cells:
            raise EditError(f"Unknown cell {cell_id!r}", "unknown_cell", id=cell_id)
        return self.cells[cell_id]

    def vertex(self, cell_id):
        cell = self.get(cell_id)
        if not cell.vertex:
            raise EditError(f"{cell_id!r} is not a node")
        return cell

    def layer(self):
        layers = [cell_id for cell_id in self.cells if self.is_layer(cell_id)]
        if "1" in layers:
            return "1"
        if layers:
            return layers[0]
        raise EditError("The page has no drawing layer", "invalid_diagram")

    def append(self, element):
        cell = Cell(element, element)
        self.index(cell)
        self.root.append(element)
        return cell

    def save_model(self):
        if self.compressed:
            self.container.text = None
            self.container.append(self.model)
            self.compressed = False

    def inspect(self, match, geometry, style):
        nodes = [cell for cell in self.cells.values() if cell.vertex]
        edges = [cell for cell in self.cells.values() if cell.edge]
        if match:
            needle = match.casefold()
            nodes = [cell for cell in nodes if needle in cell.id.casefold() or needle in cell.label().casefold()]
            selected = {cell.id for cell in nodes}
            edges = [cell for cell in edges if cell.cell.get("source") in selected
                     or cell.cell.get("target") in selected or needle in cell.id.casefold()
                     or needle in cell.label().casefold()]
        node_data = []
        for cell in nodes:
            data = {"id": cell.id, "label": cell.label()}
            if geometry and cell.bounds() is not None:
                data["bounds"] = cell.bounds()
                data["parent"] = cell.cell.get("parent")
            if style:
                data["style"] = cell.cell.get("style", "")
            node_data.append(data)
        edge_data = []
        for cell in edges:
            data = {"id": cell.id, "from": cell.cell.get("source"), "to": cell.cell.get("target")}
            label = cell.label()
            if label:
                data["label"] = label
            if style:
                data["style"] = cell.cell.get("style", "")
            edge_data.append(data)
        return {"nodes": node_data, "edges": edge_data}

    def placement(self, placement, width, height, moving=None):
        obstacles = [cell.bounds() for cell in self.cells.values()
                     if cell.vertex and cell.id != moving and self.is_layer(cell.cell.get("parent"))]
        obstacles = [bounds for bounds in obstacles if bounds is not None]
        if placement is None:
            rightmost = max((x + w for x, y, w, h in obstacles), default=0)
            return rightmost + GAP, min((y for x, y, w, h in obstacles), default=GAP)
        if not isinstance(placement, dict):
            raise EditError("placement must be an object")
        if set(placement) == {"x", "y"}:
            return number(placement["x"], "x"), number(placement["y"], "y")
        if len(placement) != 1 or next(iter(placement)) not in {"above", "below", "left", "right"}:
            raise EditError("placement requires x and y, or one of above, below, left, right")
        direction, anchor_id = next(iter(placement.items()))
        anchor = self.vertex(string(anchor_id, direction))
        if anchor.id == moving:
            raise EditError("A node cannot be placed relative to itself")
        bounds = anchor.bounds()
        if bounds is None or not self.is_layer(anchor.cell.get("parent")):
            raise EditError("Relative placement requires an anchor on a drawing layer")
        ax, ay, aw, ah = bounds
        return nearest_slot(direction, (ax, ay, aw, ah), (width, height), obstacles)

    def is_layer(self, cell_id):
        parent = self.cells.get(cell_id)
        return parent is not None and parent.cell.get("parent") == "0" and not parent.vertex and not parent.edge

    def apply(self, operation):
        if not isinstance(operation, dict):
            raise EditError("Each operation must be an object")
        name = string(operation.get("op"), "op")
        handler = OPERATIONS.get(name)
        if handler is None:
            raise EditError(f"Unsupported operation {name!r}")
        return handler(self, operation)


def nearest_slot(direction, anchor, size, obstacles):
    ax, ay, aw, ah = anchor
    width, height = size
    vertical = direction in {"above", "below"}
    positive = direction in {"below", "right"}
    if vertical:
        cross = ax + (aw - width) / 2
        cross_size, main_size = width, height
        main = ay + ah + GAP if positive else ay - height - GAP
        rectangles = obstacles
    else:
        cross = ay + (ah - height) / 2
        cross_size, main_size = height, width
        main = ax + aw + GAP if positive else ax - width - GAP
        rectangles = [(y, x, h, w) for x, y, w, h in obstacles]

    # The obstacles define candidate lanes. At each lane, move outward only as
    # far as needed. Score distance from the ideal slot, keeping stable ties.
    zones = [(x - cross_size - GAP, x + w + GAP, y - main_size - GAP, y + h + GAP)
             for x, y, w, h in rectangles]
    lanes = {cross} | {boundary for left, right, _, _ in zones for boundary in (left, right)}
    best = None
    for lane in sorted(lanes, key=lambda x: (abs(x - cross), x)):
        offset = abs(lane - cross)
        if best and offset ** 2 > best[0]:
            break
        intervals = [(near, far) for left, right, near, far in zones if left < lane < right]
        outward = main
        for near, far in sorted(intervals, reverse=not positive):
            if near < outward < far:
                outward = far if positive else near
        shift = abs(outward - main)
        candidate = (offset ** 2 + shift ** 2, offset, lane, outward)
        if best is None or candidate < best:
            best = candidate
    _, _, lane, outward = best
    return (lane, outward) if vertical else (outward, lane)


def fields(operation, required, optional=()):
    keys = set(operation) - {"op"}
    missing = set(required) - keys
    extra = keys - set(required) - set(optional)
    if missing or extra:
        issues = []
        if missing:
            issues.append("missing " + ", ".join(sorted(missing)))
        if extra:
            issues.append("unexpected " + ", ".join(sorted(extra)))
        raise EditError("Invalid fields: " + "; ".join(issues))


def string(value, name):
    if not isinstance(value, str) or not value:
        raise EditError(f"{name} must be a non-empty string")
    return value


def label_value(value):
    if not isinstance(value, str):
        raise EditError("label must be a string")
    if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in value):
        raise EditError("label contains an invalid XML character")
    return value


def number(value, name):
    if type(value) not in {int, float} or abs(value) > 1_000_000 or not math.isfinite(value):
        raise EditError(f"{name} must be a finite number between -1000000 and 1000000")
    return value


def new_id(page, value):
    cell_id = string(value, "id")
    if not ID_PATTERN.fullmatch(cell_id):
        raise EditError(f"Invalid new ID {cell_id!r}")
    if cell_id in page.cells:
        raise EditError(f"Cell {cell_id!r} already exists", "duplicate_id", id=cell_id)
    return cell_id


def position(geometry, x, y):
    geometry.set("x", str(x))
    geometry.set("y", str(y))


def add_node(page, operation):
    fields(operation, ("id", "label"), ("kind", "placement"))
    cell_id = new_id(page, operation["id"])
    kind = string(operation.get("kind", "service"), "kind")
    if kind not in STYLES:
        raise EditError(f"Unknown node kind {kind!r}", kinds=list(STYLES))
    style, width, height = STYLES[kind]
    layer = page.layer()
    x, y = page.placement(operation.get("placement"), width, height)
    cell = ET.Element("mxCell", id=cell_id, vertex="1", parent=layer, style=style + CELL_STYLE)
    geometry = ET.SubElement(cell, "mxGeometry", width=str(width), height=str(height), attrib={"as": "geometry"})
    position(geometry, x, y)
    page.append(cell).set_label(label_value(operation["label"]))
    return {"id": cell_id, "x": x, "y": y}


def connect(page, operation):
    fields(operation, ("from", "to"), ("id", "label", "dashed"))
    source = page.vertex(string(operation["from"], "from"))
    target = page.vertex(string(operation["to"], "to"))
    default_id = re.sub(r"[^A-Za-z0-9_.-]", "_", f"edge-{source.id}-{target.id}")
    cell_id = new_id(page, operation.get("id", default_id))
    dashed = operation.get("dashed", False)
    if type(dashed) is not bool:
        raise EditError("dashed must be a boolean")
    style = EDGE_STYLE + ("dashed=1;" if dashed else "")
    cell = ET.Element("mxCell", id=cell_id, edge="1", parent=page.layer(),
                      source=source.id, target=target.id, style=style)
    ET.SubElement(cell, "mxGeometry", attrib={"as": "geometry", "relative": "1"})
    label = label_value(operation.get("label", ""))
    page.append(cell).set_label(label)
    return {"id": cell_id}


def set_label(page, operation):
    fields(operation, ("id", "label"))
    cell = page.get(string(operation["id"], "id"))
    if not (cell.vertex or cell.edge):
        raise EditError("Only nodes and connections have editable labels")
    changed = cell.set_label(label_value(operation["label"]))
    return {"id": cell.id} if changed else None


def move_node(page, operation):
    fields(operation, ("id", "placement"))
    cell = page.vertex(string(operation["id"], "id"))
    layer = cell.cell.get("parent")
    bounds = cell.bounds()
    if bounds is None or not page.is_layer(layer):
        raise EditError("Only nodes on a drawing layer can be moved")
    if not isinstance(operation["placement"], dict):
        raise EditError("placement must be an object")
    x, y = page.placement(operation["placement"], bounds[2], bounds[3], moving=cell.id)
    if (x, y) == bounds[:2]:
        return None
    position(cell.geometry(), x, y)
    return {"id": cell.id, "x": x, "y": y}


def remove(page, operation):
    fields(operation, ("id",), ("cascade",))
    cell = page.get(string(operation["id"], "id"))
    if not (cell.vertex or cell.edge):
        raise EditError("Only nodes and connections can be removed")
    cascade = operation.get("cascade", False)
    if type(cascade) is not bool:
        raise EditError("cascade must be a boolean")
    removing = {cell.id}
    while True:
        dependents = {other.id for other in page.cells.values() if other.id not in removing
                      and any(other.cell.get(key) in removing for key in ("parent", "source", "target"))}
        if not dependents:
            break
        if not cascade:
            raise EditError(f"Cell {cell.id!r} has dependent cells", "has_dependents",
                            ids=sorted(dependents))
        removing.update(dependents)
    for cell_id in removing:
        page.root.remove(page.cells.pop(cell_id).element)
    return {"id": cell.id, "removed": sorted(removing)}


OPERATIONS = {
    "add_node": add_node, "connect": connect, "set_label": set_label,
    "move_node": move_node, "remove": remove,
}


@contextmanager
def file_lock(path):
    # The lock file is stable so concurrently opened descriptors refer to the same inode.
    key = hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()
    directory = Path(tempfile.gettempdir()) / "diagram-relay-locks"
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / key).open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise EditError("Another Diagram Relay command is editing this file", "busy") from error
        except OSError as error:
            if os.name == "nt" and error.errno in {errno.EACCES, errno.EDEADLK}:
                raise EditError("Another Diagram Relay command is editing this file", "busy") from error
            raise
        # Closing the descriptor also releases the lock after an exception.
        yield


def require_revision(snapshot, revision):
    if snapshot["version"] != revision:
        raise EditError("File changed since the edit began", "conflict", revision=snapshot["version"])


def atomic_save(path, data, revision):
    if len(data) > MAX_BYTES:
        raise EditError("Result exceeds the viewer's 16 MiB limit")
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".diagram-relay-", delete=False) as out:
            name = Path(out.name)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        name.chmod(stat.S_IMODE(path.stat().st_mode))
        require_revision(read_snapshot(path), revision)
        name.replace(path)
        return hashlib.sha256(data).hexdigest()
    finally:
        if name is not None:
            name.unlink(missing_ok=True)


def replace_diagram(path, data, revision):
    """Commit a complete diagram from the editor or CLI against its original revision."""
    if len(data) > MAX_BYTES:
        raise EditError("Result exceeds the viewer's 16 MiB limit")
    validate_diagram(data.decode("utf-8-sig"))
    proposed = hashlib.sha256(data).hexdigest()
    with file_lock(path):
        try:
            snapshot = read_snapshot(path)
        except (ValueError, ET.ParseError) as error:
            # Another writer may be mid-save: let the editor retry instead of giving up.
            raise EditError(f"The file is not readable yet: {error}", "busy") from error
        if snapshot["version"] == proposed:
            return {"revision": proposed}
        require_revision(snapshot, revision)
        return {"revision": atomic_save(path, data, revision)}


def inspect(path, page_id=None, match=None, geometry=False, style=False):
    snapshot = read_snapshot(path)
    document = Document(snapshot["xml"])
    selected = page_id or next(iter(document.pages))
    page = document.model(selected)
    return {
        "revision": snapshot["version"], "page": selected,
        "pages": [{"id": key, "name": item.get("name", key)} for key, item in document.pages.items()],
        **page.inspect(match, geometry, style),
    }


def apply(path, request):
    if not isinstance(request, dict) or set(request) != {"revision", "page", "operations"}:
        raise EditError("Provide a JSON object with revision, page and operations")
    revision = string(request["revision"], "revision")
    page_id = string(request["page"], "page")
    operations = request["operations"]
    if not isinstance(operations, list):
        raise EditError("operations must be an array")
    with file_lock(path):
        snapshot = read_snapshot(path)
        require_revision(snapshot, revision)
        document = Document(snapshot["xml"])
        page = document.model(page_id)
        changes = []
        for index, operation in enumerate(operations):
            try:
                result = page.apply(operation)
            except EditError as error:
                error.details["operation"] = index
                raise
            if result is not None:
                changes.append({"op": operation["op"], **result})
        if changes:
            page.check_references()
            page.save_model()
            data = ET.tostring(document.root, encoding="utf-8", xml_declaration=True)
            ET.fromstring(data)
            revision = atomic_save(path, data, revision)
        return {"revision": revision, "page": page_id, "changes": changes}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("inspect", help="Print the diagram summary as JSON")
    read.add_argument("diagram", type=Path)
    read.add_argument("--page", help="Read this page ID instead of the first page")
    read.add_argument("--match", help="Filter by label or ID, including incident edges")
    read.add_argument("--geometry", action="store_true", help="Include bounds and parent IDs")
    read.add_argument("--style", action="store_true", help="Include draw.io styles")
    write = commands.add_parser("apply", help="Apply a JSON batch read from stdin")
    write.add_argument("diagram", type=Path)
    replace = commands.add_parser("replace", help="Replace the file with draw.io XML read from stdin")
    replace.add_argument("diagram", type=Path)
    replace.add_argument("--revision", required=True, help="Revision from inspect before editing")
    args = parser.parse_args(argv)
    try:
        path = args.diagram.expanduser().resolve(strict=True)
        if args.command == "inspect":
            result = inspect(path, args.page, args.match, args.geometry, args.style)
        elif args.command == "apply":
            result = apply(path, json.load(sys.stdin))
        else:
            result = replace_diagram(path, sys.stdin.buffer.read(MAX_BYTES + 1), args.revision)
    except (OSError, ValueError, ET.ParseError) as error:
        code = getattr(error, "code", "input_error")
        details = getattr(error, "details", {})
        print(json.dumps({"error": code, "message": str(error), **details}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
