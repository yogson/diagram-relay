"""Find what a reader would trip over on a page: arrows drawn through nodes and labels on top of them.

The agent that edits the file does not see the picture. These checks estimate where draw.io routes
each connection from the node boxes, the connection sides and its bend points, and name the nodes in
the way. The routes are estimates, so a finding means "look here", not a measured fact.
"""
import math

ORTHOGONAL = {"orthogonalEdgeStyle", "elbowEdgeStyle", "entityRelationEdgeStyle", "segmentEdgeStyle"}
SEQUENCE_SHAPES = ("shape=umlFrame", "shape=umlLifeline")  # Laid out by add_sequence
INSET = 3  # Touching a border is not crossing
MIN_CROSSING = 6  # Shortest run through a node that counts
STEP = 20  # How far draw.io steps out of a fixed side before turning
OUTWARD = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}
EDGE_FONT = 11  # draw.io's default font size
CHAR_WIDTH = 0.55  # Average glyph width as a share of the font size
LINE_HEIGHT = 1.25
AXIS = {"left": "h", "right": "h", "top": "v", "bottom": "v"}
SIDE_POINT = {"left": (0, 0.5), "right": (1, 0.5), "top": (0.5, 0), "bottom": (0.5, 1)}


def styles(cell):
    result = {}
    for part in cell.cell.get("style", "").split(";"):
        name, _, value = part.partition("=")
        if name:
            result[name] = value
    return result


def number(value, default=None):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def point(element, origin=(0.0, 0.0)):
    if element is None:
        return None
    x, y = number(element.get("x"), 0.0), number(element.get("y"), 0.0)
    return origin[0] + x, origin[1] + y


def clip(start, end, box):
    """The part of a segment inside a box, as its length, or 0."""
    (x1, y1), (x2, y2) = start, end
    left, top, width, height = box
    low, high = 0.0, 1.0
    for delta, near, far in ((x2 - x1, left - x1, left + width - x1), (y2 - y1, top - y1, top + height - y1)):
        if abs(delta) < 1e-9:
            if near > 0 or far < 0:
                return 0.0
            continue
        first, second = sorted((near / delta, far / delta))
        low, high = max(low, first), min(high, second)
        if low >= high:
            return 0.0
    return (high - low) * math.hypot(x2 - x1, y2 - y1)


def shrink(box, by=INSET):
    x, y, width, height = box
    return x + by, y + by, max(0.0, width - 2 * by), max(0.0, height - 2 * by)


def contains(outer, inner):
    return (outer[0] <= inner[0] and outer[1] <= inner[1] and outer[0] + outer[2] >= inner[0] + inner[2]
            and outer[1] + outer[3] >= inner[1] + inner[3] and outer[2] * outer[3] > inner[2] * inner[3])


def intersects(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def facing_side(box, other, diagonal=None):
    """The side of a box that draw.io's orthogonal routing leaves through towards another box.

    For a box placed diagonally, with a gap on both axes, `diagonal` names the axis to leave along.
    """
    x, y, width, height = box
    ox, oy, ow, oh = other
    gap_x = max(ox - (x + width), x - (ox + ow))
    gap_y = max(oy - (y + height), y - (oy + oh))
    horizontal = "right" if ox >= x + width else "left"
    vertical = "bottom" if oy >= y + height else "top"
    if gap_x > 0 and gap_y > 0 and diagonal:
        return horizontal if diagonal == "h" else vertical
    if gap_x > 0 and (gap_y <= 0 or gap_x >= gap_y):
        return horizontal
    if gap_y > 0:
        return vertical
    return None


def fixed_side(fx, fy):
    """The side a fixed connection point sits on, from its position relative to the node."""
    distance = {"left": fx, "right": 1 - fx, "top": fy, "bottom": 1 - fy}
    return min(distance, key=distance.get)


def exit_point(box, toward):
    """Where a straight line from the centre of a box towards a point leaves the box."""
    x, y, width, height = box
    cx, cy = x + width / 2, y + height / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    scale = min((width / 2) / abs(dx) if abs(dx) > 1e-9 else math.inf,
                (height / 2) / abs(dy) if abs(dy) > 1e-9 else math.inf)
    return (cx + dx * scale, cy + dy * scale) if scale < 1 else toward


class Terminal:
    """One end of a connection: a node box with a free or fixed side, or a loose point."""

    def __init__(self, box, loose, fixed):
        self.box, self.loose, self.fixed = box, loose, fixed

    def target(self):
        if self.box is None:
            return (*self.loose, 0.0, 0.0)
        return self.box

    def centre(self):
        x, y, width, height = self.target()
        return x + width / 2, y + height / 2

    def axis(self):
        """The axis a fixed connection point leaves along, or None for a free end."""
        if self.box is None or self.fixed is None:
            return None
        return AXIS[fixed_side(*self.fixed)]

    def step_out(self, start, toward):
        """The point one step out of a fixed side, when the route has to turn there because the
        other end is not ahead of that side. None when the route can run straight on."""
        if self.box is None or self.fixed is None:
            return None
        dx, dy = OUTWARD[fixed_side(*self.fixed)]
        if (toward[0] - start[0]) * dx + (toward[1] - start[1]) * dy >= STEP:
            return None
        return start[0] + dx * STEP, start[1] + dy * STEP

    def leave(self, other, aligned=None, diagonal=None):
        """The point and axis ("h" or "v") an orthogonal route starts from, heading for another box."""
        if self.box is None:
            return self.loose, None
        x, y, width, height = self.box
        if self.fixed is not None:
            fx, fy = self.fixed
            return (x + width * fx, y + height * fy), AXIS[fixed_side(fx, fy)]
        side = facing_side(self.box, other, diagonal)
        if side is None:
            return self.centre(), None
        fx, fy = SIDE_POINT[side]
        px, py = x + width * fx, y + height * fy
        # A bend point within the node's span is reached by a straight segment, not from the middle.
        if aligned is not None:
            if AXIS[side] == "v" and x <= aligned[0] <= x + width:
                px = aligned[0]
            elif AXIS[side] == "h" and y <= aligned[1] <= y + height:
                py = aligned[1]
        return (px, py), AXIS[side]


def connect(start, end, axis_out, axis_in, near_end=False):
    """Corner points of an orthogonal run from start to end, without the start itself.

    A run that leaves and arrives along the same axis turns halfway, or one step before the end
    when `near_end` is set.
    """
    (px, py), (qx, qy) = start, end
    if abs(px - qx) < 1 or abs(py - qy) < 1:
        return [end]
    axis_out = axis_out or ("h" if abs(qx - px) >= abs(qy - py) else "v")
    if axis_in is None:
        axis_in = "v" if axis_out == "h" else "h"
    if axis_out == "h" and axis_in == "h":
        middle = qx - math.copysign(STEP, qx - px) if near_end else (px + qx) / 2
        return [(middle, py), (middle, qy), end]
    if axis_out == "v" and axis_in == "v":
        middle = qy - math.copysign(STEP, qy - py) if near_end else (py + qy) / 2
        return [(px, middle), (qx, middle), end]
    if axis_out == "h":
        return [(qx, py), end]
    return [(px, qy), end]


def route(source, target, style, bends):
    """The polyline draw.io is likely to draw for a connection."""
    if style.get("edgeStyle") not in ORTHOGONAL:
        first = bends[0] if bends else target.centre()
        last = bends[-1] if bends else source.centre()
        start = source.leave(target.target())[0] if source.fixed else (
            exit_point(source.box, first) if source.box else source.loose)
        end = target.leave(source.target())[0] if target.fixed else (
            exit_point(target.box, last) if target.box else target.loose)
        return [start, *bends, end]
    toward_target = (*bends[0], 0.0, 0.0) if bends else target.target()
    toward_source = (*bends[-1], 0.0, 0.0) if bends else source.target()
    # Between nodes placed diagonally draw.io draws one corner: out of the source sideways and into the
    # target from above or below, unless a fixed side at the other end says otherwise.
    out_axis, in_axis = None, None
    if not bends:
        out_axis = {"h": "v", "v": "h", None: "h"}[target.axis()]
        in_axis = {"h": "v", "v": "h", None: "v"}[source.axis()]
    start, axis = source.leave(toward_target, bends[0] if bends else None, out_axis)
    end, axis_in = target.leave(toward_source, bends[-1] if bends else None, in_axis)
    if not bends and source.fixed is None and target.fixed is None and source.box and target.box:
        # Two free ends leave through facing sides; boxes that touch or overlap get a straight line.
        if axis is None or axis_in is None:
            return [source.centre(), target.centre()]
    if style.get("edgeStyle") == "elbowEdgeStyle" and not bends:
        axis = axis_in = "v" if style.get("elbow") == "vertical" else "h"
    points = [start]
    tail = []
    turned = False
    if not bends:
        out, back = source.step_out(start, end), target.step_out(end, start)
        if out is not None:
            points.append(out)
            axis, turned = ("v" if axis == "h" else "h"), True
        if back is not None:
            tail, end = [end], back
            axis_in = "v" if axis_in == "h" else "h"
    for bend in bends:
        points += connect(points[-1], bend, axis, None)
        if len(points) >= 2:
            (ax, ay), (bx, by) = points[-2], points[-1]
            axis = "v" if abs(ax - bx) < abs(ay - by) else "h"
            axis = "h" if axis == "v" else "v"  # Orthogonal routes turn at each bend point.
    points += connect(points[-1], end, axis, axis_in, turned)
    return points + tail


def along(points, share):
    """The point at a share (0 to 1) of a polyline's length."""
    lengths = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
    remaining = sum(lengths) * min(1.0, max(0.0, share))
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if remaining <= length and length > 0:
            ratio = remaining / length
            return a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio
        remaining -= length
    return points[-1]


class Layout:
    def __init__(self, page):
        self.page = page
        self.cells = page.cells
        self.origins = {}
        self.boxes = {}
        for cell in self.cells.values():
            bounds = cell.bounds() if cell.vertex else None
            if bounds is not None:
                ox, oy = self.origin(cell.id)
                self.boxes[cell.id] = (ox + bounds[0], oy + bounds[1], bounds[2], bounds[3])
        parents = {cell.cell.get("parent") for cell in self.cells.values() if cell.id in self.boxes}
        # What an arrow must not run through: nodes that hold no other node, by nesting or by position.
        self.obstacles = {}
        for key, box in self.boxes.items():
            if box[2] <= 1 or box[3] <= 1 or key in parents or self.in_sequence(key):
                continue
            if any(contains(box, other) for name, other in self.boxes.items() if name != key):
                continue
            self.obstacles[key] = box

    def origin(self, cell_id):
        """Page coordinates of the container a cell's geometry is relative to."""
        if cell_id not in self.origins:
            self.origins[cell_id] = (0.0, 0.0)  # Guards against a parent cycle.
            parent = self.cells.get(self.cells[cell_id].cell.get("parent"))
            if parent is not None:
                ox, oy = self.origin(parent.id)
                bounds = parent.bounds() if parent.vertex else None
                if bounds is not None:
                    ox, oy = ox + bounds[0], oy + bounds[1]
                self.origins[cell_id] = (ox, oy)
        return self.origins[cell_id]

    def chain(self, cell_id):
        """A cell and the cells it is nested in."""
        seen = []
        while cell_id in self.cells and cell_id not in seen:
            seen.append(cell_id)
            cell_id = self.cells[cell_id].cell.get("parent")
        return seen

    def in_sequence(self, cell_id):
        return any(shape in self.cells[key].cell.get("style", "") for key in self.chain(cell_id)
                   for shape in SEQUENCE_SHAPES)

    def terminal(self, edge, style, end, origin):
        cell_id = edge.cell.get(end)
        geometry = edge.cell.find("mxGeometry")
        loose = None
        if geometry is not None:
            loose = point(geometry.find(f"mxPoint[@as='{end}Point']"), origin)
        box = self.boxes.get(cell_id)
        if box is None and loose is None:
            return None
        prefix = "exit" if end == "source" else "entry"
        fx, fy = number(style.get(prefix + "X")), number(style.get(prefix + "Y"))
        fixed = (min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))) if fx is not None and fy is not None else None
        return Terminal(box, loose, fixed if box is not None else None)

    def path(self, edge):
        """The estimated polyline of a connection, or None when it cannot be placed."""
        style = styles(edge)
        origin = self.origin(edge.id)
        source = self.terminal(edge, style, "source", origin)
        target = self.terminal(edge, style, "target", origin)
        if source is None or target is None:
            return None
        bends = []
        geometry = edge.cell.find("mxGeometry")
        if geometry is not None:
            bends = [point(item, origin) for item in geometry.findall("Array[@as='points']/mxPoint")]
        if edge.cell.get("source") == edge.cell.get("target") and source.box is not None and not bends:
            return None  # A loop on one node stays beside it.
        return route(source, target, style, bends)

    def labels(self, edge, points):
        """Estimated boxes of the texts on a connection: its own label and the labels attached to it."""
        style = styles(edge)
        found = []
        geometry = edge.cell.find("mxGeometry")
        if edge.label():
            found.append((edge.label(), geometry, style))
        for cell in self.cells.values():
            if cell.vertex and cell.cell.get("parent") == edge.id and cell.label():
                found.append((cell.label(), cell.cell.find("mxGeometry"), styles(cell)))
        boxes = []
        for text, geometry, style in found:
            share, offset = 0.5, (0.0, 0.0)
            if geometry is not None:
                share = (number(geometry.get("x"), 0.0) + 1) / 2
                offset = point(geometry.find("mxPoint[@as='offset']")) or offset
            cx, cy = along(points, share)
            size = number(style.get("fontSize"), EDGE_FONT)
            lines = text.splitlines() or [text]
            width = max(len(line) for line in lines) * size * CHAR_WIDTH
            height = len(lines) * size * LINE_HEIGHT
            boxes.append((cx + offset[0] - width / 2, cy + offset[1] - height / 2, width, height))
        return boxes

    def problems(self):
        """Findings as (kind, connection ID, node ID): "crosses" and "label_covers"."""
        found = []
        for edge in self.cells.values():
            if not edge.edge:
                continue
            ends = [edge.cell.get("source"), edge.cell.get("target")]
            if self.in_sequence(edge.id) or any(key in self.cells and self.in_sequence(key) for key in ends):
                continue
            points = self.path(edge)
            if points is None:
                continue
            related = {key for end in ends if end in self.cells for key in self.chain(end)}
            end_boxes = [self.boxes[end] for end in ends if end in self.boxes]
            labels = [shrink(box) for box in self.labels(edge, points)]
            for key, box in self.obstacles.items():
                # A node inside an end node belongs to that end. One that overlaps an end node is
                # reported as an overlap, not as a crossing too.
                own = (key in related or any(end in self.chain(key) for end in ends if end)
                       or any(intersects(other, box) for other in end_boxes))
                inner = shrink(box)
                if not own and max(clip(a, b, inner) for a, b in zip(points, points[1:])) >= MIN_CROSSING:
                    found.append(("crosses", edge.id, key))
                if any(lx < inner[0] + inner[2] and inner[0] < lx + lw and ly < inner[1] + inner[3]
                       and inner[1] < ly + lh for lx, ly, lw, lh in labels):
                    found.append(("label_covers", edge.id, key))
        return found


def problems(page):
    return Layout(page).problems()


def report(page, found):
    """Group findings by connection: {"edge", "from", "to", "crosses": [...], "label_covers": [...]}."""
    grouped = {}
    for kind, edge_id, node_id in found:
        edge = page.cells[edge_id]
        entry = grouped.setdefault(edge_id, {"edge": edge_id, "from": edge.cell.get("source"),
                                             "to": edge.cell.get("target")})
        entry.setdefault(kind, []).append(node_id)
    return [{key: value for key, value in entry.items() if value is not None} for entry in grouped.values()]
