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

import layout
import registry
from relay import MAX_BYTES, read_snapshot, validate_diagram

ROOT_PAGE = "main"
GAP = 64  # Default distance from the anchor node on a drawing layer.
GROUP_GAP = 32  # Default distance between nodes inside a group.
CLEARANCE = 32  # Minimum distance a placed node keeps from other nodes.
ID_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
STYLES = {
    "client": ("rounded=1;arcSize=42;fillColor=#F1F5F9;strokeColor=#64748B;", 130, 62),
    "service": ("rounded=1;fillColor=#DBEAFE;strokeColor=#2563EB;", 160, 62),
    "database": ("shape=cylinder3;boundedLbl=1;fillColor=#EDE9FE;strokeColor=#6D28D9;", 150, 88),
    "cache": ("shape=process;fillColor=#FFE4E6;strokeColor=#BE123C;", 150, 72),
    "queue": ("shape=process;fillColor=#FEF3C7;strokeColor=#B45309;", 150, 72),
    "group": ("rounded=1;arcSize=4;dashed=1;fillColor=#F8FAFC;strokeColor=#64748B;container=1;collapsible=0;"
              "recursiveResize=0;verticalAlign=top;align=left;spacingLeft=12;spacingTop=4;fontStyle=1;", 240, 160),
}
# Shape and colour keys that a node kind owns. set_kind replaces these and keeps the rest,
# including text formatting, unless the node stops being a group.
SHAPE_KEYS = {key.split("=")[0] for name, (style, _, _) in STYLES.items() if name != "group"
              for key in style.split(";") if key} | {
    "ellipse", "rhombus", "triangle", "hexagon", "cloud", "text", "perimeter", "size", "backgroundOutline",
    "arcSize", "shape", "rounded", "dashed"}
GROUP_KEYS = {key.split("=")[0] for key in STYLES["group"][0].split(";") if key}
NOT_GROUPS = {"umlFrame", "umlLifeline"}  # Containers laid out by add_sequence.
GROUP_PAD = 20
PROBLEM_LIMIT = 20  # Layout problems listed in one response
GROUP_HEADER = 40
COLORS = {
    "blue": ("#DBEAFE", "#2563EB"), "green": ("#DCFCE7", "#16A34A"), "red": ("#FEE2E2", "#DC2626"),
    "orange": ("#FFEDD5", "#EA580C"), "yellow": ("#FEF3C7", "#B45309"), "purple": ("#EDE9FE", "#6D28D9"),
    "pink": ("#FFE4E6", "#BE123C"), "gray": ("#F1F5F9", "#64748B"),
}
HEX_COLOR = re.compile(r"#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})\Z")
SIDES = {"top": (0.5, 0), "bottom": (0.5, 1), "left": (0, 0.5), "right": (1, 0.5)}
CELL_STYLE = "html=1;whiteSpace=wrap;fontColor=#172033;fontSize=14;strokeWidth=1.5;"
EDGE_STYLE = "edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;"
MODEL_ATTRIBUTES = {"grid": "1", "gridSize": "10", "guides": "1", "tooltips": "1", "connect": "1",
                    "arrows": "1", "fold": "1", "page": "1", "pageScale": "1", "math": "0", "shadow": "0"}
# Sequence layout, relative to the frame that contains it.
SEQ_PAD = 24
SEQ_TOP = 48
SEQ_HEADER = 40
SEQ_ROW = 44
SEQ_LIFELINE_WIDTH = 140
SEQ_MAX_ITEMS = 200
SEQ_MAX_PARTICIPANTS = 12
SEQ_RESERVED = re.compile(r"(msg|divider|note)-[0-9]+|frag-[0-9]+(-.*)?")  # IDs of generated rows
SEQ_FRAGMENTS = {"alt", "opt", "loop", "par", "break", "critical"}
SEQ_ELSE_FRAGMENTS = {"alt", "par"}  # Fragments with more than one section
SEQ_MAX_DEPTH = 3
SEQ_FRAGMENT_INSET = 10
SEQ_FRAGMENT_END = 16
FRAME_STYLE = ("shape=umlFrame;whiteSpace=wrap;html=1;container=1;collapsible=0;recursiveResize=0;"
               "fillColor=none;strokeColor=#64748B;fontColor=#172033;fontSize=13;fontStyle=1;height=30;")
LIFELINE_STYLE = ("shape=umlLifeline;perimeter=lifelinePerimeter;whiteSpace=wrap;html=1;container=1;"
                  "collapsible=0;recursiveResize=0;outlineConnect=0;size=40;fontColor=#172033;fontSize=13;")
MESSAGE_STYLE = ("html=1;verticalAlign=bottom;rounded=0;fontSize=12;fontColor=#172033;"
                 "exitPerimeter=0;entryPerimeter=0;")
DIVIDER_STYLE = ("text;html=1;whiteSpace=wrap;align=left;verticalAlign=middle;spacingLeft=10;"
                 "fontStyle=1;fontSize=12;fontColor=#172033;fillColor=#F1F5F9;strokeColor=none;")
NOTE_STYLE = ("text;html=1;whiteSpace=wrap;align=left;verticalAlign=middle;spacingLeft=10;"
              "fontStyle=2;fontSize=12;fontColor=#475569;strokeColor=none;fillColor=none;")
FRAGMENT_STYLE = ("shape=umlFrame;whiteSpace=wrap;html=1;fillColor=none;strokeColor=#64748B;fontColor=#172033;"
                  "fontSize=12;fontStyle=1;width=60;height=20;pointerEvents=0;")
CONDITION_STYLE = ("text;html=1;whiteSpace=wrap;align=left;verticalAlign=middle;spacingLeft=4;"
                   "fontSize=12;fontColor=#334155;strokeColor=none;fillColor=none;pointerEvents=0;")
SECTION_STYLE = "line;html=1;dashed=1;strokeWidth=1;strokeColor=#64748B;fillColor=none;pointerEvents=0;"


class EditError(ValueError):
    def __init__(self, message, code="invalid_edit", **details):
        super().__init__(message)
        self.code = code
        self.details = details


class LabelParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    # Sticky notes keep lists and paragraphs; reading them as one run of words loses the structure.
    BLOCKS = {"p", "div", "ul", "ol", "li", "tr", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br" or tag in self.BLOCKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in self.BLOCKS:
            self.parts.append("\n")


def flat(label):
    return " ".join(label.split()).casefold()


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

    def ensure_file(self):
        """Wrap a bare graph model in mxfile and give every page a stable ID attribute."""
        if self.root.tag == "mxGraphModel":
            model = self.root
            self.root = ET.Element("mxfile")
            page = ET.SubElement(self.root, "diagram", id=ROOT_PAGE, name="Page-1")
            page.append(model)
            self.pages = {ROOT_PAGE: page}
        for page_id, page in self.pages.items():
            page.set("id", page_id)

    def add_page(self, page_id, name):
        self.ensure_file()
        if not ID_PATTERN.fullmatch(page_id):
            raise EditError(f"Invalid page ID {page_id!r}")
        if page_id in self.pages:
            raise EditError(f"Page {page_id!r} already exists", "duplicate_id", id=page_id)
        page = ET.SubElement(self.root, "diagram", id=page_id, name=name)
        self.pages[page_id] = page
        return page

    def page(self, page_id):
        if page_id not in self.pages:
            raise EditError(f"Unknown page {page_id!r}", "unknown_page", pages=list(self.pages))
        return self.pages[page_id]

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
        lines = (" ".join(line.split()) for line in label.splitlines())
        return "\n".join(line for line in lines if line)

    def set_label(self, label):
        if "html=1" in self.cell.get("style", "").split(";"):
            label = escape(label, quote=False).replace("\n", "<br>")
        previous = self.label_owner.get(self.label_key, "")
        if label == previous and (self.label_owner is self.cell or self.label_key in self.element.attrib):
            return False
        self.label_owner.set(self.label_key, label)
        return True

    def style(self):
        return [part for part in self.cell.get("style", "").split(";") if part]

    def style_value(self, key):
        for part in self.style():
            name, _, value = part.partition("=")
            if name == key:
                return value
        return None

    def set_style(self, parts):
        style = "".join(part + ";" for part in parts)
        if style == self.cell.get("style", ""):
            return False
        self.cell.set("style", style)
        return True

    def update_style(self, values):
        parts = [part for part in self.style() if part.partition("=")[0] not in values]
        parts += [f"{key}={value}" for key, value in values.items()]
        current = {part.partition("=")[0]: part.partition("=")[2] for part in self.style()}
        if all(current.get(key) == str(value) for key, value in values.items()):
            return False
        return self.set_style(parts)

    @property
    def group(self):
        return (self.vertex and self.style_value("container") == "1"
                and self.style_value("shape") not in NOT_GROUPS)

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
            # Labels keep line breaks; match across them as if they were spaces.
            nodes = [cell for cell in nodes if needle in cell.id.casefold() or needle in flat(cell.label())]
            selected = {cell.id for cell in nodes}
            edges = [cell for cell in edges if cell.cell.get("source") in selected
                     or cell.cell.get("target") in selected or needle in cell.id.casefold()
                     or needle in flat(cell.label())]
        node_data = []
        for cell in nodes:
            data = {"id": cell.id, "label": cell.label()}
            if not self.is_layer(cell.cell.get("parent")):
                data["group"] = cell.cell.get("parent")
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

    def outline(self, limit, geometry=False):
        """Nodes as a nested list of "label [id]" entries in reading order, containers holding their children.

        With geometry each entry ends with "@x,y wxh" in page coordinates, so columns and clusters show.
        """
        children = {}
        for cell in self.cells.values():
            if cell.vertex:
                children.setdefault(cell.cell.get("parent"), []).append(cell)
        for parent_id, siblings in children.items():
            children[parent_id] = reading_order(siblings)
        shown = 0

        def entries(parent_id, origin=(0.0, 0.0)):
            nonlocal shown
            result = []
            for cell in children.get(parent_id, []):
                if limit is not None and shown >= limit:
                    break
                shown += 1
                text = f"{cell.label() or '(no label)'} [{cell.id}]"
                bounds = cell.bounds()
                position = origin
                if bounds is not None:
                    position = (origin[0] + bounds[0], origin[1] + bounds[1])
                    if geometry:
                        text += f" @{position[0]:g},{position[1]:g} {bounds[2]:g}x{bounds[3]:g}"
                nested = entries(cell.id, position)
                result.append({text: nested} if nested else text)
            return result

        layers = [cell_id for cell_id in children if self.is_layer(cell_id)]
        result = [entry for layer in layers for entry in entries(layer)]
        # Count what the walk can reach: edge labels are vertices too, but they live inside edges.
        def reachable(parent_id):
            return sum(1 + reachable(cell.id) for cell in children.get(parent_id, []))

        total = sum(reachable(layer) for layer in layers)
        if total > shown:
            result.append(f"... {total - shown} more nodes")
        return result

    def anchor(self, placement):
        """The node a relative placement names, or None for x/y and default placement."""
        if not isinstance(placement, dict) or set(placement) == {"x", "y"} or len(placement) != 1:
            return None
        direction, anchor_id = next(iter(placement.items()))
        if direction not in {"above", "below", "left", "right"}:
            return None
        return self.vertex(string(anchor_id, direction))

    def children(self, container, moving=None):
        return [cell for cell in self.cells.values() if cell.vertex and cell.id != moving
                and cell.cell.get("parent") == container and cell.bounds() is not None]

    def placement(self, placement, width, height, moving=None, container=None):
        """Coordinates for a node of this size, relative to its container (a layer or a group)."""
        nested = container is not None and not self.is_layer(container)
        if nested:
            obstacles = [cell.bounds() for cell in self.children(container, moving)]
        else:
            obstacles = [cell.bounds() for cell in self.cells.values()
                         if cell.vertex and cell.id != moving and self.is_layer(cell.cell.get("parent"))]
            obstacles = [bounds for bounds in obstacles if bounds is not None]
        if placement is None:
            if nested:
                if not obstacles:
                    return GROUP_PAD, GROUP_HEADER
                return min(x for x, y, w, h in obstacles), max(y + h for x, y, w, h in obstacles) + GROUP_GAP
            rightmost = max((x + w for x, y, w, h in obstacles), default=0)
            return rightmost + GAP, min((y for x, y, w, h in obstacles), default=GAP)
        if not isinstance(placement, dict):
            raise EditError("placement must be an object")
        if set(placement) == {"x", "y"}:
            return number(placement["x"], "x"), number(placement["y"], "y")
        if len(placement) != 1 or next(iter(placement)) not in {"above", "below", "left", "right"}:
            raise EditError("placement requires x and y, or one of above, below, left, right")
        direction = next(iter(placement))
        anchor = self.anchor(placement)
        if anchor.id == moving:
            raise EditError("A node cannot be placed relative to itself")
        bounds = anchor.bounds()
        parent = anchor.cell.get("parent")
        if bounds is None or (parent != container if nested else not self.is_layer(parent)):
            raise EditError("Relative placement requires an anchor in the same group or on a drawing layer")
        return nearest_slot(direction, bounds, (width, height), obstacles, GROUP_GAP if nested else GAP)

    def overlaps(self):
        """Pairs of sibling nodes whose boxes intersect. Text, and everything inside a sequence
        frame (lifelines, fragments), overlap by design."""
        boxes = {}
        for cell in self.cells.values():
            style = cell.cell.get("style", "")
            parent = self.cells.get(cell.cell.get("parent"))
            in_sequence = (parent is not None and "shape=umlFrame" in parent.cell.get("style", "")
                           and cell.id.startswith(parent.id + "."))  # Laid out by add_sequence
            if (cell.vertex and cell.bounds() is not None and not style.startswith("text")
                    and "shape=umlLifeline" not in style and not in_sequence):
                boxes.setdefault(cell.cell.get("parent"), []).append((cell.id, cell.bounds()))
        pairs = set()
        for siblings in boxes.values():
            for index, (a, (ax, ay, aw, ah)) in enumerate(siblings):
                for b, (bx, by, bw, bh) in siblings[index + 1:]:
                    if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                        pairs.add(tuple(sorted((a, b))))
        return pairs

    def grow(self, cell, width, height):
        """Resize a node from its top-left corner. Siblings beyond its old right or bottom edge
        shift by the growth, so the layout makes room instead of overlapping."""
        x, y, old_width, old_height = cell.bounds()
        dw, dh = max(0, width - old_width), max(0, height - old_height)
        cell.geometry().set("width", str(width))
        cell.geometry().set("height", str(height))
        container = cell.cell.get("parent")
        siblings = {other.id: other.bounds() for other in self.children(container, cell.id)}

        def band(start, size, cross, cross_size, ahead):
            """IDs ahead of the old edge whose span on the cross axis meets the node or a node already pushed."""
            spans, pushed = [(cross, cross + cross_size)], set()
            while True:
                found = {key for key, box in siblings.items() if key not in pushed and ahead(box)
                         and any(box[start] < high and low < box[start] + box[size] for low, high in spans)}
                if not found:
                    return pushed
                pushed |= found
                spans += [(siblings[key][start], siblings[key][start] + siblings[key][size]) for key in found]

        right = band(1, 3, y, height, lambda box: box[0] >= x + old_width) if dw else set()
        down = band(0, 2, x, width, lambda box: box[1] >= y + old_height) if dh else set()
        for key in right | down:
            ox, oy, _, _ = siblings[key]
            position(self.cells[key].geometry(), ox + (dw if key in right else 0), oy + (dh if key in down else 0))
        self.fit(container)

    def fit(self, group_id):
        """Grow a group, and the groups around it, so every nested node sits inside its padding."""
        group = self.cells.get(group_id)
        if group is None or not group.group or group.bounds() is None:
            return
        children = self.children(group_id)
        if not children:
            return
        boxes = [cell.bounds() for cell in children]
        dx = max(0, GROUP_PAD - min(x for x, y, w, h in boxes))
        dy = max(0, GROUP_HEADER - min(y for x, y, w, h in boxes))
        if dx or dy:
            for cell, (x, y, _, _) in zip(children, boxes):
                position(cell.geometry(), x + dx, y + dy)
        _, _, gw, gh = group.bounds()
        width = max(gw, max(x + w for x, y, w, h in boxes) + dx + GROUP_PAD)
        height = max(gh, max(y + h for x, y, w, h in boxes) + dy + GROUP_PAD)
        if (width, height) != (gw, gh):
            self.grow(group, width, height)

    def is_layer(self, cell_id):
        # A layer sits directly under the root cell; draw.io usually names them 1 and 0, but not always.
        parent = self.cells.get(cell_id)
        if parent is None or parent.vertex or parent.edge:
            return False
        root = self.cells.get(parent.cell.get("parent"))
        return root is not None and root.cell.get("parent") is None

    def apply(self, operation):
        if not isinstance(operation, dict):
            raise EditError("Each operation must be an object")
        name = string(operation.get("op"), "op")
        handler = OPERATIONS.get(name)
        if handler is None:
            raise EditError(f"Unsupported operation {name!r}")
        return handler(self, operation)


def nearest_slot(direction, anchor, size, obstacles, gap=GAP):
    ax, ay, aw, ah = anchor
    width, height = size
    vertical = direction in {"above", "below"}
    positive = direction in {"below", "right"}
    if vertical:
        cross = ax + (aw - width) / 2
        cross_size, main_size = width, height
        main = ay + ah + gap if positive else ay - height - gap
        rectangles = obstacles
    else:
        cross = ay + (ah - height) / 2
        cross_size, main_size = height, width
        main = ax + aw + gap if positive else ax - width - gap
        rectangles = [(y, x, h, w) for x, y, w, h in obstacles]

    # The obstacles define candidate lanes. At each lane, move outward only as
    # far as needed. Score distance from the ideal slot, keeping stable ties.
    zones = [(x - cross_size - CLEARANCE, x + w + CLEARANCE, y - main_size - CLEARANCE, y + h + CLEARANCE)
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


def node_kind(value):
    kind = string(value, "kind")
    if kind not in STYLES:
        raise EditError(f"Unknown node kind {kind!r}", kinds=list(STYLES))
    return kind


def add_node(page, operation):
    fields(operation, ("id", "label"), ("kind", "placement", "parent", "color"))
    cell_id = new_id(page, operation["id"])
    kind = node_kind(operation.get("kind", "service"))
    style, width, height = STYLES[kind]
    anchor = page.anchor(operation.get("placement"))
    if "parent" in operation:
        container = page.vertex(string(operation["parent"], "parent"))
        if not container.group:
            raise EditError(f"{container.id!r} is not a group", id=container.id)
        container = container.id
    elif (anchor is not None and anchor.cell.get("parent") in page.cells
          and page.cells[anchor.cell.get("parent")].group):
        container = anchor.cell.get("parent")  # A node placed next to a grouped node joins its group.
    else:
        container = page.layer()
    x, y = page.placement(operation.get("placement"), width, height, container=container)
    cell = ET.Element("mxCell", id=cell_id, vertex="1", parent=container, style=style + CELL_STYLE)
    geometry = ET.SubElement(cell, "mxGeometry", width=str(width), height=str(height), attrib={"as": "geometry"})
    position(geometry, x, y)
    node = page.append(cell)
    node.set_label(label_value(operation["label"]))
    if "color" in operation:
        node.update_style(color_values(node, {"color": operation["color"]}))
    page.fit(container)
    result = {"id": cell_id, "x": x, "y": y}
    if not page.is_layer(container):
        result["parent"] = container
    return result


def add_group(page, operation):
    """Wrap existing sibling nodes in a labelled container that moves them as one."""
    fields(operation, ("id", "label", "children"), ("color",))
    group_id = new_id(page, operation["id"])
    ids = operation["children"]
    if not isinstance(ids, list) or not ids or len(set(map(str, ids))) != len(ids):
        raise EditError("children must be a non-empty array of distinct node IDs")
    children = [page.vertex(string(child, "child")) for child in ids]
    parents = {child.cell.get("parent") for child in children}
    if len(parents) != 1 or any(child.bounds() is None for child in children):
        raise EditError("Group nodes that share one container and have a position")
    container = parents.pop()
    bounds = [child.bounds() for child in children]
    # The group takes the children's top-left corner and grows to fit its padding and title,
    # pushing neighbours aside rather than covering them.
    x = min(b[0] for b in bounds)
    y = min(b[1] for b in bounds)
    inner_width = max(b[0] + b[2] for b in bounds) - x
    inner_height = max(b[1] + b[3] for b in bounds) - y
    cell = ET.Element("mxCell", id=group_id, vertex="1", parent=container, style=STYLES["group"][0] + CELL_STYLE)
    geometry = ET.SubElement(cell, "mxGeometry", width=str(inner_width), height=str(inner_height),
                             attrib={"as": "geometry"})
    position(geometry, x, y)
    group = Cell(cell, cell)
    page.index(group)
    # draw.io reads a container before its children, so insert it ahead of the first one.
    members = {child.id for child in children}
    touching = [cell for cell in page.cells.values() if cell.edge
                and (cell.cell.get("source") in members or cell.cell.get("target") in members)]
    order = list(page.root)
    first = min(order.index(cell.element) for cell in children + touching)
    page.root.insert(first, cell)
    group.set_label(label_value(operation["label"]))
    if "color" in operation:
        group.update_style(color_values(group, {"color": operation["color"]}))
    for child, (cx, cy, _, _) in zip(children, bounds):
        child.cell.set("parent", group_id)
        position(child.geometry(), cx - x + GROUP_PAD, cy - y + GROUP_HEADER)
    width, height = inner_width + 2 * GROUP_PAD, inner_height + GROUP_HEADER + GROUP_PAD
    page.grow(group, width, height)
    return {"id": group_id, "x": x, "y": y, "width": width, "height": height}


def set_kind(page, operation):
    """Change a node's shape and colours to another kind, keeping its label, links and position."""
    fields(operation, ("id", "kind"))
    cell = page.vertex(string(operation["id"], "id"))
    kind = node_kind(operation["kind"])
    if cell.group and kind != "group" and page.children(cell.id):
        raise EditError(f"Group {cell.id!r} still contains nodes", "has_dependents",
                        ids=sorted(child.id for child in page.children(cell.id)))
    style, width, height = STYLES[kind]
    owned = SHAPE_KEYS | {part.partition("=")[0] for part in style.split(";") if part}
    if cell.group:
        owned |= GROUP_KEYS
    kept = [part for part in cell.style() if part.partition("=")[0] not in owned]
    changed = cell.set_style([part for part in style.split(";") if part] + kept)
    bounds = cell.bounds()
    defaults = {(float(w), float(h)) for _, w, h in STYLES.values()}
    if bounds is not None and bounds[2:] in defaults and bounds[2:] != (width, height):
        # A node at another kind's default size takes this kind's size; neighbours make room.
        page.grow(cell, width, height)
        changed = True
    return {"id": cell.id, "kind": kind} if changed else None


def color_value(value, name, allow_none):
    if not isinstance(value, str) or not (HEX_COLOR.fullmatch(value) or (allow_none and value == "none")):
        raise EditError(f"{name} must be a #RGB or #RRGGBB colour" + (" or none" if allow_none else ""))
    return value


def color_values(cell, operation):
    if "color" in operation:
        if set(operation) & {"fill", "stroke"}:
            raise EditError("Give color, or fill and stroke, not both")
        name = string(operation["color"], "color")
        if name not in COLORS:
            raise EditError(f"Unknown color {name!r}", colors=list(COLORS))
        fill, stroke = COLORS[name]
        values = {"strokeColor": stroke} if cell.edge else {"fillColor": fill, "strokeColor": stroke}
    else:
        values = {}
        if "fill" in operation:
            if cell.edge:
                raise EditError("Connections have no fill")
            values["fillColor"] = color_value(operation["fill"], "fill", True)
        if "stroke" in operation:
            values["strokeColor"] = color_value(operation["stroke"], "stroke", True)
    if "text" in operation:
        values["fontColor"] = color_value(operation["text"], "text", False)
    if not values:
        raise EditError("Give color, fill, stroke or text")
    return values


def set_color(page, operation):
    fields(operation, ("id",), ("color", "fill", "stroke", "text"))
    cell = page.get(string(operation["id"], "id"))
    if not (cell.vertex or cell.edge):
        raise EditError("Only nodes and connections have colours")
    return {"id": cell.id} if cell.update_style(color_values(cell, operation)) else None


def connect(page, operation):
    fields(operation, ("from", "to"), ("id", "label", "dashed", "from_side", "to_side"))
    source = page.vertex(string(operation["from"], "from"))
    target = page.vertex(string(operation["to"], "to"))
    default_id = re.sub(r"[^A-Za-z0-9_.-]", "_", f"edge-{source.id}-{target.id}")
    cell_id = new_id(page, operation.get("id", default_id))
    dashed = operation.get("dashed", False)
    if type(dashed) is not bool:
        raise EditError("dashed must be a boolean")
    style = EDGE_STYLE + ("dashed=1;" if dashed else "")
    for key, prefix in (("from_side", "exit"), ("to_side", "entry")):
        if key in operation:
            side = string(operation[key], key)
            if side not in SIDES:
                raise EditError(f"{key} must be one of {', '.join(SIDES)}")
            x, y = SIDES[side]
            style += f"{prefix}X={x};{prefix}Y={y};{prefix}Dx=0;{prefix}Dy=0;"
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
    container = cell.cell.get("parent")
    bounds = cell.bounds()
    parent = page.cells.get(container)
    if bounds is None or not (page.is_layer(container) or (parent is not None and parent.group)):
        raise EditError("Only nodes on a drawing layer or in a group can be moved")
    if not isinstance(operation["placement"], dict):
        raise EditError("placement must be an object")
    x, y = page.placement(operation["placement"], bounds[2], bounds[3], moving=cell.id, container=container)
    if (x, y) == bounds[:2]:
        return None
    position(cell.geometry(), x, y)
    page.fit(container)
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


def style_colors(kind):
    if kind not in STYLES:
        raise EditError(f"Unknown node kind {kind!r}", kinds=list(STYLES))
    return "".join(part + ";" for part in STYLES[kind][0].split(";")
                   if part.startswith(("fillColor=", "strokeColor=")))


def flag(item, name):
    value = item.get(name, False)
    if type(value) is not bool:
        raise EditError(f"{name} must be a boolean")
    return value


def add_sequence(page, operation):
    """Lay out a UML sequence diagram inside one frame, so it moves and is removed as a unit."""
    fields(operation, ("id", "participants", "messages"), ("title", "placement"))
    frame_id = new_id(page, operation["id"])
    participants = operation["participants"]
    items = operation["messages"]
    if not isinstance(participants, list) or not 1 <= len(participants) <= SEQ_MAX_PARTICIPANTS:
        raise EditError(f"participants must be an array of 1 to {SEQ_MAX_PARTICIPANTS} objects")
    if not isinstance(items, list) or not 1 <= len(items) <= SEQ_MAX_ITEMS:
        raise EditError(f"messages must be an array of 1 to {SEQ_MAX_ITEMS} objects")

    lanes = {}
    for index, participant in enumerate(participants):
        if not isinstance(participant, dict):
            raise EditError("Each participant must be an object", participant=index)
        fields(participant, ("id", "label"), ("kind",))
        key = string(participant["id"], "participant id")
        if not ID_PATTERN.fullmatch(key) or key in lanes or SEQ_RESERVED.fullmatch(key):
            raise EditError(f"Invalid, reserved or duplicate participant ID {key!r}", participant=index)
        lanes[key] = index

    rows = []
    span_width = 0
    fragments = 0

    def message(item, index):
        nonlocal span_width
        fields(item, ("from", "to"), ("label", "reply"))
        ends = []
        for end in ("from", "to"):
            key = string(item[end], end)
            if key not in lanes:
                raise EditError(f"Unknown participant {key!r}", "unknown_cell", item=index,
                                participants=list(lanes))
            ends.append(key)
        label = label_value(item.get("label", ""))
        rows.append(("message", (*ends, label, flag(item, "reply"))))
        span = max(1, abs(lanes[ends[0]] - lanes[ends[1]]))
        span_width = max(span_width, (len(label) * 7 + 48) / span)

    def guard(text):
        """A condition reads as [condition], the UML way."""
        text = label_value(text)
        return text if not text or text.startswith("[") else f"[{text}]"

    def fragment(item, index, depth):
        nonlocal fragments, span_width
        fields(item, ("fragment", "messages"), ("label", "else"))
        kind = string(item["fragment"], "fragment")
        if kind not in SEQ_FRAGMENTS:
            raise EditError(f"fragment must be one of {sorted(SEQ_FRAGMENTS)}", item=index)
        if depth >= SEQ_MAX_DEPTH:
            raise EditError(f"Fragments nest at most {SEQ_MAX_DEPTH} deep", item=index)
        sections = item.get("else", [])
        if not isinstance(sections, list) or (sections and kind not in SEQ_ELSE_FRAGMENTS):
            raise EditError(f"else is a list of sections, only for {sorted(SEQ_ELSE_FRAGMENTS)}", item=index)
        fragments += 1
        number = fragments
        label = guard(item.get("label", ""))
        span_width = max(span_width, (len(label) * 7 + 100 + 2 * depth * SEQ_FRAGMENT_INSET)
                         / max(1, len(lanes) - 1))
        rows.append(("fragment", (number, kind, label, depth)))
        flatten(item["messages"], index, depth + 1)
        for part, section in enumerate(sections, 1):
            if not isinstance(section, dict):
                raise EditError("Each else section must be an object", item=index)
            fields(section, ("messages",), ("label",))
            rows.append(("else", (number, part, guard(section.get("label", "")))))
            flatten(section["messages"], index, depth + 1)
        rows.append(("end", number))

    def flatten(entries, top, depth):
        if not isinstance(entries, list) or not entries:
            raise EditError("messages must be a non-empty array", item=top)
        for position_, item in enumerate(entries):
            index = position_ if depth == 0 else top
            if not isinstance(item, dict):
                raise EditError("Each message must be an object", item=index)
            if "fragment" in item:
                fragment(item, index, depth)
            elif "divider" in item or "note" in item:
                kind = "divider" if "divider" in item else "note"
                fields(item, (kind,))
                rows.append((kind, (label_value(item[kind]), depth)))
            else:
                message(item, index)
            if len(rows) > SEQ_MAX_ITEMS * 2:
                raise EditError(f"A sequence holds at most {SEQ_MAX_ITEMS} rows", item=index)

    flatten(items, 0, 0)

    spacing = round(min(400, max(200, span_width)))
    width = 2 * SEQ_PAD + (len(lanes) - 1) * spacing + SEQ_LIFELINE_WIDTH

    # Lay out every row first: fragment boxes go in before the arrows so the arrows stay on top.
    layout = []
    boxes = {}
    open_boxes = []
    row_y = SEQ_TOP + SEQ_HEADER + SEQ_ROW // 2
    for kind, value in rows:
        if kind == "message":
            end_y = row_y + 20 if value[0] == value[1] else row_y
            layout.append((kind, value, row_y, end_y))
            row_y = end_y + SEQ_ROW
        elif kind == "fragment":
            number, fragment_kind, label, depth = value
            boxes[number] = {"kind": fragment_kind, "label": label, "depth": depth,
                             "top": row_y - SEQ_ROW // 2 + 6, "sections": []}
            open_boxes.append(number)
            row_y += SEQ_ROW
        elif kind == "else":
            number, part, label = value
            boxes[number]["sections"].append((part, label, row_y - SEQ_ROW // 2 + 6))
            row_y += SEQ_ROW
        elif kind == "end":
            box = boxes[open_boxes.pop()]
            box["bottom"] = row_y - SEQ_ROW // 2 + 2
            row_y += SEQ_FRAGMENT_END
        else:
            layout.append((kind, value, row_y, row_y))
            row_y += SEQ_ROW
    lifeline_height = row_y - SEQ_TOP + SEQ_ROW // 2
    height = SEQ_TOP + lifeline_height + SEQ_PAD
    x, y = page.placement(operation.get("placement"), width, height)

    title = label_value(operation.get("title", ""))
    frame = ET.Element("mxCell", id=frame_id, vertex="1", parent=page.layer(),
                       style=FRAME_STYLE + f"width={max(120, len(title) * 8 + 40)};")
    geometry = ET.SubElement(frame, "mxGeometry", width=str(width), height=str(height),
                             attrib={"as": "geometry"})
    position(geometry, x, y)
    page.append(frame).set_label(title)

    def child(cell_id, style, bx, by, bw, bh, label):
        cell = ET.Element("mxCell", id=new_id(page, cell_id), vertex="1", parent=frame_id, style=style)
        ET.SubElement(cell, "mxGeometry", x=str(bx), y=str(by), width=str(bw), height=str(bh),
                      attrib={"as": "geometry"})
        page.append(cell).set_label(label)

    centers = {}
    for participant in participants:
        key = participant["id"]
        left = SEQ_PAD + lanes[key] * spacing
        centers[key] = left + SEQ_LIFELINE_WIDTH / 2
        style = LIFELINE_STYLE + style_colors(string(participant.get("kind", "service"), "kind"))
        child(f"{frame_id}.{key}", style, left, SEQ_TOP, SEQ_LIFELINE_WIDTH, lifeline_height,
              label_value(participant["label"]))

    def fraction(row_y):
        return round((row_y - SEQ_TOP) / lifeline_height, 4)

    for number, box in boxes.items():
        inset = 8 + box["depth"] * SEQ_FRAGMENT_INSET
        box_width = width - 2 * inset
        box_id = f"{frame_id}.frag-{number}"
        child(box_id, FRAGMENT_STYLE, inset, box["top"], box_width, box["bottom"] - box["top"], box["kind"])
        if box["label"]:
            child(f"{box_id}-label", CONDITION_STYLE, inset + 64, box["top"], box_width - 72, 20, box["label"])
        for part, label, line_y in box["sections"]:
            child(f"{box_id}-else-{part}", SECTION_STYLE, inset, line_y - 4, box_width, 8, "")
            child(f"{box_id}-else-{part}-label", CONDITION_STYLE, inset + 4, line_y + 2, box_width - 8, 20,
                  label or "[else]")

    for row, (kind, value, row_y, end_y) in enumerate(layout, 1):
        if kind != "message":
            style = DIVIDER_STYLE if kind == "divider" else NOTE_STYLE
            text, depth = value
            # Inside a fragment, stay within its borders.
            inset = 8 + depth * SEQ_FRAGMENT_INSET + (4 if depth else 0)
            child(f"{frame_id}.{kind}-{row}", style, inset, row_y - 14, width - 2 * inset, 28, text)
            continue
        source, target, label, reply = value
        style = MESSAGE_STYLE + ("dashed=1;endArrow=open;endFill=0;" if reply else "endArrow=block;endFill=1;")
        style += f"exitX=0.5;exitY={fraction(row_y)};entryX=0.5;entryY={fraction(end_y)};"
        if source == target:
            style += "align=left;spacingLeft=4;verticalAlign=middle;"
        edge = ET.Element("mxCell", id=new_id(page, f"{frame_id}.msg-{row}"), edge="1", parent=frame_id,
                          source=f"{frame_id}.{source}", target=f"{frame_id}.{target}", style=style)
        geometry = ET.SubElement(edge, "mxGeometry", attrib={"as": "geometry", "relative": "1"})
        if source == target:
            points = ET.SubElement(geometry, "Array", attrib={"as": "points"})
            for point_y in (row_y, end_y):
                ET.SubElement(points, "mxPoint", x=str(centers[source] + 48), y=str(point_y))
        page.append(edge).set_label(label)
    return {"id": frame_id, "x": x, "y": y, "width": width, "height": height}


OPERATIONS = {
    "add_node": add_node, "connect": connect, "set_label": set_label,
    "move_node": move_node, "remove": remove, "add_sequence": add_sequence,
    "add_group": add_group, "set_kind": set_kind, "set_color": set_color,
}


def page_name(value):
    name = label_value(string(value, "name"))
    if not name.strip():
        raise EditError("name must contain visible text")
    return name


def add_page(document, operation):
    fields(operation, ("id",), ("name",))
    page_id = string(operation["id"], "id")
    page = document.add_page(page_id, page_name(operation.get("name", page_id)))
    model = ET.SubElement(page, "mxGraphModel", attrib=MODEL_ATTRIBUTES)
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", id="0")
    ET.SubElement(root, "mxCell", id="1", parent="0")
    return {"id": page_id}


def rename_page(document, operation):
    fields(operation, ("id", "name"))
    document.ensure_file()
    page = document.page(string(operation["id"], "id"))
    name = page_name(operation["name"])
    if page.get("name") == name:
        return None
    page.set("name", name)
    return {"id": operation["id"]}


def remove_page(document, operation):
    fields(operation, ("id",))
    document.ensure_file()
    page_id = string(operation["id"], "id")
    page = document.page(page_id)
    if len(document.pages) == 1:
        raise EditError("Cannot remove the only page")
    document.root.remove(page)
    del document.pages[page_id]
    return {"id": page_id}


PAGE_OPERATIONS = {"add_page": add_page, "rename_page": rename_page, "remove_page": remove_page}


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


def current_snapshot(path):
    """Read the file before a write. Another writer may be mid-save, so ask the caller to retry."""
    try:
        return read_snapshot(path)
    except EditError:
        raise
    except (ValueError, ET.ParseError) as error:
        raise EditError(f"The file is not readable yet: {error}", "busy") from error


def require_revision(snapshot, revision):
    if snapshot["version"] != revision:
        raise EditError("File changed since the edit began", "conflict", revision=snapshot["version"])


def atomic_save(path, data, revision, autosave=False):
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
        snapshot = current_snapshot(path)
        require_revision(snapshot, revision)
        # Keep what this write replaces: a page deleted by accident can then be restored.
        registry.keep_version(path, snapshot["version"], snapshot["xml"].encode("utf-8"), autosave)
        name.replace(path)
        return hashlib.sha256(data).hexdigest()
    finally:
        if name is not None:
            name.unlink(missing_ok=True)


def replace_diagram(path, data, revision, autosave=False):
    """Commit a complete diagram from the editor or CLI against its original revision."""
    if len(data) > MAX_BYTES:
        raise EditError("Result exceeds the viewer's 16 MiB limit")
    validate_diagram(data.decode("utf-8-sig"))
    proposed = hashlib.sha256(data).hexdigest()
    with file_lock(path):
        snapshot = current_snapshot(path)
        if snapshot["version"] == proposed:
            return {"revision": proposed}
        require_revision(snapshot, revision)
        return {"revision": atomic_save(path, data, revision, autosave)}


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


def reading_order(cells):
    """Rows top to bottom, each left to right. Hand-placed notes are rarely aligned to the pixel, so a
    node joins a row when its top is above the middle of the row's first node. Nodes without a
    position keep their file order at the end."""
    placed = sorted((cell for cell in cells if cell.bounds()), key=lambda cell: (cell.bounds()[1], cell.bounds()[0]))
    rows = []
    for cell in placed:
        x, y, _, height = cell.bounds()
        if rows and y < rows[-1][0]:
            rows[-1][1].append(cell)
        else:
            rows.append([y + max(height, 1) / 2, [cell]])
    ordered = [cell for _, row in rows for cell in sorted(row, key=lambda cell: cell.bounds()[0])]
    return ordered + [cell for cell in cells if not cell.bounds()]


def summary(path, limit=60, geometry=False, page_id=None):
    """Every page at a glance, to pick up a diagram in a new session. One named page comes in full."""
    snapshot = read_snapshot(path)
    document = Document(snapshot["xml"])
    if page_id is not None:
        document.model(page_id)  # Names the known pages when the ID is wrong.
        limit = None
    pages = []
    for key, item in document.pages.items():
        if page_id is not None and key != page_id:
            continue
        page = document.model(key)
        entry = {
            "id": key, "name": item.get("name", key),
            "edges": sum(1 for cell in page.cells.values() if cell.edge),
            "nodes": page.outline(limit, geometry),
        }
        found = len(page_problems(page))
        if found:
            entry["problems"] = found  # `check` lists them.
        pages.append(entry)
    return {"path": str(path), "revision": snapshot["version"], "pages": pages}


def page_problems(page):
    """What a reader would trip over on a page: overlapping nodes, arrows through nodes, labels on nodes."""
    # A box drawn around other nodes, such as a panel behind them, is a backdrop, not an overlap.
    pairs = [pair for pair in sorted(page.overlaps())
             if not any(layout.contains(page.cells[a].bounds(), page.cells[b].bounds())
                        for a, b in (pair, pair[::-1]))]
    return [{"overlap": list(pair)} for pair in pairs] + layout.report(page, layout.problems(page))


def check(path, page_id=None, limit=PROBLEM_LIMIT):
    """List layout problems of every page, or of one page."""
    snapshot = read_snapshot(path)
    document = Document(snapshot["xml"])
    if page_id is not None:
        document.model(page_id)  # Names the known pages when the ID is wrong.
    pages = []
    for key, item in document.pages.items():
        if page_id is not None and key != page_id:
            continue
        found = page_problems(document.model(key))
        entry = {"id": key, "name": item.get("name", key), "problems": found[:limit]}
        if len(found) > limit:
            entry["more"] = len(found) - limit
        pages.append(entry)
    return {"revision": snapshot["version"], "clean": not any(page["problems"] for page in pages), "pages": pages}


def apply(path, request):
    if (not isinstance(request, dict) or "operations" not in request
            or not set(request) <= {"revision", "page", "operations"}):
        raise EditError("Provide a JSON object with operations, page for cell edits and an optional revision")
    # Without a revision the batch applies to the file as it is now. Operations name cells by ID,
    # so a batch whose cells were removed or renamed in the meantime still fails as a whole.
    revision = string(request["revision"], "revision") if "revision" in request else None
    page_id = string(request["page"], "page") if "page" in request else None
    operations = request["operations"]
    if not isinstance(operations, list):
        raise EditError("operations must be an array")
    if revision is None:
        # Removing whole branches or pages must not take along what someone added since inspect.
        for index, operation in enumerate(operations):
            if isinstance(operation, dict) and (operation.get("op") == "remove_page" or (
                    operation.get("op") == "remove" and operation.get("cascade") is True)):
                raise EditError("Pass revision for remove with cascade and for remove_page",
                                "revision_required", operation=index)
    with file_lock(path):
        snapshot = current_snapshot(path)
        if revision is None:
            revision = snapshot["version"]
        require_revision(snapshot, revision)
        document = Document(snapshot["xml"])
        edited = {}
        overlapping = {}
        routed = {}
        changes = []
        for index, operation in enumerate(operations):
            try:
                name = operation.get("op") if isinstance(operation, dict) else None
                if name in PAGE_OPERATIONS:
                    result = PAGE_OPERATIONS[name](document, operation)
                    if name == "remove_page":
                        edited.pop(operation["id"], None)
                else:
                    # An operation may name its own page, such as one add_page created in this batch.
                    target = page_id
                    if isinstance(operation, dict) and "page" in operation:
                        target = string(operation["page"], "page")
                        operation = {key: value for key, value in operation.items() if key != "page"}
                    if target is None:
                        raise EditError("Name the page for cell operations")
                    if target not in edited:
                        edited[target] = document.model(target)
                        overlapping[target] = edited[target].overlaps()
                        routed[target] = set(layout.problems(edited[target]))
                    result = edited[target].apply(operation)
            except EditError as error:
                error.details["operation"] = index
                raise
            if result is not None:
                changes.append({"op": operation["op"], **result})
        if changes:
            for page in edited.values():
                page.check_references()
                page.save_model()
            data = ET.tostring(document.root, encoding="utf-8", xml_declaration=True)
            ET.fromstring(data)
            revision = atomic_save(path, data, revision)
        result = {"revision": revision, "changes": changes}
        if page_id is not None:
            result["page"] = page_id
        warnings = [{"overlap": list(pair), "page": key} for key, page in edited.items()
                    for pair in sorted(page.overlaps() - overlapping[key])]
        for key, page in edited.items():
            added = [item for item in layout.problems(page) if item not in routed[key]]
            warnings += [{**entry, "page": key} for entry in layout.report(page, added)]
        if warnings:
            result["warnings"] = warnings[:PROBLEM_LIMIT]
        # Warnings name what this batch added. Say how much is wrong in all, so a quiet batch on a
        # page with old problems does not read as a clean page.
        total = sum(len(page_problems(page)) for page in edited.values())
        if total:
            result["problems"] = total
        return result


def replace_page(path, data, revision, page_id, name=None):
    """Replace or add one page from a graph model, keeping the other pages as they are."""
    if len(data) > MAX_BYTES:
        raise EditError("Result exceeds the viewer's 16 MiB limit")
    model = xml_root(data.decode("utf-8-sig"))
    if model.tag == "diagram":
        name = name or model.get("name")
        model = model.find("mxGraphModel")
    if model is None or model.tag != "mxGraphModel":
        raise EditError("Pass one page as <mxGraphModel> or <diagram> with an uncompressed model")
    Page(model, model, False).check_references()
    with file_lock(path):
        snapshot = current_snapshot(path)
        require_revision(snapshot, revision)
        document = Document(snapshot["xml"])
        document.ensure_file()
        page_id = string(page_id, "page")
        if page_id in document.pages:
            page = document.pages[page_id]
            page.text = None
            for element in list(page):
                page.remove(element)
        else:
            page = document.add_page(page_id, page_id)
        if name is not None:
            page.set("name", page_name(name))
        page.append(model)
        output = ET.tostring(document.root, encoding="utf-8", xml_declaration=True)
        if hashlib.sha256(output).hexdigest() == revision:
            return {"revision": revision, "page": page_id}
        return {"revision": atomic_save(path, output, revision), "page": page_id}


def page_outline(document):
    outline = []
    for key, item in document.pages.items():
        try:
            nodes = sum(1 for cell in document.model(key).cells.values() if cell.vertex)
        except (EditError, ET.ParseError, ValueError):
            nodes = None
        outline.append({"id": key, "name": item.get("name", key), "nodes": nodes})
    return outline


def history(path, limit=20):
    """Earlier versions of the file, newest first, with their pages and node counts."""
    import time

    found = []
    for revision, saved, item in registry.versions(path)[:limit]:
        try:
            outline = page_outline(Document(item.read_text(encoding="utf-8")))
        except (OSError, ValueError, ET.ParseError):
            continue
        found.append({"revision": revision,
                      "saved": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(saved / 1000)),
                      "pages": outline})
    return {"current": read_snapshot(path)["version"], "versions": found}


def restore(path, source, revision, page_id=None):
    """Bring back an earlier version, or one page of it, as a new write against the current revision."""
    source = string(source, "from").lower()
    # versions() is newest first; the same revision may be kept more than once.
    matches = [(key, item) for key, _, item in registry.versions(path) if key.startswith(source)]
    if len(source) < 8 or len({key for key, _ in matches}) != 1:
        raise EditError("Name one kept version: --from takes a revision, or at least 8 of its first characters, "
                        "from history", "unknown_version")
    restored, item = matches[0]
    data = item.read_bytes()
    if page_id is None:
        return {**replace_diagram(path, data, revision), "restored": restored}
    document = Document(data.decode("utf-8-sig"))
    if page_id not in document.pages:
        raise EditError(f"That version has no page {page_id!r}", "unknown_page",
                        pages=[key for key in document.pages])
    model = document.model(page_id).model
    output = replace_page(path, ET.tostring(model, encoding="utf-8"), revision, page_id,
                          document.pages[page_id].get("name"))
    return {**output, "restored": restored}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("inspect", help="Print the diagram summary as JSON")
    read.add_argument("diagram", type=Path)
    read.add_argument("--page", help="Read this page ID instead of the first page")
    read.add_argument("--match", help="Filter by label or ID, including incident edges")
    read.add_argument("--geometry", action="store_true", help="Include bounds and parent IDs")
    read.add_argument("--style", action="store_true", help="Include draw.io styles")
    read.add_argument("--summary", action="store_true",
                      help="Outline every page: nodes in reading order nested in their groups, with edge counts; "
                           "add --geometry for page positions and --page for one whole page")
    write = commands.add_parser("apply", help="Apply a JSON batch read from stdin")
    write.add_argument("diagram", type=Path)
    replace = commands.add_parser("replace", help="Replace the file with draw.io XML read from stdin")
    replace.add_argument("diagram", type=Path)
    replace.add_argument("--revision", required=True, help="Revision from inspect before editing")
    replace.add_argument("--page", help="Replace or add only this page; stdin holds its <mxGraphModel>")
    replace.add_argument("--name", help="Page name, with --page")
    checked = commands.add_parser("check", help="List arrows that run through nodes, labels on top of nodes "
                                                "and overlapping nodes")
    checked.add_argument("diagram", type=Path)
    checked.add_argument("--page", help="Check only this page")
    past = commands.add_parser("history", help="List earlier versions kept for this file, newest first")
    past.add_argument("diagram", type=Path)
    past.add_argument("--all", action="store_true", help=f"List all {registry.HISTORY_LIMIT} kept versions")
    back = commands.add_parser("restore", help="Restore an earlier version, or one page of it")
    back.add_argument("diagram", type=Path)
    back.add_argument("--from", dest="source", required=True, help="Revision of the kept version, from history")
    back.add_argument("--revision", required=True, help="Current revision, from history or inspect")
    back.add_argument("--page", help="Restore only this page and keep the others as they are")
    args = parser.parse_args(argv)
    try:
        path = args.diagram.expanduser().resolve(strict=True)
        if args.command == "inspect" and args.summary:
            result = summary(path, geometry=args.geometry, page_id=args.page)
        elif args.command == "inspect":
            result = inspect(path, args.page, args.match, args.geometry, args.style)
        elif args.command == "check":
            result = check(path, args.page)
        elif args.command == "apply":
            result = apply(path, json.load(sys.stdin))
        elif args.command == "history":
            result = history(path, registry.HISTORY_LIMIT if args.all else 20)
        elif args.command == "restore":
            result = restore(path, args.source, args.revision, args.page)
        elif args.page is not None:
            result = replace_page(path, sys.stdin.buffer.read(MAX_BYTES + 1), args.revision,
                                  args.page, args.name)
        elif args.name is not None:
            raise EditError("--name requires --page")
        else:
            result = replace_diagram(path, sys.stdin.buffer.read(MAX_BYTES + 1), args.revision)
        if args.command == "replace":
            # The page was written by hand, unseen: say what its layout got wrong.
            found = [{**problem, "page": page["id"]} for page in check(path, args.page, MAX_BYTES)["pages"]
                     for problem in page["problems"]]
            if found:
                result["warnings"] = found[:PROBLEM_LIMIT]
                if len(found) > PROBLEM_LIMIT:
                    result["more_warnings"] = len(found) - PROBLEM_LIMIT
    except (OSError, ValueError, ET.ParseError) as error:
        code = getattr(error, "code", "input_error")
        details = getattr(error, "details", {})
        print(json.dumps({"error": code, "message": str(error), **details}, ensure_ascii=False))
        return 2
    if args.command not in ("inspect", "history", "check"):
        registry.remember(path)
        # Tell the agent when the tab it opened no longer receives changes.
        number = registry.port(path)
        if (number is not None and not registry.entry(path).get("closed")
                and registry.live_url(path, number) is None):
            result["relay"] = "stopped"
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
