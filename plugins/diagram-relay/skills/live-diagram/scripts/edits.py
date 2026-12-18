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
import textwrap
from urllib.parse import unquote
from xml.etree import ElementTree as ET
import zlib

import arrange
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
# Kinds for the notations architects draw: C4, flowcharts, state machines, notes and titles.
TEXT_KEYS = {"fontColor", "fontSize", "fontStyle", "align", "verticalAlign", "spacingLeft", "spacingTop"}
NOTATION = {
    "person": ("shape=mxgraph.c4.person2;fillColor=#08427B;strokeColor=#052E56;fontColor=#FFFFFF;", 200, 180),
    "system": ("rounded=1;arcSize=10;fillColor=#1168BD;strokeColor=#0B4884;fontColor=#FFFFFF;", 240, 120),
    "external": ("rounded=1;arcSize=10;fillColor=#8C8496;strokeColor=#736782;fontColor=#FFFFFF;", 240, 120),
    "container": ("rounded=1;arcSize=10;fillColor=#438DD5;strokeColor=#3C7FC0;fontColor=#FFFFFF;", 240, 120),
    "component": ("rounded=1;arcSize=10;fillColor=#85BBF0;strokeColor=#78A8D8;", 240, 120),
    "process": ("rounded=0;fillColor=#DBEAFE;strokeColor=#2563EB;", 160, 62),
    "decision": ("rhombus;fillColor=#FEF3C7;strokeColor=#B45309;", 170, 100),
    "terminator": ("rounded=1;arcSize=50;fillColor=#DCFCE7;strokeColor=#16A34A;", 140, 50),
    "state": ("rounded=1;arcSize=30;fillColor=#F1F5F9;strokeColor=#64748B;", 150, 56),
    "initial": ("ellipse;fillColor=#172033;strokeColor=#172033;", 24, 24),
    "final": ("ellipse;shape=endState;fillColor=#172033;strokeColor=#172033;", 28, 28),
    "note": ("shape=note;size=14;fillColor=#FEF9C3;strokeColor=#CA8A04;align=left;verticalAlign=top;"
             "spacingLeft=8;spacingTop=6;", 190, 90),
    "text": ("text;fillColor=none;strokeColor=none;align=left;", 220, 30),
    "title": ("text;fillColor=none;strokeColor=none;align=left;fontSize=20;fontStyle=1;", 480, 40),
}
STYLES.update(NOTATION)
SHAPE_KEYS |= {part.partition("=")[0] for style, _, _ in NOTATION.values() for part in style.split(";")
               if part and part.partition("=")[0] not in TEXT_KEYS}
# The line under a name that says what a C4 element is; technology follows a colon.
C4_TYPES = {"person": "Person", "system": "Software System", "external": "External System",
            "container": "Container", "component": "Component"}
TABLE_STYLE = ("verticalAlign=top;align=left;overflow=fill;html=1;whiteSpace=wrap;fillColor=#FFFFFF;"
               "strokeColor=#64748B;fontColor=#172033;fontSize=12;strokeWidth=1.5;")
TABLE_COLORS = {"table": ("#FFFFFF", "#64748B")}
# What the ends of a connection mean: UML relations and crow's-foot cardinality.
LINE_KEYS = ("startArrow", "startFill", "startSize", "endArrow", "endFill", "endSize")
RELATIONS = {
    "arrow": {"endArrow": "block", "endFill": 1},
    "association": {"endArrow": "none"},
    "inherits": {"endArrow": "block", "endFill": 0, "endSize": 14},
    "implements": {"endArrow": "block", "endFill": 0, "endSize": 14, "dashed": 1},
    "dependency": {"endArrow": "open", "endSize": 10, "dashed": 1},
    "composition": {"startArrow": "diamondThin", "startFill": 1, "startSize": 16, "endArrow": "none"},
    "aggregation": {"startArrow": "diamondThin", "startFill": 0, "startSize": 16, "endArrow": "none"},
    "one-to-one": {"startArrow": "ERmandOne", "startSize": 10, "endArrow": "ERmandOne", "endSize": 10},
    "one-to-many": {"startArrow": "ERmandOne", "startSize": 10, "endArrow": "ERzeroToMany", "endSize": 10},
    "zero-or-one-to-many": {"startArrow": "ERzeroToOne", "startSize": 10, "endArrow": "ERzeroToMany", "endSize": 10},
    "many-to-many": {"startArrow": "ERzeroToMany", "startSize": 10, "endArrow": "ERzeroToMany", "endSize": 10},
}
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
SEQ_GAP = 180  # Least distance between neighbouring lifelines
SEQ_MAX_LABEL = 400  # A longer message label overhangs instead of pushing the lifelines further apart
SEQ_NOTE_WIDTH = 180
SEQ_TEXT = re.compile(r"(note|divider)-[0-9]+")
SEQ_PART = re.compile(r"frag-([0-9]+)(?:-else-([0-9]+))?(-label)?")  # The box of a fragment, its lines and labels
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
SEQ_NOTE_STYLE = ("shape=note;size=10;whiteSpace=wrap;html=1;align=left;verticalAlign=middle;spacingLeft=6;"
                  "spacingRight=4;fontSize=11;fontColor=#172033;fillColor=#FEF9C3;strokeColor=#CA8A04;")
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


class FormatParser(HTMLParser):
    """The inline formatting of each visible line of an HTML label, such as a bold first line."""

    VOID = {"img", "hr", "input", "wbr", "col", "area", "source", "track", "embed"}

    def __init__(self):
        super().__init__()
        self.open = []
        self.lines = [["", set()]]

    def handle_starttag(self, tag, attrs):
        if tag == "br" or tag in LabelParser.BLOCKS:
            self.lines.append(["", set()])
        elif tag not in self.VOID:
            self.open.append((tag, self.get_starttag_text()))

    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self.lines.append(["", set()])

    def handle_endtag(self, tag):
        if tag in LabelParser.BLOCKS:
            self.lines.append(["", set()])
            return
        for index in range(len(self.open) - 1, -1, -1):
            if self.open[index][0] == tag:
                del self.open[index:]
                break

    def handle_data(self, data):
        if data.strip():
            self.lines[-1][0] += data
            self.lines[-1][1].add(tuple(self.open))


def line_formats(label):
    """For each non-empty line of an HTML label, the tags that wrap the whole line, outermost first.

    A line with mixed formatting, such as one bold word, has none: there is no telling which part of
    a new text it belongs to."""
    parser = FormatParser()
    parser.feed(label)
    return [next(iter(formats)) if len(formats) == 1 else () for text, formats in parser.lines if text.strip()]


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
        previous = self.label_owner.get(self.label_key, "")
        if "html=1" in self.cell.get("style", "").split(";"):
            # Each line keeps the formatting the line in its place had: a translated or reworded
            # label stays bold where it was bold.
            formats = line_formats(previous) if "<" in previous else []
            lines = []
            for index, line in enumerate(label.split("\n")):
                text = escape(line, quote=False)
                for tag, opening in reversed(formats[index] if index < len(formats) else ()):
                    text = f"{opening}{text}</{tag}>"
                lines.append(text)
            label = "<br>".join(lines)
        if label == previous and (self.label_owner is self.cell or self.label_key in self.element.attrib):
            return False
        self.label_owner.set(self.label_key, label)
        return True

    def set_html(self, html):
        """Set a label that is already HTML, built by the relay itself."""
        if html == self.label_owner.get(self.label_key, "") and (
                self.label_owner is self.cell or self.label_key in self.element.attrib):
            return False
        self.label_owner.set(self.label_key, html)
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

    def drop_style(self, keys):
        return self.set_style([part for part in self.style() if part.partition("=")[0] not in keys])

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
        self.pushed = set()  # Nodes an operation moved aside to make room
        self.user_edits = set()  # Cells changed in the editor since the agent's last write: layout keeps them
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

    def origin(self, cell_id):
        """Page coordinates of the container that a cell's geometry is relative to."""
        x = y = 0.0
        seen = set()
        parent = self.cells.get(self.cells[cell_id].cell.get("parent"))
        while parent is not None and parent.id not in seen:
            seen.add(parent.id)
            bounds = parent.bounds() if parent.vertex else None
            if bounds is not None:
                x, y = x + bounds[0], y + bounds[1]
            parent = self.cells.get(parent.cell.get("parent"))
        return x, y

    def chain(self, cell_id):
        """A cell and the cells it is nested in, innermost first."""
        seen = []
        while cell_id in self.cells and cell_id not in seen:
            seen.append(cell_id)
            cell_id = self.cells[cell_id].cell.get("parent")
        return seen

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
        """Add a cell where draw.io keeps it: after its parent and everything already in that parent.

        The editor writes cells in that order. A cell appended at the end of the file, such as a
        node added to a group, would make the editor's next save differ from the file in order
        alone, which reads as an edit and rewrites the file under the agent."""
        cell = Cell(element, element)
        self.index(cell)
        inside = {element.get("parent")}
        last = None
        for position, other in enumerate(self.root):
            other_cell = other if other.tag == "mxCell" else other.find("mxCell")
            other_id = other.get("id") or (other_cell.get("id") if other_cell is not None else None)
            if other_id in inside:
                last = position
            elif other_cell is not None and other_cell.get("parent") in inside:
                inside.add(other_id)
                last = position
        if last is None:
            self.root.append(element)
        else:
            self.root.insert(last + 1, element)
        return cell

    def order_cells(self):
        """Put every cell after its parent, keeping the order among the children of each parent.

        This is the order draw.io writes; see append."""
        children = {}
        for element in self.root:
            cell = element if element.tag == "mxCell" else element.find("mxCell")
            parent = cell.get("parent") if cell is not None else None
            children.setdefault(parent if parent in self.cells else None, []).append(element)
        ordered, seen = [], set()

        def walk(element):
            if id(element) in seen:
                return
            seen.add(id(element))
            ordered.append(element)
            cell = element if element.tag == "mxCell" else element.find("mxCell")
            key = element.get("id") or (cell.get("id") if cell is not None else None)
            for child in children.get(key, []) if key is not None else []:
                walk(child)
        for element in children.get(None, []):
            walk(element)
        for element in list(self.root):
            walk(element)  # Cells in a parent cycle
        if ordered != list(self.root):
            self.root[:] = ordered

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
        # A sequence diagram is one entry here; `summary` lists its rows as steps.
        sequences = {cell.id for cell in self.cells.values() if is_sequence(self, cell)}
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
                nested = [] if cell.id in sequences else entries(cell.id, position)
                result.append({text: nested} if nested else text)
            return result

        layers = [cell_id for cell_id in children if self.is_layer(cell_id)]
        result = [entry for layer in layers for entry in entries(layer)]
        # Count what the walk can reach: edge labels are vertices too, but they live inside edges.
        def reachable(parent_id):
            return sum(1 + (0 if cell.id in sequences else reachable(cell.id))
                       for cell in children.get(parent_id, []))

        total = sum(reachable(layer) for layer in layers)
        if total > shown:
            result.append(f"... {total - shown} more nodes")
        return result

    def anchor(self, placement):
        """The node a relative placement names, or None for x/y and default placement."""
        if not isinstance(placement, dict) or set(placement) == {"x", "y"} or len(placement) != 1:
            return None
        direction, anchor_id = next(iter(placement.items()))
        if direction == "between":
            return self.between(anchor_id)[0]
        if direction not in {"above", "below", "left", "right"}:
            return None
        return self.vertex(string(anchor_id, direction))

    def between(self, value):
        if not isinstance(value, list) or len(value) != 2 or value[0] == value[1]:
            raise EditError("between takes two different node IDs")
        return [self.vertex(string(item, "between")) for item in value]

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
        if set(placement) == {"between"}:
            boxes = []
            for anchor in self.between(placement["between"]):
                parent = anchor.cell.get("parent")
                if (anchor.id == moving or anchor.bounds() is None
                        or (parent != container if nested else not self.is_layer(parent))):
                    raise EditError("between requires two other nodes in the same group or on a drawing layer")
                boxes.append(anchor.bounds())
            (ax, ay, aw, ah), (bx, by, bw, bh) = boxes
            return (ax + aw / 2 + bx + bw / 2 - width) / 2, (ay + ah / 2 + by + bh / 2 - height) / 2
        if len(placement) != 1 or next(iter(placement)) not in {"above", "below", "left", "right"}:
            raise EditError("placement requires x and y, between, or one of above, below, left, right")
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

        def band(main, cross, old_edge, new_edge, shift):
            """IDs beyond the old edge that the growth, or a node it pushes, would come too close to.

            `main` and `cross` are the axis indexes along and across the growth. A node with room
            to spare stays where it is: making room must not shift a whole page."""
            pushers = [(box[cross], box[cross] + box[cross + 2], new_edge)]
            pushed = set()
            while True:
                found = {}
                for key, other in siblings.items():
                    if key in pushed or other[main] < old_edge:
                        continue
                    if any(other[cross] < high and low < other[cross] + other[cross + 2]
                           and other[main] < reach + CLEARANCE for low, high, reach in pushers):
                        found[key] = (other[cross], other[cross] + other[cross + 2],
                                      other[main] + other[main + 2] + shift)
                if not found:
                    return pushed
                pushed |= set(found)
                pushers += found.values()

        box = (x, y, width, height)
        right = band(0, 1, x + old_width, x + width, dw) if dw else set()
        down = band(1, 0, y + old_height, y + height, dh) if dh else set()
        for key in right | down:
            ox, oy, _, _ = siblings[key]
            position(self.cells[key].geometry(), ox + (dw if key in right else 0), oy + (dh if key in down else 0))
        self.pushed |= right | down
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
        self.pushed = set()
        result = handler(self, operation)
        if result is not None and self.pushed - {result.get("id")}:
            # Making room moved these nodes; say so, since the request did not name them.
            result["pushed"] = sorted(self.pushed - {result.get("id")})
        return result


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


def node_style(kind):
    """A kind's style, then the defaults every node gets, except where the kind sets its own."""
    style = STYLES[kind][0]
    own = {part.partition("=")[0] for part in style.split(";") if part}
    return style + "".join(part + ";" for part in CELL_STYLE.split(";")
                           if part and part.partition("=")[0] not in own)


def described(kind, label, technology, description):
    """An HTML label of up to three lines: the name in bold, what the element is and its
    technology in brackets, and a smaller line that says what it does."""
    kind_name = C4_TYPES.get(kind)
    if kind_name and technology:
        kind_name += ": " + technology
    lines = ["<b>" + escape(label, quote=False).replace("\n", "<br>") + "</b>"]
    if kind_name or technology:
        lines.append("[" + escape(kind_name or technology, quote=False) + "]")
    if description:
        lines.append('<font style="font-size: 11px">' + escape(description, quote=False).replace("\n", " ")
                     + "</font>")
    return "<br>".join(lines)


def add_node(page, operation):
    fields(operation, ("id", "label"), ("kind", "like", "placement", "parent", "color", "technology",
                                        "description"))
    cell_id = new_id(page, operation["id"])
    if "like" in operation:
        # A peer of an existing node takes its look and size, whatever drew that node.
        if "kind" in operation:
            raise EditError("Give kind or like, not both")
        model = page.vertex(string(operation["like"], "like"))
        if model.bounds() is None or model.style_value("container") == "1":
            raise EditError(f"{model.id!r} is not a plain node to copy", id=model.id)
        style, (width, height) = model.cell.get("style", ""), model.bounds()[2:]
    else:
        kind = node_kind(operation.get("kind", "service"))
        _, width, height = STYLES[kind]
        style = node_style(kind)
    label = label_value(operation["label"])
    details = [label_value(operation[key]) if key in operation else "" for key in ("technology", "description")]
    html = None
    if any(details) or ("like" not in operation and kind in C4_TYPES):
        html = described(None if "like" in operation else kind, label, *details)
        # Room for the lines: a description wraps at the node's width.
        wrapped = max(1, math.ceil(len(details[1]) * 6.2 / (width - 24))) if details[1] else 0
        lines = label.count("\n") + 1 + bool(details[0] or kind in C4_TYPES if "like" not in operation
                                              else details[0]) + wrapped
        height = max(height, (120 if "like" not in operation and kind == "person" else 28) + 18 * lines)
    if "like" not in operation and kind in ("note", "text", "title") and html is None:
        # Free text takes the room it needs: as wide as its longest line, up to a limit, then wrapped.
        size = 20 if kind == "title" else 14
        glyph = size * (0.6 if kind == "title" else 0.52)
        longest = max(len(line) for line in label.split("\n"))
        width = min(max(120, math.ceil(longest * glyph) + 28), 640 if kind == "title" else 380)
        wrapped = sum(max(1, math.ceil(len(line) * glyph / (width - 28))) for line in label.split("\n"))
        height = max(height if kind != "note" else 50, math.ceil(wrapped * size * 1.3) + 18)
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
    cell = ET.Element("mxCell", id=cell_id, vertex="1", parent=container, style=style)
    geometry = ET.SubElement(cell, "mxGeometry", width=f"{width:g}", height=f"{height:g}",
                             attrib={"as": "geometry"})
    position(geometry, x, y)
    node = page.append(cell)
    if html is not None and "html=1" in node.style():
        node.set_html(html)
    else:
        node.set_label("\n".join([label] + [item for item in details if item]))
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
    cell = ET.Element("mxCell", id=group_id, vertex="1", parent=container, style=node_style("group"))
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
    page.order_cells()  # The members now follow their group, as the editor would write them.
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
    # Text settings the node's present kind brought go with it, such as white text on a dark
    # fill. Formatting the user added stays.
    current = set(cell.style())
    brought = {part for name, (old, _, _) in NOTATION.items() if set(filter(None, old.split(";"))) <= current
               for part in old.split(";") if part.partition("=")[0] in TEXT_KEYS}
    kept = [part for part in cell.style() if part.partition("=")[0] not in owned and part not in brought]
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


SIDE_KEYS = {"exit": ("exitX", "exitY", "exitDx", "exitDy", "exitPerimeter"),
             "entry": ("entryX", "entryY", "entryDx", "entryDy", "entryPerimeter")}


def set_side(cell, prefix, point):
    """Fix where a connection leaves ("exit") or enters ("entry") a node, as a share of its width
    and height, or let draw.io choose again with None."""
    wanted = {}
    if point is not None:
        x, y = point
        wanted = {f"{prefix}X": f"{x:g}", f"{prefix}Y": f"{y:g}", f"{prefix}Dx": "0", f"{prefix}Dy": "0"}
    current = {key: cell.style_value(key) for key in SIDE_KEYS[prefix] if cell.style_value(key) is not None}
    if current == wanted:
        return False
    cell.drop_style(SIDE_KEYS[prefix])
    if wanted:
        cell.update_style(wanted)
    return True


def side(operation, key, release=False):
    """A side name as a point, or None for "auto" where a fixed side may be released."""
    value = operation[key]
    if release and value in (None, "auto"):
        return None
    if not isinstance(value, str) or value not in SIDES:
        raise EditError(f"{key} must be one of {', '.join(SIDES)}" + (", or auto" if release else ""))
    return SIDES[value]


def set_points(page, cell, points):
    """Bend points of a connection in page coordinates; an empty list lets draw.io route it."""
    geometry = cell.cell.find("mxGeometry")
    if geometry is None:
        geometry = ET.SubElement(cell.cell, "mxGeometry", attrib={"as": "geometry", "relative": "1"})
    before = [(f"{layout.number(item.get('x'), 0.0):g}", f"{layout.number(item.get('y'), 0.0):g}")
              for item in geometry.findall("Array[@as='points']/mxPoint")]
    ox, oy = page.origin(cell.id)
    after = [(f"{x - ox:g}", f"{y - oy:g}") for x, y in points]
    if before == after:
        return False
    for array in geometry.findall("Array[@as='points']"):
        geometry.remove(array)
    if after:
        array = ET.SubElement(geometry, "Array", attrib={"as": "points"})
        for x, y in after:
            ET.SubElement(array, "mxPoint", x=x, y=y)
    return True


def bend_points(value):
    if not isinstance(value, list) or len(value) > 50 or not all(
            isinstance(item, dict) and set(item) == {"x", "y"} for item in value):
        raise EditError("points must be an array of up to 50 objects with x and y")
    return [(number(item["x"], "x"), number(item["y"], "y")) for item in value]


def set_relation(cell, value):
    """Give a connection the line ends of a UML relation or of a crow's-foot cardinality."""
    name = string(value, "relation")
    if name not in RELATIONS:
        raise EditError(f"Unknown relation {name!r}", relations=list(RELATIONS))
    before = cell.cell.get("style", "")
    # A relation sets the whole line: one that is not dashed must not stay dashed from the last one.
    cell.drop_style(set(LINE_KEYS) | {"dashed"})
    cell.update_style(RELATIONS[name])
    return cell.cell.get("style", "") != before


def boolean(operation, key):
    if type(operation[key]) is not bool:
        raise EditError(f"{key} must be a boolean")
    return operation[key]


def connect(page, operation):
    fields(operation, ("from", "to"), ("id", "label", "dashed", "from_side", "to_side", "points", "relation",
                                       "technology"))
    source = page.vertex(string(operation["from"], "from"))
    target = page.vertex(string(operation["to"], "to"))
    default_id = re.sub(r"[^A-Za-z0-9_.-]", "_", f"edge-{source.id}-{target.id}")
    cell_id = new_id(page, operation.get("id", default_id))
    dashed = boolean(operation, "dashed") if "dashed" in operation else False
    sides = [(prefix, side(operation, key)) for key, prefix in (("from_side", "exit"), ("to_side", "entry"))
             if key in operation]
    points = bend_points(operation["points"]) if "points" in operation else []
    label = label_value(operation.get("label", ""))
    if "technology" in operation:
        # C4 names what a relationship does and, in brackets, how.
        label += ("\n" if label else "") + "[" + label_value(operation["technology"]) + "]"
    if "relation" in operation and string(operation["relation"], "relation") not in RELATIONS:
        raise EditError(f"Unknown relation {operation['relation']!r}", relations=list(RELATIONS))
    element = ET.Element("mxCell", id=cell_id, edge="1", parent=page.layer(),
                         source=source.id, target=target.id, style=EDGE_STYLE + ("dashed=1;" if dashed else ""))
    ET.SubElement(element, "mxGeometry", attrib={"as": "geometry", "relative": "1"})
    cell = page.append(element)
    cell.set_label(label)
    if "relation" in operation:
        set_relation(cell, operation["relation"])
        if dashed:
            cell.update_style({"dashed": 1})
    for prefix, point in sides:
        set_side(cell, prefix, point)
    set_points(page, cell, points)
    return {"id": cell_id}


def set_edge(page, operation):
    """Change an existing connection in place: its ends, sides, bend points, line and label."""
    options = ("from", "to", "label", "dashed", "from_side", "to_side", "points", "relation")
    fields(operation, ("id",), options)
    cell = page.get(string(operation["id"], "id"))
    if not cell.edge:
        raise EditError(f"{cell.id!r} is not a connection")
    if not set(operation) & set(options):
        raise EditError("Give at least one of " + ", ".join(options))
    changed = False
    frame = sequence_frame(page, cell)
    for key, end in (("from", "source"), ("to", "target")):
        if key in operation:
            name = string(operation[key], key)
            if frame is not None:  # A message of a sequence diagram: its ends are participants
                name = Sequence(page, frame).lane(name)
            node = page.vertex(name)
            if cell.cell.get(end) != node.id:
                cell.cell.set(end, node.id)
                changed = True
    if "label" in operation:
        changed = cell.set_label(renamed(cell, label_value(operation["label"]))) or changed
    if "relation" in operation:
        changed = set_relation(cell, operation["relation"]) or changed
    if "dashed" in operation:
        if boolean(operation, "dashed"):
            changed = cell.update_style({"dashed": 1}) or changed
        else:
            changed = cell.drop_style({"dashed"}) or changed
    for key, prefix in (("from_side", "exit"), ("to_side", "entry")):
        if key in operation:
            changed = set_side(cell, prefix, side(operation, key, release=True)) or changed
    if "points" in operation:
        changed = set_points(page, cell, bend_points(operation["points"])) or changed
    if frame is not None and changed:
        if "dashed" in operation:  # A dashed message is a reply, with an open arrow
            reply = operation["dashed"]
            cell.update_style({"endArrow": "open" if reply else "block", "endFill": int(not reply)})
        Sequence(page, frame).draw()
    return {"id": cell.id} if changed else None


def renamed(cell, label):
    """A one-line label for a cell whose second line says what it is, such as [Container: Go] or
    [HTTPS], replaces the name and keeps that line and what follows it."""
    lines = cell.label().split("\n")
    if "\n" not in label and len(lines) > 1 and lines[1].startswith("[") and lines[1].endswith("]"):
        return "\n".join([label] + lines[1:])
    return label


def set_label(page, operation):
    fields(operation, ("id", "label"))
    cell = page.get(string(operation["id"], "id"))
    if not (cell.vertex or cell.edge):
        raise EditError("Only nodes and connections have editable labels")
    label = label_value(operation["label"])
    frame = sequence_frame(page, cell)
    if frame is not None and re.fullmatch(r"frag-.*-label", cell.id[len(frame.id) + 1:]):
        label = guard(label)
    changed = cell.set_label(renamed(cell, label))
    if changed and is_sequence(page, cell):
        cell.update_style({"width": max(120, len(label) * 8 + 40)})  # The title tab
        frame = cell
    if changed and frame is not None:
        Sequence(page, frame).draw()  # A longer label needs more room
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
    frame = sequence_frame(page, cell)
    if frame is not None:
        removing |= sequence_dependents(page, frame, cell, cascade)
    before = set(page.cells)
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
    if frame is not None and is_sequence(page, frame):
        Sequence(page, frame).draw()  # The rows below move up; a fragment left empty goes too
    return {"id": cell.id, "removed": sorted(before - set(page.cells))}


def table_html(title, rows):
    """A name over a list of rows, as draw.io's own class shape writes it. "---" draws a line."""
    parts = ['<p style="margin:0px;margin-top:6px;text-align:center;"><b>' + escape(title, quote=False) + "</b></p>",
             '<hr size="1" style="border-style:solid;">']
    for row in rows:
        parts.append('<hr size="1" style="border-style:solid;">' if row == "---" else
                     '<p style="margin:0px;margin-left:8px;margin-right:8px;">' + escape(row, quote=False) + "</p>")
    return "".join(parts)


def table_rows(value):
    if not isinstance(value, list) or len(value) > 60 or not all(isinstance(row, str) for row in value):
        raise EditError("rows must be an array of up to 60 strings")
    return [label_value(row).replace("\n", " ") for row in value]


def table_size(title, rows):
    texts = [title] + [row for row in rows if row != "---"]
    width = max(160, math.ceil(max(len(text) for text in texts) * 6.6 + 28))
    return width, 36 + 17 * (len(texts) - 1) + 9 * rows.count("---") + 8


def add_table(page, operation):
    """A box with a name and rows: an entity with its columns, or a class with attributes and methods."""
    fields(operation, ("id", "title", "rows"), ("placement", "parent", "color"))
    cell_id = new_id(page, operation["id"])
    title = label_value(string(operation["title"], "title")).replace("\n", " ")
    rows = table_rows(operation["rows"])
    width, height = table_size(title, rows)
    anchor = page.anchor(operation.get("placement"))
    if "parent" in operation:
        container = page.vertex(string(operation["parent"], "parent"))
        if not container.group:
            raise EditError(f"{container.id!r} is not a group", id=container.id)
        container = container.id
    elif (anchor is not None and anchor.cell.get("parent") in page.cells
          and page.cells[anchor.cell.get("parent")].group):
        container = anchor.cell.get("parent")
    else:
        container = page.layer()
    x, y = page.placement(operation.get("placement"), width, height, container=container)
    cell = ET.Element("mxCell", id=cell_id, vertex="1", parent=container, style=TABLE_STYLE)
    geometry = ET.SubElement(cell, "mxGeometry", width=f"{width:g}", height=f"{height:g}", attrib={"as": "geometry"})
    position(geometry, x, y)
    node = page.append(cell)
    node.set_html(table_html(title, rows))
    if "color" in operation:
        node.update_style(color_values(node, {"color": operation["color"]}))
    page.fit(container)
    result = {"id": cell_id, "x": x, "y": y}
    if not page.is_layer(container):
        result["parent"] = container
    return result


def set_rows(page, operation):
    """Replace the rows of a table, and its name when given. The box takes the size they need."""
    fields(operation, ("id", "rows"), ("title",))
    cell = page.vertex(string(operation["id"], "id"))
    if cell.style_value("overflow") != "fill" or cell.bounds() is None:
        raise EditError(f"{cell.id!r} is not a table made by add_table", id=cell.id)
    title = (label_value(string(operation["title"], "title")) if "title" in operation
             else (cell.label().splitlines() or [cell.id])[0]).replace("\n", " ")
    rows = table_rows(operation["rows"])
    changed = cell.set_html(table_html(title, rows))
    width, height = table_size(title, rows)
    width = max(width, cell.bounds()[2])  # A table the user widened stays wide.
    if (width, height) != cell.bounds()[2:]:
        page.grow(cell, width, height)
        changed = True
    return {"id": cell.id} if changed else None


def label_width(cell):
    """Estimated width of a connection's label, so layers leave room for it."""
    size = layout.number(cell.style_value("fontSize"), layout.EDGE_FONT)
    return max((len(line) for line in cell.label().splitlines()), default=0) * size * layout.CHAR_WIDTH


GROUP_COLUMN = 4  # Unconnected members of a group stack this high before a new column starts
DETOUR = 16  # How far a connection keeps from the nodes it goes around inside a group


def detour(unit, cell, port, front, blockers, down):
    """Two bend points that take a connection from the edge of a group to a node inside it, past
    the group's other nodes that lie in between. Empty when the way is free.

    Boxes are in page coordinates; `port` is where the connection meets the node, as a share of
    the node's extent across the reading direction; `front` tells which side of the group it is.
    The points run from the node outwards."""
    def turn(box):
        return (box[1], box[0], box[3], box[2]) if down else box
    (ux, _, uw, _), (cx, cy, cw, ch) = turn(unit), turn(cell)
    level = cy + ch * port
    near, far = (cx + cw, ux + uw) if front else (ux, cx)
    between = [box for box in map(turn, blockers)
               if box[0] < far and near < box[0] + box[2] and box[1] - 2 < level < box[1] + box[3] + 2]
    if not between:
        return []
    above = min(box[1] for box in between) - DETOUR
    below = max(box[1] + box[3] for box in between) + DETOUR
    lane = above if level - above <= below - level else below
    points = [(cx + cw + DETOUR, lane), (ux + uw + DETOUR, lane)] if front else [(cx - DETOUR, lane), (ux - DETOUR, lane)]
    return [(y, x) for x, y in points] if down else points


def arrange_scope(page, direction, group):
    """Arrange the nodes on the drawing layers, or the members of one group. Returns how many
    nodes moved and how many connections were routed again."""
    inside = (lambda parent: parent == group.id) if group else page.is_layer
    boxes = {cell.id: cell.bounds() for cell in page.cells.values()
             if cell.vertex and cell.bounds() is not None and inside(cell.cell.get("parent"))}
    if not boxes:
        return 0, 0
    # A box drawn around other nodes, such as a hand-made boundary, moves with them as one unit.
    # A real group holds its members by nesting; a node that merely lies under it is not one.
    outer = {}
    for key, box in boxes.items():
        holders = [other for other, around in boxes.items() if other != key and not page.cells[other].group
                   and layout.contains(around, box)]
        outer[key] = max(holders, key=lambda other: boxes[other][2] * boxes[other][3]) if holders else key

    def unit(cell_id):
        seen = set()
        while cell_id in page.cells and cell_id not in seen:
            if cell_id in outer:
                return outer[cell_id]
            seen.add(cell_id)
            cell_id = page.cells[cell_id].cell.get("parent")
        return None

    links = []
    for cell in page.cells.values():
        if cell.edge:
            source, target = unit(cell.cell.get("source")), unit(cell.cell.get("target"))
            if source is not None and target is not None and source != target:
                links.append((cell.id, source, target, label_width(cell),
                              cell.cell.get("source"), cell.cell.get("target")))
    tops = {key: box for key, box in boxes.items() if outer[key] == key}
    positions, routes = arrange.arrange(tops, links, direction)
    if not positions and group is None:
        return 0, 0
    if not positions:
        # Unconnected members of a group are peers: one layer in the order they have now, in
        # columns (or rows) of a few so that a large group does not become one long strip.
        vertical = direction == "right"
        members = sorted(tops, key=lambda key: (tops[key][1], tops[key][0]) if vertical
                         else (tops[key][0], tops[key][1]))
        across = max(tops[key][2 if vertical else 3] for key in members) + arrange.NODE_GAP
        for index, key in enumerate(members):
            _, _, width, height = tops[key]
            line, place = divmod(index, GROUP_COLUMN)
            before = members[line * GROUP_COLUMN:index]
            along = sum(tops[other][3 if vertical else 2] + arrange.NODE_GAP for other in before)
            positions[key] = (line * across, along) if vertical else (along, line * across)
    else:
        # A title was there first, and the nodes were dropped to its right. The diagram belongs
        # under it, starting at its left edge.
        headings = [box for key, box in tops.items() if key not in positions
                    and page.cells[key].cell.get("style", "").startswith("text")]
        left, top = min(x for x, y in positions.values()), min(y for x, y in positions.values())
        above = [box for box in headings if box[1] <= top + 1]
        if group is None and above:
            heading = min(above, key=lambda box: (box[1], box[0]))
            dx = heading[0] - left
            dy = max(0.0, max(box[1] + box[3] for box in above) + GROUP_GAP - top)
            positions = {key: (x + dx, y + dy) for key, (x, y) in positions.items()}
            for route in routes.values():
                route["points"] = [(x + dx, y + dy) for x, y in route["points"]]
        # Nodes without connections keep their place, moving only as far as the arranged part grew
        # or shrank past them: a legend below stays below.
        old = [tops[key] for key in positions]
        new = [(x, y, tops[key][2], tops[key][3]) for key, (x, y) in positions.items()]
        (old_right, old_bottom), (new_right, new_bottom) = [
            (max(box[0] + box[2] for box in found), max(box[1] + box[3] for box in found)) for found in (old, new)]
        for key, (x, y, width, height) in tops.items():
            if key not in positions:
                positions[key] = (x + (new_right - old_right if x >= old_right else 0),
                                  y + (new_bottom - old_bottom if y >= old_bottom else 0))
    shift_x = shift_y = 0.0
    if group is not None:
        shift_x = GROUP_PAD - min(x for x, y in positions.values())
        shift_y = GROUP_HEADER - min(y for x, y in positions.values())
    moved = 0
    for key, box in boxes.items():
        top = outer[key]
        x = box[0] + positions[top][0] - tops[top][0] + shift_x
        y = box[1] + positions[top][1] - tops[top][1] + shift_y
        if (x, y) != box[:2]:
            position(page.cells[key].geometry(), x, y)
            moved += 1
    base_x, base_y = (0.0, 0.0) if group is None else page.origin(next(iter(boxes)))
    placed = layout.Layout(page)
    down = direction == "down"
    routed = 0
    for key, route in routes.items():
        cell = page.cells[key]
        changed = set_side(cell, "exit", route.get("exit"))
        changed = set_side(cell, "entry", route.get("entry")) or changed
        points = [(x + shift_x + base_x, y + shift_y + base_y) for x, y in route["points"]]
        for end, name in (("exit", "source"), ("entry", "target")):
            node = cell.cell.get(name)
            holder = unit(node)
            if node == holder or end not in route or node not in placed.boxes or holder not in placed.boxes:
                continue
            # The node sits inside a unit: go around the unit's other nodes on the way to its edge.
            own = set(page.chain(node))
            blockers = [box for other, box in placed.obstacles.items()
                        if other not in own and holder in page.chain(other) and node not in page.chain(other)]
            along, across = route[end][::-1] if down else route[end]
            bends = detour(placed.boxes[holder], placed.boxes[node], across, along == 1.0, blockers, down)
            points = bends + points if end == "exit" else points + bends[::-1]
        routed += bool(set_points(page, cell, points) or changed)
    if group is not None:
        placed = [page.cells[key].bounds() for key in boxes]
        size = (max(x + width for x, _, width, _ in placed) + GROUP_PAD,
                max(y + height for _, y, _, height in placed) + GROUP_PAD)
        if size != group.bounds()[2:]:
            page.grow(group, *size)
            page.fit(group.cell.get("parent"))
            moved += 1
    return moved, routed


def arrange_nodes(page, operation):
    """Lay the nodes of a page, or of one group, out in layers along the connections.

    A page the user arranged in the editor (see `user_edits`) is left as it is unless `reset`
    is given."""
    fields(operation, (), ("direction", "group", "reset"))
    direction = operation.get("direction", "right")
    if direction not in ("right", "down"):
        raise EditError("direction must be right or down")
    group = None
    if "group" in operation:
        group = page.vertex(string(operation["group"], "group"))
        if not group.group:
            raise EditError(f"{group.id!r} is not a group", id=group.id)
    if flag(operation, "reset"):
        if group is not None:
            raise EditError("reset arranges the whole page; do not pass group with it")
        page.user_edits = set()  # Arranged again: nothing on the page is the user's any more.
    else:
        kept = sorted(key for key in page.user_edits if key in page.cells)
        if kept:
            return {"direction": direction, "nodes": 0, "edges": 0, "kept": kept[:20], "arranged": "nothing"}

    # Inner groups first: a group has its final size before the nodes around it are placed.
    scopes = sorted((cell for cell in page.cells.values() if cell.group
                     and (group is None or group.id in page.chain(cell.id))),
                    key=lambda cell: len(page.chain(cell.id)), reverse=True)
    moved = routed = 0
    for scope in scopes + ([None] if group is None else []):
        nodes, edges = arrange_scope(page, direction, scope)
        moved, routed = moved + nodes, routed + edges
    if group is None and not any(cell.edge for cell in page.cells.values()):
        raise EditError("Nothing to arrange: this page has no connections")
    if not moved and not routed:
        return None
    result = {"direction": direction, "nodes": moved, "edges": routed}
    if group is not None:
        result["id"] = group.id
    return result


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


def is_sequence(page, frame):
    """A frame that `add_sequence` drew: a UML frame holding lifelines named after it."""
    if not (frame.vertex and frame.style_value("shape") == "umlFrame" and frame.style_value("container") == "1"):
        return False
    return any(cell.cell.get("parent") == frame.id and cell.style_value("shape") == "umlLifeline"
               and cell.id.startswith(frame.id + ".") for cell in page.cells.values())


def sequence_frame(page, cell):
    """The frame of the sequence diagram that lays this cell out, or None."""
    frame = page.cells.get(cell.cell.get("parent"))
    return frame if frame is not None and is_sequence(page, frame) else None


def sequence_dependents(page, frame, cell, cascade):
    """What goes with a removed part of a sequence diagram, beyond the cells attached to it."""
    sequence = Sequence(page, frame)
    if cell.id in sequence.lanes:
        if len(sequence.lanes) == 1:
            raise EditError("A sequence needs a participant; remove its frame to remove all of it")
        own = set()

        def notes(rows):
            for row in rows:
                if row.get("over") == [cell.id]:
                    own.add(row["id"])  # A note over this participant alone
                for section in row.get("sections", ()):
                    notes(section["rows"])

        notes(sequence.rows)
        return own
    inside = set()

    def collect(rows, found):
        for row in rows:
            if found:
                inside.add(row["id"])
            for section in row.get("sections", ()):
                collect(section["rows"], found or row["id"] == cell.id)

    if cascade:  # A fragment goes with the rows in it; without cascade only its box goes
        collect(sequence.rows, False)
    return inside


def lane_gaps(count, needs):
    """Distances between neighbouring lifelines. Each need is (first lane, last lane, width): a label
    between those two lanes that wide. Only the lanes a long label spans move apart."""
    gaps = [SEQ_GAP] * (count - 1)
    for first, last, width in sorted(needs, key=lambda need: need[1] - need[0]):
        short = width - sum(gaps[first:last])
        if short > 0:
            for index in range(first, last):
                gaps[index] += math.ceil(short / (last - first))
    return gaps


def longest_line(text):
    return max((len(line) for line in text.split("\n")), default=0)


def wrapped_lines(text, width, char_width):
    """How many lines a text takes in a box that wide."""
    columns = max(8, int(width / char_width))
    return sum(len(textwrap.wrap(line, columns)) or 1 for line in text.split("\n"))


def guard(text):
    """A condition reads as [condition], the UML way."""
    text = label_value(text)
    return text if not text or text.startswith("[") else f"[{text}]"


class Sequence:
    """A sequence diagram as its frame shows it now: the lifelines from left to right and the rows
    from top to bottom, fragments holding the rows inside them. It is read from the cells, so what
    the user changed in the editor counts. `draw` lays the frame out again from the rows."""

    def __init__(self, page, frame):
        self.page, self.frame, self.prefix = page, frame, frame.id + "."
        children = [cell for cell in page.cells.values() if cell.cell.get("parent") == frame.id]
        lanes = [cell for cell in children
                 if cell.vertex and cell.style_value("shape") == "umlLifeline" and cell.bounds() is not None]
        self.lanes = [cell.id for cell in sorted(lanes, key=lambda cell: cell.bounds()[0])]
        self.numbers = {"row": 0, "frag": 0}  # The highest numbers in the IDs of generated cells
        self.used = set()
        self.rows = self.read(children)

    def name(self, cell_id):
        """The ID without the frame's prefix, as requests and outlines name participants and rows."""
        return cell_id[len(self.prefix):] if cell_id.startswith(self.prefix) else cell_id

    def full(self, cell_id):
        return self.prefix + cell_id if self.prefix + cell_id in self.page.cells else cell_id

    def centre(self, lane):
        x, _, width, _ = self.page.cells[lane].bounds()
        return x + width / 2

    def read(self, children):
        lanes = set(self.lanes)
        parts = {}  # Fragment number -> its box, lines and labels
        found = []
        for cell in children:
            name = self.name(cell.id) if cell.id.startswith(self.prefix) else ""
            number = re.fullmatch(r"(msg|note|divider|frag)-([0-9]+).*", name)
            if number:
                counter = "frag" if number[1] == "frag" else "row"
                self.numbers[counter] = max(self.numbers[counter], int(number[2]))
            if cell.edge:
                source, target = cell.cell.get("source"), cell.cell.get("target")
                if source in lanes and target in lanes:
                    _, top, _, height = self.page.cells[source].bounds()
                    try:
                        at = top + float(cell.style_value("exitY") or 0) * height
                    except ValueError:
                        at = top
                    found.append({"type": "message", "id": cell.id, "from": source, "to": target,
                                  "label": cell.label(), "reply": cell.style_value("dashed") == "1", "at": at})
            elif cell.id in lanes or cell.bounds() is None:
                continue
            elif SEQ_TEXT.fullmatch(name):
                x, y, width, _ = cell.bounds()
                row = {"type": name.split("-")[0], "id": cell.id, "text": cell.label(), "at": y + 14}
                if cell.style_value("shape") == "note" and self.lanes:
                    row["over"] = ([lane for lane in self.lanes if x <= self.centre(lane) <= x + width]
                                   or [min(self.lanes, key=lambda lane: abs(self.centre(lane) - x - width / 2))])
                found.append(row)
            else:
                part = SEQ_PART.fullmatch(name)
                if part:
                    parts.setdefault(int(part[1]), {})[(part[2], bool(part[3]))] = cell
        boxes = []
        for cells in parts.values():
            box = cells.get((None, False))
            if box is None:
                continue
            _, top, _, height = box.bounds()
            label = cells.get((None, True))
            sections = [{"id": None, "label": label.label() if label else "", "rows": [], "at": top}]
            lines = [(key, cell) for (key, is_label), cell in cells.items() if key is not None and not is_label]
            for key, line in sorted(lines, key=lambda item: item[1].bounds()[1]):
                label = cells.get((key, True))
                sections.append({"id": line.id, "label": label.label() if label else "", "rows": [],
                                 "at": line.bounds()[1] + 4})
            boxes.append({"type": "fragment", "id": box.id, "kind": box.label(), "sections": sections,
                          "at": top, "bottom": top + height})
        boxes.sort(key=lambda box: (box["at"], -box["bottom"]))  # A box comes after the ones around it
        rows = []

        def place(row, around):
            """Put a row into the innermost fragment section around it."""
            home = rows
            for box in around:
                inside = (box["at"] <= row["at"] and row["bottom"] <= box["bottom"] if row["type"] == "fragment"
                          else box["at"] < row["at"] < box["bottom"])
                if inside:
                    home = [section for section in box["sections"] if section["at"] <= row["at"]][-1]["rows"]
            home.append(row)

        for index, box in enumerate(boxes):
            place(box, boxes[:index])
        for row in found:
            place(row, boxes)

        def sort(rows):
            rows.sort(key=lambda row: row["at"])
            for row in rows:
                for section in row.get("sections", ()):
                    sort(section["rows"])

        sort(rows)
        return rows

    # Reading a request

    def new(self, kind):
        counter = "frag" if kind == "frag" else "row"
        while True:
            self.numbers[counter] += 1
            cell_id = f"{self.prefix}{kind}-{self.numbers[counter]}"
            if cell_id not in self.page.cells:
                return cell_id

    def lane(self, key, index=None):
        cell_id = self.full(key)
        if cell_id not in self.lanes:
            details = {} if index is None else {"item": index}
            raise EditError(f"Unknown participant {key!r}", "unknown_cell",
                            participants=[self.name(lane) for lane in self.lanes], **details)
        return cell_id

    def add_lane(self, participant, index):
        """Add a lifeline; `after` or `before` names the participant it stands next to."""
        if not isinstance(participant, dict):
            raise EditError("Each participant must be an object", participant=index)
        fields(participant, ("id", "label"), ("kind", "after", "before"))
        key = string(participant["id"], "participant id")
        if (not ID_PATTERN.fullmatch(key) or self.prefix + key in self.page.cells
                or SEQ_RESERVED.fullmatch(key)):
            raise EditError(f"Invalid, reserved or duplicate participant ID {key!r}", participant=index)
        if "after" in participant and "before" in participant:
            raise EditError("Give after or before, not both", participant=index)
        at = len(self.lanes)
        for side, shift in (("after", 1), ("before", 0)):
            if side in participant:
                at = self.lanes.index(self.lane(string(participant[side], side))) + shift
        if len(self.lanes) >= SEQ_MAX_PARTICIPANTS:
            raise EditError(f"A sequence holds at most {SEQ_MAX_PARTICIPANTS} participants")
        style = LIFELINE_STYLE + style_colors(string(participant.get("kind", "service"), "kind"))
        cell = self.box(self.prefix + key, style, label_value(participant["label"]),
                        (0, SEQ_TOP, SEQ_LIFELINE_WIDTH, SEQ_HEADER))
        self.lanes.insert(at, cell.id)
        return cell.id

    def parse(self, entries, depth=0, top=None):
        """Rows for the `messages` of a request, with the IDs their cells will get."""
        if not isinstance(entries, list) or not entries:
            raise EditError("messages must be a non-empty array", **({} if top is None else {"item": top}))
        rows = []
        for position_, item in enumerate(entries):
            index = position_ if top is None else top
            if not isinstance(item, dict):
                raise EditError("Each message must be an object", item=index)
            try:
                if "move" in item:
                    fields(item, ("move",))
                    rows += self.take(item["move"], depth)
                elif "fragment" in item:
                    rows.append(self.parse_fragment(item, index, depth))
                elif "divider" in item:
                    fields(item, ("divider",))
                    rows.append({"type": "divider", "id": self.new("divider"), "text": label_value(item["divider"])})
                elif "note" in item:
                    fields(item, ("note",), ("over",))
                    row = {"type": "note", "id": self.new("note"), "text": label_value(item["note"])}
                    if "over" in item:
                        over = item["over"] if isinstance(item["over"], list) else [item["over"]]
                        if not over:
                            raise EditError("over names one participant or a list of them")
                        lanes = {self.lane(string(key, "over"), index) for key in over}
                        row["over"] = [lane for lane in self.lanes if lane in lanes]
                    rows.append(row)
                else:
                    fields(item, ("from", "to"), ("label", "reply"))
                    ends = [self.lane(string(item[end], end), index) for end in ("from", "to")]
                    rows.append({"type": "message", "id": self.new("msg"), "from": ends[0], "to": ends[1],
                                 "label": label_value(item.get("label", "")), "reply": flag(item, "reply")})
            except EditError as error:
                error.details.setdefault("item", index)
                raise
        return rows

    def parse_fragment(self, item, index, depth):
        fields(item, ("fragment", "messages"), ("label", "else"))
        kind = string(item["fragment"], "fragment")
        if kind not in SEQ_FRAGMENTS:
            raise EditError(f"fragment must be one of {sorted(SEQ_FRAGMENTS)}", item=index)
        if depth >= SEQ_MAX_DEPTH:
            raise EditError(f"Fragments nest at most {SEQ_MAX_DEPTH} deep", item=index)
        others = item.get("else", [])
        if not isinstance(others, list) or (others and kind not in SEQ_ELSE_FRAGMENTS):
            raise EditError(f"else is a list of sections, only for {sorted(SEQ_ELSE_FRAGMENTS)}", item=index)
        box = self.new("frag")
        sections = [{"id": None, "label": guard(item.get("label", "")),
                     "rows": self.parse(item["messages"], depth + 1, index)}]
        for part, section in enumerate(others, 1):
            if not isinstance(section, dict):
                raise EditError("Each else section must be an object", item=index)
            fields(section, ("messages",), ("label",))
            sections.append({"id": f"{box}-else-{part}", "label": guard(section.get("label", "")),
                             "rows": self.parse(section["messages"], depth + 1, index)})
        return {"type": "fragment", "id": box, "kind": kind, "sections": sections}

    def branch(self, rows, place, depth, item):
        """Open a new section of an `alt` or `par` at the place: after the fragment as its last
        section, or inside one of its sections, which ends there. What follows goes into the new one."""
        fields(item, ("else", "messages"))
        index = rows.index(place)
        before = rows[index - 1] if index else None

        def holder(found):
            for row in found:
                for number, section in enumerate(row.get("sections", ())):
                    if section["rows"] is rows:
                        return row, number
                    hit = holder(section["rows"])
                    if hit:
                        return hit
            return None

        inside = holder(self.rows)
        if before is not None and before.get("kind") in SEQ_ELSE_FRAGMENTS:
            fragment, at, tail = before, len(before["sections"]), []
            depth += 1
            rows.remove(place)
        elif inside and inside[0]["kind"] in SEQ_ELSE_FRAGMENTS:
            fragment, at = inside[0], inside[1] + 1
            tail = rows[index + 1:]
            del rows[index:]
        else:
            raise EditError("else adds a section to an alt or a par: place it after that fragment or after a step in it")
        number = 1
        while f"{fragment['id']}-else-{number}" in self.page.cells or any(
                section["id"] == f"{fragment['id']}-else-{number}" for section in fragment["sections"]):
            number += 1
        section = {"id": f"{fragment['id']}-else-{number}", "label": guard(item["else"]),
                   "rows": self.parse(item["messages"], depth) + [place] + tail}
        fragment["sections"].insert(at, section)
        return section["rows"], depth, section["id"]

    def take(self, value, depth):
        """Take rows that are there out of their place, for a request that moves them: one step, or
        the steps from the first through the last of a pair. A fragment moves with what is in it."""
        ends = value if isinstance(value, list) else [value]
        if len(ends) not in (1, 2) or not all(isinstance(end, str) and end for end in ends):
            raise EditError("move names a step, or the first and the last of a run of steps")
        rows, first, _ = self.slot(ends[0], False)
        others, last, _ = self.slot(ends[-1], False)
        if others is not rows or last < first or any("type" not in row for row in (rows[first], rows[last])):
            raise EditError("move takes steps of one section, the first above the last")
        taken = [row for row in rows[first:last + 1] if row["type"] != "slot"]
        rows[first:last + 1] = [row for row in rows[first:last + 1] if row["type"] == "slot"]

        def height(row):
            return 1 + max((height(inner) for section in row["sections"] for inner in section["rows"]),
                           default=0) if row["type"] == "fragment" else 0

        if any(depth + height(row) > SEQ_MAX_DEPTH for row in taken):
            raise EditError(f"Fragments nest at most {SEQ_MAX_DEPTH} deep")
        return taken

    def slot(self, cell_id, after):
        """Where new rows go: the list, the index in it and the fragment depth there."""
        cell_id = self.full(cell_id)

        def search(rows, depth):
            for index, row in enumerate(rows):
                if row["id"] == cell_id:
                    return rows, index + after, depth
                sections = row.get("sections", ())
                for number, section in enumerate(sections):
                    if section["id"] == cell_id:  # The line that opens a section
                        return ((section["rows"], 0, depth + 1) if after
                                else (sections[number - 1]["rows"], len(sections[number - 1]["rows"]), depth + 1))
                    hit = search(section["rows"], depth + 1)
                    if hit:
                        return hit
            return None

        hit = search(self.rows, 0)
        if hit is None:
            raise EditError(f"{cell_id!r} is not a row of this sequence", "unknown_cell")
        return hit

    # Laying out

    def prune(self, rows):
        """Drop the sections and fragments that removals left empty."""
        kept = []
        for row in rows:
            if row["type"] == "fragment":
                sections = row["sections"]
                for section in sections:
                    section["rows"] = self.prune(section["rows"])
                filled = [section for section in sections[1:] if section["rows"]]
                if not sections[0]["rows"] and filled:
                    # The first branch is gone: the next one takes its place under the header.
                    sections[0]["rows"], sections[0]["label"] = filled[0]["rows"], filled[0]["label"]
                    row["relabel"] = True
                    filled = filled[1:]
                row["sections"] = [sections[0]] + filled
                if not sections[0]["rows"]:
                    continue
            kept.append(row)
        return kept

    def layout(self):
        """Where everything goes: lifelines by the labels between them, rows from the top down."""
        self.rows = self.prune(self.rows)
        lane_index = {lane: index for index, lane in enumerate(self.lanes)}
        last = len(self.lanes) - 1
        half = SEQ_LIFELINE_WIDTH // 2
        title = self.frame.label()
        needs = []
        reach = half + SEQ_PAD  # From the centre of the last lifeline to the right edge of the frame
        whole = max(120, len(title) * 8 + 40) + SEQ_PAD
        count = 0

        def measure(rows, depth):
            nonlocal reach, whole, count
            for row in rows:
                count += 1
                if row["type"] == "message":
                    text = min(SEQ_MAX_LABEL, math.ceil(longest_line(row["label"]) * 6.5) + 44)
                    first, second = sorted((lane_index[row["from"]], lane_index[row["to"]]))
                    if first != second:
                        needs.append((first, second, text))
                    elif first < last:  # The label of a loop stands to the right of it
                        needs.append((first, first + 1, text + 16))
                    else:
                        reach = max(reach, text + 20)
                elif row["type"] == "fragment":
                    inset = 8 + depth * SEQ_FRAGMENT_INSET
                    for number, section in enumerate(row["sections"]):
                        count += 1
                        whole = max(whole, len(section["label"]) * 7 + (16 if number else 80) + 2 * inset)
                        measure(section["rows"], depth + 1)

        measure(self.rows, 0)
        if count > SEQ_MAX_ITEMS * 2:
            raise EditError(f"A sequence holds at most {SEQ_MAX_ITEMS} rows")
        gaps = lane_gaps(len(self.lanes), needs)
        short = whole - (SEQ_PAD + sum(gaps) + reach)
        if short > 0 and gaps:
            gaps = [gap + math.ceil(short / len(gaps)) for gap in gaps]
        elif short > 0:
            reach += short
        lefts = [SEQ_PAD + sum(gaps[:index]) for index in range(len(self.lanes))]
        width = lefts[-1] + half + reach
        centres = {lane: left + half for lane, left in zip(self.lanes, lefts)}

        placed, boxes = [], []
        row_y = SEQ_TOP + SEQ_HEADER + SEQ_ROW // 2

        def walk(rows, depth):
            nonlocal row_y
            for row in rows:
                if row["type"] == "message":
                    end_y = row_y + 20 if row["from"] == row["to"] else row_y
                    placed.append((row, row_y, end_y))
                    row_y = end_y + SEQ_ROW
                elif row["type"] == "fragment":
                    box = {"row": row, "depth": depth, "top": row_y - SEQ_ROW // 2 + 6, "lines": []}
                    boxes.append(box)  # Before the boxes inside it, which then draw on top
                    row_y += SEQ_ROW
                    for number, section in enumerate(row["sections"]):
                        if number:
                            box["lines"].append(row_y - SEQ_ROW // 2 + 6)
                            row_y += SEQ_ROW
                        walk(section["rows"], depth + 1)
                    box["bottom"] = row_y - SEQ_ROW // 2 + 2
                    row_y += SEQ_FRAGMENT_END
                else:
                    if row.get("over"):
                        left, right = centres[row["over"][0]], centres[row["over"][-1]]
                        wide = (right - left + 120 if right > left
                                else min(SEQ_NOTE_WIDTH, max(100, math.ceil(longest_line(row["text"]) * 6.2) + 22)))
                        x = (left + right - wide) // 2
                        high = max(28, wrapped_lines(row["text"], wide - 16, 6.2) * 15 + 12)
                    else:
                        # Inside a fragment, stay within its borders.
                        x = 8 + depth * SEQ_FRAGMENT_INSET + (4 if depth else 0)
                        wide = width - 2 * x
                        high = 28 if row["type"] == "divider" else max(
                            28, wrapped_lines(row["text"], wide - 16, 6.6) * 16 + 6)
                    placed.append((row, row_y, (x, row_y - 14, wide, high)))
                    row_y += SEQ_ROW + high - 28

        walk(self.rows, 0)
        lifeline = row_y - SEQ_TOP + SEQ_ROW // 2
        return {"width": width, "height": SEQ_TOP + lifeline + SEQ_PAD, "lifeline": lifeline, "lefts": lefts,
                "centres": centres, "rows": placed, "boxes": boxes}

    def box(self, cell_id, style, label, bounds):
        """The vertex with this ID at these bounds. An existing one keeps its style and label."""
        cell = self.page.cells.get(cell_id)
        x, y, width, height = (f"{value:g}" for value in bounds)
        if cell is None:
            element = ET.Element("mxCell", id=new_id(self.page, cell_id), vertex="1", parent=self.frame.id,
                                 style=style)
            ET.SubElement(element, "mxGeometry", x=x, y=y, width=width, height=height, attrib={"as": "geometry"})
            cell = self.page.append(element)
            cell.set_label(label)
        else:
            geometry = cell.geometry()
            for key, value in (("x", x), ("y", y), ("width", width), ("height", height)):
                geometry.set(key, value)
        self.used.add(cell_id)
        return cell

    def draw(self, plan=None):
        """Write the layout into the cells: new rows get cells, the others move."""
        plan = plan or self.layout()
        page, frame = self.page, self.frame
        width, height = plan["width"], plan["height"]
        if frame.bounds()[2:] != (width, height):
            page.grow(frame, width, height)  # Makes room on the page when the frame gets larger
        for lane, left in zip(self.lanes, plan["lefts"]):
            self.box(lane, "", "", (left, SEQ_TOP, SEQ_LIFELINE_WIDTH, plan["lifeline"]))

        for box in plan["boxes"]:
            row, top = box["row"], box["top"]
            inset = 8 + box["depth"] * SEQ_FRAGMENT_INSET
            wide = width - 2 * inset
            first = row["sections"][0]
            self.box(row["id"], FRAGMENT_STYLE, row["kind"], (inset, top, wide, box["bottom"] - top))
            if first["label"]:
                label = self.box(row["id"] + "-label", CONDITION_STYLE, first["label"],
                                 (inset + 64, top, wide - 72, 20))
                if row.get("relabel"):
                    label.set_label(first["label"])
            for section, line_y in zip(row["sections"][1:], box["lines"]):
                self.box(section["id"], SECTION_STYLE, "", (inset, line_y - 4, wide, 8))
                # The branches of a `par` need no name; the others of an `alt` are the else.
                text = section["label"] or ("[else]" if row["kind"] == "alt" else "")
                if text:
                    self.box(section["id"] + "-label", CONDITION_STYLE, text, (inset + 4, line_y + 2, wide - 8, 20))

        def fraction(row_y):
            return str(round((row_y - SEQ_TOP) / plan["lifeline"], 4))

        for row, row_y, extra in plan["rows"]:
            if row["type"] != "message":
                style = (DIVIDER_STYLE if row["type"] == "divider" else
                         SEQ_NOTE_STYLE if row.get("over") else NOTE_STYLE)
                self.box(row["id"], style, row["text"], extra)
                continue
            cell = page.cells.get(row["id"])
            if cell is None:
                style = MESSAGE_STYLE + ("dashed=1;endArrow=open;endFill=0;" if row["reply"]
                                         else "endArrow=block;endFill=1;")
                element = ET.Element("mxCell", id=new_id(page, row["id"]), edge="1", parent=frame.id,
                                     source=row["from"], target=row["to"], style=style)
                ET.SubElement(element, "mxGeometry", attrib={"as": "geometry", "relative": "1"})
                cell = page.append(element)
                cell.set_label(row["label"])
            geometry = cell.cell.find("mxGeometry")
            points = geometry.find("Array[@as='points']")
            if points is not None:
                geometry.remove(points)
            values = {"exitX": "0.5", "exitY": fraction(row_y), "entryX": "0.5", "entryY": fraction(extra)}
            if row["from"] == row["to"]:
                # A message to the same participant loops out to the right, its label beside it.
                values.update(align="left", spacingLeft="4", verticalAlign="middle")
                points = ET.SubElement(geometry, "Array", attrib={"as": "points"})
                for point_y in (row_y, extra):
                    ET.SubElement(points, "mxPoint", x=str(plan["centres"][row["from"]] + 48), y=str(point_y))
            elif cell.style_value("verticalAlign") == "middle":  # It was a loop before
                cell.drop_style({"align", "spacingLeft"})
                values["verticalAlign"] = "bottom"
            cell.update_style(values)

        # What belonged to rows that are gone: the label of a removed fragment, the line of a merged section.
        for cell in [cell for cell in page.cells.values() if cell.cell.get("parent") == frame.id]:
            name = self.name(cell.id) if cell.id.startswith(self.prefix) else ""
            if cell.vertex and cell.id not in self.used and (SEQ_TEXT.fullmatch(name) or SEQ_PART.fullmatch(name)):
                page.root.remove(page.cells.pop(cell.id).element)
        return plan

    def steps(self):
        """The rows as lines of text, top to bottom, each with the ID to address it by."""
        lines = []

        def walk(rows, pad):
            for row in rows:
                if row["type"] == "message":
                    text = f"{self.name(row['from'])} {'-->' if row['reply'] else '->'} {self.name(row['to'])}"
                    label = " ".join(row["label"].split())
                    lines.append(f"{pad}{text}{': ' + label if label else ''} [{row['id']}]")
                elif row["type"] == "fragment":
                    for number, section in enumerate(row["sections"]):
                        opener = "else" if number else row["kind"]
                        label = f" {section['label']}" if section["label"] not in ("", "[else]") else ""
                        lines.append(f"{pad}{opener}{label} [{section['id'] or row['id']}]")
                        walk(section["rows"], pad + "  ")
                    lines.append(pad + "end")
                else:
                    text = " ".join(row["text"].split())
                    if row["type"] == "divider":
                        lines.append(f"{pad}== {text} == [{row['id']}]")
                    else:
                        over = " over " + ", ".join(self.name(lane) for lane in row["over"]) if row.get("over") else ""
                        lines.append(f"{pad}note{over}: {text} [{row['id']}]")

        walk(self.rows, "")
        return lines


def first_move(entries):
    """The first step a request moves, to keep its place for what the request adds."""
    for item in entries if isinstance(entries, list) else ():
        if not isinstance(item, dict):
            continue
        if "move" in item:
            return item["move"][0] if isinstance(item["move"], list) and item["move"] else item["move"]
        sections = [item] + [section for section in item.get("else", ()) if isinstance(section, dict)]
        for section in sections if isinstance(item.get("else", []), list) else [item]:
            found = first_move(section.get("messages"))
            if found is not None:
                return found
    return None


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

    title = label_value(operation.get("title", ""))
    element = ET.Element("mxCell", id=frame_id, vertex="1", parent=page.layer(),
                         style=FRAME_STYLE + f"width={max(120, len(title) * 8 + 40)};")
    geometry = ET.SubElement(element, "mxGeometry", x="0", y="0", width="0", height="0", attrib={"as": "geometry"})
    frame = page.append(element)
    frame.set_label(title)
    sequence = Sequence(page, frame)
    for index, participant in enumerate(participants):
        if isinstance(participant, dict):
            fields(participant, ("id", "label"), ("kind",))
        sequence.add_lane(participant, index)
    sequence.rows = sequence.parse(items)
    plan = sequence.layout()
    width, height = plan["width"], plan["height"]
    x, y = page.placement(operation.get("placement"), width, height, moving=frame_id)
    position(geometry, x, y)
    geometry.set("width", str(width))
    geometry.set("height", str(height))
    sequence.draw(plan)
    return {"id": frame_id, "x": x, "y": y, "width": width, "height": height}


def edit_sequence(page, operation):
    """Add participants and rows to a sequence diagram that is there. The frame is laid out again;
    the rows that were there keep their cells, so what the user styled stays."""
    fields(operation, ("id",), ("participants", "messages", "after", "before"))
    frame = page.get(string(operation["id"], "id"))
    if not is_sequence(page, frame):
        raise EditError(f"{frame.id!r} is not a sequence diagram drawn by add_sequence")
    if "participants" not in operation and "messages" not in operation:
        raise EditError("Give participants, messages or both")
    if "after" in operation and "before" in operation:
        raise EditError("Give after or before, not both")
    sequence = Sequence(page, frame)
    added = []
    participants = operation.get("participants", [])
    if not isinstance(participants, list):
        raise EditError("participants must be an array of objects")
    for index, participant in enumerate(participants):
        added.append(sequence.add_lane(participant, index))
    if "messages" in operation:
        rows, index, depth = sequence.rows, len(sequence.rows), 0
        moved = first_move(operation["messages"])
        if moved is not None and "after" not in operation and "before" not in operation:
            if any(isinstance(item, dict) and "move" in item for item in operation["messages"]):
                raise EditError("Give after or before to say where the steps move")
            # Steps that move into a new fragment around them stay where the first one was.
            rows, index, depth = sequence.slot(string(moved, "move"), False)
        for key in ("after", "before"):
            if key in operation:
                rows, index, depth = sequence.slot(string(operation[key], key), key == "after")
        items = operation["messages"]
        if not isinstance(items, list) or not items:
            raise EditError("messages must be a non-empty array")
        known = set(page.cells)
        place = {"type": "slot", "id": None}  # Holds the place while steps move out of the rows around it
        rows.insert(index, place)
        for number, item in enumerate(items):
            try:
                if isinstance(item, dict) and "else" in item and "fragment" not in item:
                    rows, depth, section = sequence.branch(rows, place, depth, item)
                    added.append(section)
                    continue
                new = sequence.parse([item], depth)
            except EditError as error:
                error.details["item"] = number
                raise
            index = rows.index(place)
            rows[index:index] = new
            added += [row["id"] for row in new if row["id"] not in known]

        def reachable(found):
            return found is rows or any(reachable(section["rows"]) for row in found
                                        for section in row.get("sections", ()))

        if not reachable(sequence.rows):
            raise EditError("A fragment cannot move into itself")
        rows.remove(place)
    elif "after" in operation or "before" in operation:
        raise EditError("after and before place messages; a participant carries its own")
    plan = sequence.draw()
    return {"id": frame.id, "added": added, "width": plan["width"], "height": plan["height"]}


OPERATIONS = {
    "add_node": add_node, "connect": connect, "set_label": set_label,
    "move_node": move_node, "remove": remove, "add_sequence": add_sequence,
    "add_group": add_group, "set_kind": set_kind, "set_color": set_color,
    "set_edge": set_edge, "layout": arrange_nodes, "add_table": add_table, "set_rows": set_rows,
    "edit_sequence": edit_sequence,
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
        if not autosave:
            # What the agent wrote: cells that differ from it later were changed in the editor.
            registry.keep_agent_write(path, data)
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
        saved = atomic_save(path, data, revision, autosave)
        if not autosave:
            # A whole file from the agent is the agent's: no cell in it is the user's.
            registry.keep_user_cells(path, {})
        return {"revision": saved}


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
        edges = [cell for cell in page.cells.values() if cell.edge]
        entry = {
            "id": key, "name": item.get("name", key),
            "edges": len(edges),
            "nodes": page.outline(limit, geometry),
        }
        # What connects to what, by ID, so one read is enough to pick a diagram up.
        links = [f"{cell.cell.get('source')} -> {cell.cell.get('target')}"
                 + (": " + " ".join(cell.label().split()) if cell.label() else "")
                 for cell in edges if cell.cell.get("source") and cell.cell.get("target")
                 and cell.cell.get("source") in page.cells
                 and not any(shape in page.cells[cell.cell.get("source")].cell.get("style", "")
                             for shape in layout.SEQUENCE_SHAPES)]
        if links:
            entry["links"] = links if limit is None else links[:limit]
            if limit is not None and len(links) > limit:
                entry["links"].append(f"... {len(links) - limit} more")
        sequences = []
        for cell in page.cells.values():
            if is_sequence(page, cell):
                sequence = Sequence(page, cell)
                steps = sequence.steps()
                if limit is not None and len(steps) > limit:
                    steps = steps[:limit] + [f"... {len(steps) - limit} more"]
                sequences.append({"id": cell.id,
                                  "participants": [f"{page.cells[lane].label()} [{lane}]" for lane in sequence.lanes],
                                  "steps": steps})
        if sequences:
            entry["sequences"] = sequences
        found = len(page_problems(page))
        if found:
            entry["problems"] = found  # `check` lists them.
        pages.append(entry)
    return {"path": str(path), "revision": snapshot["version"], "pages": pages}


def page_problems(page):
    """What a reader would trip over on a page: overlapping nodes, arrows through nodes, labels on nodes."""
    # A box drawn around other nodes, such as a panel behind them, is a backdrop, not an overlap.
    pairs = [pair for pair in sorted(page.overlaps())
             if not any(not page.cells[a].group and layout.contains(page.cells[a].bounds(), page.cells[b].bounds())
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


def drawn_state(page, cell):
    """What the editor can change about a cell's place: a node's box and container, a
    connection's ends, sides and bend points."""
    def num(value):
        return round(layout.number(value, 0.0), 1)
    element = cell.cell
    if cell.vertex:
        box = cell.bounds()
        return ("node", element.get("parent"), box and tuple(round(value, 1) for value in box))
    if cell.edge:
        sides = tuple(num(cell.style_value(key)) if cell.style_value(key) is not None else None
                      for key in ("exitX", "exitY", "entryX", "entryY"))
        geometry = element.find("mxGeometry")
        points = () if geometry is None else tuple(
            (num(item.get("x")), num(item.get("y"))) for item in geometry.findall("Array[@as='points']/mxPoint"))
        return ("edge", element.get("source"), element.get("target"), sides, points)
    return None


def user_edits(baseline, page_id, page):
    """Cells of a page that were added, moved or reconnected since the agent last wrote the file.
    Empty when that is unknown."""
    if baseline is None:
        return set()
    document = baseline
    if page_id not in document.pages:
        # A page drawn in the editor: all of it is the user's.
        return {key for key, cell in page.cells.items() if drawn_state(page, cell) and not page.is_layer(key)}
    try:
        before = document.model(page_id)
    except EditError:
        return set()
    changed = set()
    for key, cell in page.cells.items():
        state = drawn_state(page, cell)
        if state is None or page.is_layer(key):
            continue
        if key not in before.cells or drawn_state(before, before.cells[key]) != state:
            changed.add(key)
    return changed


def user_cells(path, xml):
    """Cells of every page that are the user's: those remembered, and those changed in the editor
    since the agent's last write. Call before an agent write moves that record on."""
    found = registry.user_cells(path)
    baseline = registry.agent_write(path)
    try:
        document = Document(xml)
        baseline = None if baseline is None else Document(baseline)
    except (EditError, ET.ParseError, ValueError):
        return found
    result = {}
    for key in document.pages:
        try:
            page = document.model(key)
        except EditError:
            continue
        cells = (found.get(key, set()) | user_edits(baseline, key, page)) & set(page.cells)
        if cells:
            result[key] = cells
    return result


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
        # Cells the user placed or connected in the editor stay theirs until a layout with reset.
        remembered = user_cells(path, snapshot["xml"])
        edited = {}
        overlapping = {}
        routed = {}
        changes = []
        for index, operation in enumerate(operations):
            try:
                name = operation.get("op") if isinstance(operation, dict) else None
                if name in PAGE_OPERATIONS:
                    result = PAGE_OPERATIONS[name](document, operation)
                    if name in ("remove_page", "add_page"):
                        # A page written anew is the agent's.
                        edited.pop(operation["id"], None)
                        remembered.pop(operation["id"], None)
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
                        edited[target].user_edits = set(remembered.get(target, set()))
                        overlapping[target] = edited[target].overlaps()
                        routed[target] = set(layout.problems(edited[target]))
                    result = edited[target].apply(operation)
                    if result is not None and "removed" in result:
                        # An ID the agent uses again names a new cell, not the user's.
                        edited[target].user_edits -= set(result["removed"])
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
            found = {**remembered, **{key: page.user_edits & set(page.cells) for key, page in edited.items()}}
            registry.keep_user_cells(path, {key: cells for key, cells in found.items() if key in document.pages})
        result = {"revision": revision, "changes": changes}
        if page_id is not None:
            result["page"] = page_id
        warnings = [{"overlap": list(pair), "page": key} for key, page in edited.items()
                    for pair in sorted(page.overlaps() - overlapping[key])]
        remaining = [{**problem, "page": key} for key, page in edited.items() for problem in page_problems(page)]
        for key, page in edited.items():
            added = [item for item in layout.problems(page) if item not in routed[key]]
            warnings += [{**entry, "page": key} for entry in layout.report(page, added)]
        if warnings:
            result["warnings"] = warnings[:PROBLEM_LIMIT]
        # Warnings name what this batch added. Say how much is wrong in all, so a quiet batch on a
        # page with old problems does not read as a clean page.
        if remaining:
            result["problems"] = len(remaining)
            if not warnings:
                # Nothing new, but not clean either: name what is still there, so a fix that did
                # not work is not mistaken for one that did.
                result["remaining"] = remaining[:5]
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
        found = user_cells(path, snapshot["xml"])
        found.pop(page_id, None)  # The page is the agent's now; the others keep what the user did.
        saved = atomic_save(path, output, revision)
        registry.keep_user_cells(path, found)
        return {"revision": saved, "page": page_id}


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
