"""Arrange connected boxes in layers, so a diagram reads in one direction.

A plain function over boxes and links, with no draw.io in it: `arrange` takes where the boxes are and
what connects them, and returns where they should go and how each connection should run. Boxes that
feed others come first, each connection points forward where the graph allows it, and a connection
that skips a layer gets a lane of its own there instead of running through the boxes.
"""
LAYER_GAP = 90  # Between two layers, without labels
NODE_GAP = 40  # Between two boxes in a layer
LANE = 24  # Room a passing connection takes in a layer
LABEL_PAD = 40  # Added to the widest label between two layers
PART_GAP = 70  # Between two parts of a diagram that no connection joins
SWEEPS = 6


def break_cycles(nodes, links):
    """Indexes of links to treat as reversed, so that the rest has no cycle.

    The walk starts from the boxes that come first now, so the present reading order wins."""
    out = {node: [] for node in nodes}
    for index, link in enumerate(links):
        out[link[1]].append((link[2], index))
    state, reversed_links = {}, set()
    for start in nodes:
        if start in state:
            continue
        state[start] = "open"
        stack = [(start, iter(out[start]))]
        while stack:
            node, rest = stack[-1]
            for target, index in rest:
                if state.get(target) == "open":
                    reversed_links.add(index)
                elif target not in state:
                    state[target] = "open"
                    stack.append((target, iter(out[target])))
                    break
            else:
                state[node] = "done"
                stack.pop()
    return reversed_links


def layering(nodes, pairs):
    """A layer for each node: every pair (a, b) puts b at least one layer after a."""
    after = {node: [] for node in nodes}
    before = {node: [] for node in nodes}
    for a, b in pairs:
        after[a].append(b)
        before[b].append(a)
    waiting = {node: len(before[node]) for node in nodes}
    ready = [node for node in nodes if not waiting[node]]
    layer = {}
    while ready:
        node = ready.pop()
        layer[node] = max((layer[other] + 1 for other in before[node]), default=0)
        for other in after[node]:
            waiting[other] -= 1
            if not waiting[other]:
                ready.append(other)
    # Longest paths push everything to the start. Shorten the connections: move a box, together
    # with the boxes right next to it on that side, one layer over whenever more of its connections
    # get shorter than longer. A queue that feeds late boxes then sits just before them.
    for _ in range(4 * len(nodes) + 4):
        for node, step in ((node, step) for node in nodes for step in (1, -1)):
            members, stack = {node}, [node]
            while stack:
                current = stack.pop()
                for other in (after if step == 1 else before)[current]:
                    if other not in members and (layer[other] - layer[current]) * step == 1:
                        members.add(other)
                        stack.append(other)
            entering = sum(1 for a, b in pairs if b in members and a not in members)
            leaving = sum(1 for a, b in pairs if a in members and b not in members)
            if (leaving - entering) * step > 0:
                for member in members:
                    layer[member] += step
                break
        else:
            break
    return layer


def crossings(layers, segments):
    """How many pairs of connection segments between neighbouring layers cross."""
    place, level = {}, {}
    for index, members in enumerate(layers):
        for position, node in enumerate(members):
            place[node], level[node] = position, index
    between = {}
    for a, b in segments:
        between.setdefault(level[a], []).append((place[a], place[b]))
    total = 0
    for ends in between.values():
        ends.sort()
        for index, (near, far) in enumerate(ends):
            total += sum(1 for other_near, other_far in ends[:index] if other_near < near and other_far > far)
    return total


def ordered(layers, up, down, segments):
    """Reorder each layer towards the average place of its neighbours; keep the best of a few sweeps."""
    best, best_score = [list(layer) for layer in layers], crossings(layers, segments)
    current = [list(layer) for layer in layers]
    for sweep in range(SWEEPS):
        forward = sweep % 2 == 0
        neighbours = up if forward else down
        indexes = range(1, len(current)) if forward else range(len(current) - 2, -1, -1)
        for index in indexes:
            other = current[index - 1] if forward else current[index + 1]
            place = {node: position for position, node in enumerate(other)}
            own = {node: position for position, node in enumerate(current[index])}

            def key(node):
                near = [place[item] for item in neighbours[node] if item in place]
                # A node with no neighbour on that side stays where it is among the others.
                return sum(near) / len(near) if near else own[node] * len(other) / max(1, len(current[index]))
            current[index] = sorted(current[index], key=key)
        score = crossings(current, segments)
        if score < best_score:
            best, best_score = [list(layer) for layer in current], score
    return best


def spread(wanted, distances):
    """Centres closest to the wanted ones that keep the order and the distances between neighbours."""
    offsets = [0.0]
    for distance in distances:
        offsets.append(offsets[-1] + distance)
    # Isotonic regression: merge neighbours that would swap into one block around their average.
    blocks = []
    for target, offset in zip(wanted, offsets):
        blocks.append([target - offset, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            value, count = blocks.pop()
            blocks[-1] = [(blocks[-1][0] * blocks[-1][1] + value * count) / (blocks[-1][1] + count),
                          blocks[-1][1] + count]
    values = [value for value, count in blocks for _ in range(count)]
    return [value + offset for value, offset in zip(values, offsets)]


def parts(nodes, links):
    """Groups of boxes that connections join, each with its links."""
    root = {node: node for node in nodes}

    def find(node):
        while root[node] != node:
            root[node] = root[root[node]]
            node = root[node]
        return node
    for _, source, target, *_ in links:
        root[find(source)] = find(target)
    groups = {}
    for node in nodes:
        groups.setdefault(find(node), ([], []))[0].append(node)
    for link in links:
        groups[find(link[1])][1].append(link)
    return list(groups.values())


def arrange_part(units, nodes, links):
    """One connected part, with the top-left corner of its boxes at 0, 0 and the reading direction to
    the right. Also returns how far it reaches across that direction, lanes included."""
    turned = break_cycles(nodes, links)
    pairs = [(link[2], link[1]) if index in turned else (link[1], link[2]) for index, link in enumerate(links)]
    layer = layering(nodes, pairs)
    first = min(layer.values())
    layer = {node: value - first for node, value in layer.items()}
    count = max(layer.values()) + 1

    # A link that skips layers runs through a lane in each of them.
    size = {node: (units[node][2], units[node][3]) for node in nodes}
    centre = {node: units[node][1] + units[node][3] / 2 for node in nodes}
    chains, segments = [], []
    for index, (a, b) in enumerate(pairs):
        chain = [a]
        span = layer[b] - layer[a]
        for step in range(1, span):
            lane = ("lane", index, step)
            layer[lane] = layer[a] + step
            size[lane] = (0.0, LANE)
            centre[lane] = centre[a] + (centre[b] - centre[a]) * step / span
            chain.append(lane)
        chain.append(b)
        chains.append(chain)
        segments += zip(chain, chain[1:])
    up, below = {node: [] for node in layer}, {node: [] for node in layer}
    for a, b in segments:
        below[a].append(b)
        up[b].append(a)
    layers = [[] for _ in range(count)]
    for node in sorted(layer, key=lambda key: (centre[key], str(key))):
        layers[layer[node]].append(node)
    layers = ordered(layers, up, below, segments)

    # Across the reading direction: stack each layer, then pull boxes towards their neighbours.
    def distances(members):
        return [(size[a][1] + size[b][1]) / 2 + (NODE_GAP if a in units and b in units else NODE_GAP / 2)
                for a, b in zip(members, members[1:])]

    cross = {}
    for members in layers:
        stacked = spread([0.0] * len(members), distances(members))
        middle = (stacked[0] + stacked[-1]) / 2
        cross.update({node: value - middle for node, value in zip(members, stacked)})

    def pull(members, neighbours):
        wanted = [sum(cross[item] for item in neighbours(node)) / len(neighbours(node))
                  if neighbours(node) else cross[node] for node in members]
        cross.update(zip(members, spread(wanted, distances(members))))

    for _ in range(4):
        for members in layers[1:]:
            pull(members, lambda node: up[node])
        for members in reversed(layers[:-1]):
            pull(members, lambda node: below[node])
    for members in layers:
        pull(members, lambda node: up[node] + below[node])

    # Along the reading direction: layers as wide as their widest box, with room for labels between.
    depth = [max((size[node][0] for node in members), default=0.0) for members in layers]
    gaps = [LAYER_GAP] * count
    for chain, link in zip(chains, links):
        middle = layer[chain[len(chain) // 2]]
        gaps[middle] = max(gaps[middle], link[3] + LABEL_PAD)
    start = [0.0]
    for index in range(1, count):
        start.append(start[-1] + depth[index - 1] + gaps[index])
    # The boxes start at 0; a lane may run above them. Anchoring on the boxes keeps a second run
    # of the same arrangement where the first one put it.
    shift = -min(cross[node] - size[node][1] / 2 for node in nodes)
    cross = {node: value + shift for node, value in cross.items()}
    extent = (min(cross[node] - size[node][1] / 2 for node in layer),
              max(cross[node] + size[node][1] / 2 for node in layer))
    positions = {node: (start[layer[node]] + (depth[layer[node]] - size[node][0]) / 2,
                        cross[node] - size[node][1] / 2) for node in nodes}

    # Connections leave a box on the side that faces the next layer, spread along it in the order
    # of what they lead to, so they do not share one point. A link may name the cell it attaches
    # to inside a box, such as a node in a group; its connections then spread along that cell.
    ports = {}
    for index, (chain, link) in enumerate(zip(chains, links)):
        source_cell, target_cell = (link[4], link[5]) if len(link) > 5 else (link[1], link[2])
        forward = index not in turned
        ports.setdefault((source_cell if forward else target_cell, "front"), []).append(
            (cross[chain[1]], index, "exit" if forward else "entry"))
        ports.setdefault((target_cell if forward else source_cell, "back"), []).append(
            (cross[chain[-2]], index, "entry" if forward else "exit"))
    routes = {link[0]: {"points": []} for link in links}
    for (_, side), attached in ports.items():
        attached.sort()
        for place, (_, index, end) in enumerate(attached):
            routes[links[index][0]][end] = (1.0 if side == "front" else 0.0, (place + 1) / (len(attached) + 1))
    for index, chain in enumerate(chains):
        points = []
        for lane in chain[1:-1]:
            near, far = start[layer[lane]], start[layer[lane]] + depth[layer[lane]]
            points += [(near, cross[lane])] + ([(far, cross[lane])] if far > near else [])
        if index in turned:
            points.reverse()
        routes[links[index][0]]["points"] = points
    return positions, routes, extent


def arrange(units, links, direction="right"):
    """Positions for linked boxes and a route for each link.

    units: {id: (x, y, width, height)}. links: [(key, source id, target id, label width)], with two
    more items when a link attaches to a cell inside a box: the source cell and the target cell.
    Returns ({id: (x, y)}, {key: {"exit": (fx, fy), "entry": (fx, fy), "points": [(x, y), ...]}}).
    Boxes without links are left out. The result starts at the top-left corner the linked boxes had.
    Parts that no connection joins are stacked across the reading direction, in the order they had.
    """
    down = direction == "down"
    if down:
        units = {key: (y, x, height, width) for key, (x, y, width, height) in units.items()}
    links = [link for link in links if link[1] != link[2] and link[1] in units and link[2] in units]
    linked = {end for link in links for end in link[1:3]}
    nodes = sorted(linked, key=lambda key: (units[key][0], units[key][1], str(key)))
    if not nodes:
        return {}, {}
    left = min(units[node][0] for node in nodes)
    offset = min(units[node][1] for node in nodes)
    found = parts(nodes, links)
    found.sort(key=lambda part: min((units[node][1], units[node][0]) for node in part[0]))
    positions, routes = {}, {}
    for number, (members, joined) in enumerate(found):
        placed, drawn, (top, bottom) = arrange_part(units, members, joined)
        if number:
            offset -= top
        positions.update({node: (x + left, y + offset) for node, (x, y) in placed.items()})
        for key, route in drawn.items():
            route["points"] = [(x + left, y + offset) for x, y in route["points"]]
            routes[key] = route
        offset += bottom + PART_GAP
    if down:
        positions = {node: (y, x) for node, (x, y) in positions.items()}
        for route in routes.values():
            route["points"] = [(y, x) for x, y in route["points"]]
            for end in ("exit", "entry"):
                if end in route:
                    route[end] = route[end][::-1]
    return positions, routes
