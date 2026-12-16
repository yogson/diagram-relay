import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins/diagram-relay/skills/live-diagram/scripts"))
import arrange

BOX = (0, 0, 100, 50)


def link(key, source, target, label=0):
    return (key, source, target, label)


class ArrangeTests(unittest.TestCase):
    def columns(self, positions):
        """Box IDs grouped by their x position, left to right."""
        found = {}
        for key, (x, y) in positions.items():
            found.setdefault(round(x), []).append(key)
        return [sorted(found[x]) for x in sorted(found)]

    def test_chain_reads_left_to_right_from_where_it_was(self):
        units = {"c": (500, 300, 100, 50), "a": (40, 60, 100, 50), "b": (900, 10, 100, 50)}
        positions, routes = arrange.arrange(units, [link("ab", "a", "b"), link("bc", "b", "c")])
        self.assertEqual(self.columns(positions), [["a"], ["b"], ["c"]])
        self.assertEqual(len({y for x, y in positions.values()}), 1)  # One straight row
        self.assertEqual(min(positions.values()), (40, 10))  # Starts at the old top-left corner
        self.assertEqual(routes["ab"], {"points": [], "exit": (1.0, 0.5), "entry": (0.0, 0.5)})

    def test_down_swaps_the_axes(self):
        units = {"a": BOX, "b": BOX}
        positions, routes = arrange.arrange(units, [link("ab", "a", "b")], "down")
        self.assertEqual(positions["a"][0], positions["b"][0])
        self.assertLess(positions["a"][1], positions["b"][1])
        self.assertEqual((routes["ab"]["exit"], routes["ab"]["entry"]), ((0.5, 1.0), (0.5, 0.0)))

    def test_boxes_do_not_overlap_and_branches_spread_along_the_side(self):
        units = {key: BOX for key in "abcd"}
        positions, routes = arrange.arrange(units, [link("ab", "a", "b"), link("ac", "a", "c"), link("ad", "a", "d")])
        self.assertEqual(self.columns(positions), [["a"], ["b", "c", "d"]])
        tops = sorted(positions[key][1] for key in "bcd")
        self.assertTrue(all(lower - upper >= 50 + arrange.NODE_GAP for upper, lower in zip(tops, tops[1:])))
        self.assertEqual(sorted(routes[key]["exit"][1] for key in ("ab", "ac", "ad")), [0.25, 0.5, 0.75])
        # The branch to the upper box leaves above the branch to the lower one.
        order = sorted(("ab", "ac", "ad"), key=lambda key: positions[key[1]][1])
        self.assertEqual([routes[key]["exit"][1] for key in order], [0.25, 0.5, 0.75])

    def test_a_cycle_keeps_the_present_reading_order(self):
        units = {"a": (0, 0, 100, 50), "b": (300, 0, 100, 50), "c": (600, 0, 100, 50)}
        links = [link("ab", "a", "b"), link("bc", "b", "c"), link("ca", "c", "a")]
        positions, routes = arrange.arrange(units, links)
        self.assertEqual(self.columns(positions), [["a"], ["b"], ["c"]])
        # The connection back leaves c on its near side and goes round b in a lane.
        self.assertEqual((routes["ca"]["exit"][0], routes["ca"]["entry"][0]), (0.0, 1.0))
        lane = routes["ca"]["points"]
        self.assertEqual(len(lane), 2)
        top, bottom = positions["b"][1], positions["b"][1] + 50
        self.assertTrue(all(not top < y < bottom for x, y in lane))

    def test_a_connection_that_skips_a_layer_passes_beside_the_boxes(self):
        units = {key: BOX for key in "abc"}
        positions, routes = arrange.arrange(units, [link("ab", "a", "b"), link("bc", "b", "c"), link("ac", "a", "c")])
        (x1, y1), (x2, y2) = routes["ac"]["points"]
        self.assertEqual((x1, x2), (positions["b"][0], positions["b"][0] + 100))
        self.assertEqual(y1, y2)
        self.assertFalse(positions["b"][1] < y1 < positions["b"][1] + 50)

    def test_a_late_source_sits_next_to_what_it_feeds(self):
        # A queue feeds the workers at the end of a chain, and a dead-letter queue of its own.
        units = {key: BOX for key in ("client", "lb", "w1", "w2", "queue", "dlq")}
        links = [link("1", "client", "lb"), link("2", "lb", "w1"), link("3", "lb", "w2"),
                 link("4", "queue", "w1"), link("5", "queue", "w2"), link("6", "queue", "dlq")]
        positions, _ = arrange.arrange(units, links)
        self.assertEqual(self.columns(positions), [["client"], ["lb", "queue"], ["dlq", "w1", "w2"]])

    def test_labels_widen_the_gap_between_layers(self):
        units = {"a": BOX, "b": BOX}
        plain, _ = arrange.arrange(units, [link("ab", "a", "b")])
        labelled, _ = arrange.arrange(units, [link("ab", "a", "b", 300)])
        self.assertEqual(plain["b"][0] - plain["a"][0], 100 + arrange.LAYER_GAP)
        self.assertEqual(labelled["b"][0] - labelled["a"][0], 100 + 300 + arrange.LABEL_PAD)

    def test_separate_parts_are_stacked_not_mixed(self):
        units = {"a": (0, 0, 100, 50), "b": (300, 0, 100, 50), "x": (0, 400, 100, 50), "y": (300, 400, 100, 50),
                 "alone": (900, 900, 100, 50)}
        positions, _ = arrange.arrange(units, [link("ab", "a", "b"), link("xy", "x", "y")])
        self.assertNotIn("alone", positions)
        self.assertEqual(positions["a"][1], positions["b"][1])
        self.assertEqual(positions["x"][1], positions["a"][1] + 50 + arrange.PART_GAP)

    def test_connections_inside_a_box_spread_along_their_own_cell(self):
        units = {"group": (0, 0, 200, 300), "db": (400, 0, 100, 50), "cache": (400, 200, 100, 50)}
        links = [("1", "group", "db", 0, "inner-1", "db"), ("2", "group", "cache", 0, "inner-2", "cache")]
        _, routes = arrange.arrange(units, links)
        self.assertEqual((routes["1"]["exit"], routes["2"]["exit"]), ((1.0, 0.5), (1.0, 0.5)))

    def test_nothing_to_arrange(self):
        self.assertEqual(arrange.arrange({"a": BOX}, []), ({}, {}))
        self.assertEqual(arrange.arrange({"a": BOX}, [link("loop", "a", "a")]), ({}, {}))


NODE = '<mxCell id="{id}" value="{label}" style="rounded=1;html=1;{style}" vertex="1" parent="{parent}">' \
       '<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>'


def node(cell_id, x, y, w=120, h=60, parent="1", style="", label=None):
    return NODE.format(id=cell_id, label=label or cell_id, x=x, y=y, w=w, h=h, parent=parent, style=style)


def edge(cell_id, source, target, style="html=1;", label=""):
    return (f'<mxCell id="{cell_id}" value="{label}" style="{style}" edge="1" parent="1" source="{source}" '
            f'target="{target}"><mxGeometry relative="1" as="geometry"/></mxCell>')


def document(*cells):
    return ('<mxfile><diagram id="p" name="Page"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            + "".join(cells) + "</root></mxGraphModel></diagram></mxfile>")


class EditOperationTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"DIAGRAM_RELAY_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "design.drawio"

    def write(self, *cells):
        self.file.write_text(document(*cells), encoding="utf-8")

    def cli(self, command, *args, data=None, code=0):
        proc = subprocess.run([sys.executable, str(ROOT / "relay.py"), command, str(self.file), *args],
                              input=None if data is None else json.dumps(data), text=True, capture_output=True)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def ops(self, *operations, code=0):
        return self.cli("apply", data={"page": "p", "operations": operations}, code=code)

    def cell(self, cell_id):
        root = ET.parse(self.file).getroot()
        return next(cell for cell in root.iter("mxCell") if cell.get("id") == cell_id)

    def bounds(self):
        return {node["id"]: node["bounds"] for node in self.cli("inspect", "--geometry")["nodes"]}

    def test_layout_untangles_a_page(self):
        self.write(node("c", 0, 0), node("b", 300, 0), node("a", 600, 0), node("legend", 0, 500),
                   edge("ab", "a", "b"), edge("bc", "b", "c"), edge("ac", "a", "c", label="skips b"))
        self.assertFalse(self.cli("check")["clean"])
        result = self.ops({"op": "layout"})
        self.assertEqual(result["changes"], [{"op": "layout", "direction": "right", "nodes": 4, "edges": 3}])
        self.assertNotIn("problems", result)
        self.assertTrue(self.cli("check")["clean"])
        bounds = self.bounds()
        self.assertLess(bounds["a"][0], bounds["b"][0])
        self.assertLess(bounds["b"][0], bounds["c"][0])
        # The note below the diagram stays below it.
        self.assertGreater(bounds["legend"][1], max(bounds[key][1] + 60 for key in "abc"))
        # A second run finds nothing to change.
        self.assertEqual(self.ops({"op": "layout"})["changes"], [])
        down = self.ops({"op": "layout", "direction": "down"})
        self.assertEqual(down["changes"][0]["direction"], "down")
        bounds = self.bounds()
        self.assertLess(bounds["a"][1], bounds["b"][1])

    def test_layout_arranges_groups_inside_out(self):
        self.write(node("lb", 0, 0), node("db", 800, 400))
        self.ops({"op": "add_node", "id": "w1", "label": "W1", "placement": {"x": 300, "y": 0}},
                 {"op": "add_node", "id": "w2", "label": "W2", "placement": {"x": 300, "y": 400}},
                 {"op": "add_group", "id": "pool", "label": "Pool", "children": ["w1", "w2"]},
                 {"op": "connect", "from": "lb", "to": "w1"}, {"op": "connect", "from": "lb", "to": "w2"},
                 {"op": "connect", "from": "w1", "to": "db"}, {"op": "connect", "from": "w2", "to": "db"})
        before = self.bounds()["pool"]
        self.ops({"op": "layout"})
        bounds = self.bounds()
        self.assertLess(bounds["pool"][3], before[3])  # The gap between the workers is closed
        self.assertEqual(bounds["w2"][1] - bounds["w1"][1], bounds["w1"][3] + 40)
        self.assertLess(bounds["lb"][0] + bounds["lb"][2], bounds["pool"][0])
        self.assertLess(bounds["pool"][0] + bounds["pool"][2], bounds["db"][0])
        self.assertTrue(self.cli("check")["clean"])
        # One group alone: the page around it stays.
        self.ops({"op": "move_node", "id": "w2", "placement": {"x": 20, "y": 400}})
        result = self.ops({"op": "layout", "group": "pool"})
        self.assertEqual(result["changes"][0]["id"], "pool")
        self.assertEqual(self.bounds()["lb"], bounds["lb"])
        self.assertEqual(self.bounds()["pool"], bounds["pool"])

    def test_layout_errors(self):
        self.write(node("a", 0, 0), node("b", 300, 0))
        self.assertIn("no connections", self.ops({"op": "layout"}, code=2)["message"])
        self.assertIn("direction", self.ops({"op": "layout", "direction": "up"}, code=2)["message"])
        self.assertIn("not a group", self.ops({"op": "layout", "group": "a"}, code=2)["message"])

    def test_set_edge_changes_a_connection_in_place(self):
        self.write(node("a", 0, 0), node("b", 300, 0), node("c", 300, 300), edge("e", "a", "b", label="old"))
        self.ops({"op": "set_edge", "id": "e", "dashed": True, "from_side": "bottom", "to_side": "left",
                  "to": "c", "label": "new", "points": [{"x": 60, "y": 330}]})
        cell = self.cell("e")
        self.assertEqual((cell.get("source"), cell.get("target"), cell.get("value")), ("a", "c", "new"))
        style = cell.get("style")
        for part in ("dashed=1", "exitX=0.5", "exitY=1", "entryX=0", "entryY=0.5"):
            self.assertIn(part + ";", style)
        self.assertEqual([(point.get("x"), point.get("y")) for point in cell.iter("mxPoint")], [("60", "330")])
        # The same request again changes nothing; auto and an empty list let draw.io route again.
        self.assertEqual(self.ops({"op": "set_edge", "id": "e", "dashed": True})["changes"], [])
        self.ops({"op": "set_edge", "id": "e", "dashed": False, "from_side": "auto", "to_side": "auto", "points": []})
        cell = self.cell("e")
        self.assertEqual(cell.get("style"), "html=1;")
        self.assertEqual(list(cell.iter("mxPoint")), [])
        self.assertIn("not a connection", self.ops({"op": "set_edge", "id": "a", "dashed": True}, code=2)["message"])
        self.assertIn("at least one", self.ops({"op": "set_edge", "id": "e"}, code=2)["message"])
        self.assertIn("auto", self.ops({"op": "set_edge", "id": "e", "from_side": "up"}, code=2)["message"])

    def test_connect_takes_bend_points(self):
        self.write(node("a", 0, 0), node("b", 300, 0), node("c", 600, 0))
        result = self.ops({"op": "connect", "from": "a", "to": "c", "id": "e", "from_side": "bottom",
                           "to_side": "bottom", "points": [{"x": 60, "y": 140}, {"x": 660, "y": 140}]})
        self.assertNotIn("warnings", result)
        self.assertEqual(len(list(self.cell("e").iter("mxPoint"))), 2)

    def test_a_node_like_another_takes_its_look(self):
        self.write(node("a", 0, 0, 200, 80, style="fillColor=#123456;fontStyle=1;"))
        self.ops({"op": "add_node", "id": "b", "label": "B", "like": "a", "placement": {"below": "a"}})
        self.assertEqual(self.cell("b").get("style"), self.cell("a").get("style"))
        self.assertEqual(self.bounds()["b"][2:], [200.0, 80.0])
        error = self.ops({"op": "add_node", "id": "c", "label": "C", "like": "a", "kind": "queue"}, code=2)
        self.assertIn("kind or like", error["message"])

    def test_a_node_between_two_others(self):
        self.write(node("a", 0, 0), node("b", 600, 100))
        result = self.ops({"op": "add_node", "id": "m", "label": "M", "placement": {"between": ["a", "b"]}})
        self.assertNotIn("warnings", result)
        self.assertEqual(self.bounds()["m"][:2], [280.0, 49.0])
        self.assertIn("two different", self.ops({"op": "move_node", "id": "m", "placement": {"between": ["a"]}},
                                                code=2)["message"])

    def test_a_new_label_keeps_the_formatting_of_each_line(self):
        self.write(node("a", 0, 0, label="&lt;b&gt;Title&lt;/b&gt;&lt;br&gt;&lt;font color=&quot;#555555&quot;&gt;"
                                         "&lt;i&gt;note&lt;/i&gt;&lt;/font&gt;&lt;br&gt;one &lt;b&gt;bold&lt;/b&gt; word"))
        self.ops({"op": "set_label", "id": "a", "label": "Заголовок\nзаметка <ok>\nплюс\nещё"})
        self.assertEqual(self.cell("a").get("value"),
                         '<b>Заголовок</b><br><font color="#555555"><i>заметка &lt;ok&gt;</i></font><br>плюс<br>ещё')
        self.assertEqual(self.cli("inspect", "--match", "a")["nodes"][0]["label"],
                         "Заголовок\nзаметка <ok>\nплюс\nещё")

    def test_cells_are_written_in_the_order_the_editor_keeps(self):
        self.write(node("a", 0, 0), node("b", 300, 0), node("c", 600, 0), edge("ab", "a", "b"))
        self.ops({"op": "add_group", "id": "g", "label": "G", "children": ["a", "c"]},
                 {"op": "add_node", "id": "d", "label": "D", "parent": "g"},
                 {"op": "add_node", "id": "e", "label": "E"})
        order = [cell.get("id") for cell in ET.parse(self.file).getroot().iter("mxCell")]
        # A group is followed by its members, old and new; the rest keeps its order.
        self.assertEqual(order, ["0", "1", "g", "a", "c", "d", "b", "ab", "e"])

    def test_nodes_pushed_aside_are_reported(self):
        self.write(node("a", 0, 0), node("below", 0, 150), node("far", 0, 900), node("beside", 600, 0))
        self.ops({"op": "add_group", "id": "g", "label": "G", "children": ["a"]})
        before = self.bounds()
        result = self.ops({"op": "add_node", "id": "b", "label": "B", "parent": "g"})
        self.assertEqual(result["changes"][0]["pushed"], ["below"])
        # Only what the group would crowd makes room; the rest of the page stays.
        after = self.bounds()
        self.assertGreater(after["below"][1], before["below"][1])
        self.assertEqual((after["far"], after["beside"]), (before["far"], before["beside"]))

    def test_a_fix_that_did_not_work_names_what_remains(self):
        self.write(node("a", 0, 0), node("b", 300, 0), node("c", 600, 0), edge("e", "a", "c"))
        result = self.ops({"op": "set_edge", "id": "e", "dashed": True})
        self.assertNotIn("warnings", result)
        self.assertEqual(result["problems"], 1)
        self.assertEqual(result["remaining"], [{"edge": "e", "from": "a", "to": "c", "crosses": ["b"], "page": "p"}])
        fixed = self.ops({"op": "set_edge", "id": "e", "from_side": "bottom", "to_side": "bottom",
                          "points": [{"x": 60, "y": 140}, {"x": 660, "y": 140}]})
        self.assertFalse({"warnings", "problems", "remaining"} & set(fixed))

    def test_summary_lists_what_connects_to_what(self):
        self.write(node("a", 0, 0), node("b", 300, 0), edge("e", "a", "b", label="calls"), edge("f", "b", "a"))
        page = self.cli("inspect", "--summary")["pages"][0]
        self.assertEqual(page["links"], ["a -> b: calls", "b -> a"])


if __name__ == "__main__":
    unittest.main()
