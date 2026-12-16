import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

NODE = '<mxCell id="{id}" value="{label}" style="rounded=1;html=1;{style}" vertex="1" parent="{parent}">' \
       '<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>'
ORTHOGONAL = "edgeStyle=orthogonalEdgeStyle;html=1;"


def node(cell_id, x, y, w=120, h=60, parent="1", style="", label=None):
    return NODE.format(id=cell_id, label=label or cell_id, x=x, y=y, w=w, h=h, parent=parent, style=style)


def edge(cell_id, source, target, style="html=1;", label="", points=()):
    bends = "".join(f'<mxPoint x="{x}" y="{y}"/>' for x, y in points)
    array = f'<Array as="points">{bends}</Array>' if bends else ""
    return (f'<mxCell id="{cell_id}" value="{label}" style="{style}" edge="1" parent="1" source="{source}" '
            f'target="{target}"><mxGeometry relative="1" as="geometry">{array}</mxGeometry></mxCell>')


def model(*cells):
    return ('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(cells)
            + "</root></mxGraphModel>")


def document(*cells):
    return f'<mxfile><diagram id="p" name="Page">{model(*cells)}</diagram></mxfile>'


class LayoutCheckTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"DIAGRAM_RELAY_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "design.drawio"

    def cli(self, command, *args, data=None, code=0):
        proc = subprocess.run([sys.executable, str(ROOT / "relay.py"), command, str(self.file), *args],
                              input=data, text=True, capture_output=True)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def problems(self, *cells):
        self.file.write_text(document(*cells), encoding="utf-8")
        result = self.cli("check")
        found = result["pages"][0]["problems"]
        self.assertEqual(result["clean"], not found)
        return found

    def test_straight_arrow_through_a_node(self):
        ends = [node("a", 0, 0), node("c", 600, 0)]
        self.assertEqual(self.problems(*ends, node("b", 300, 0), edge("e", "a", "c")),
                         [{"edge": "e", "from": "a", "to": "c", "crosses": ["b"]}])
        self.assertEqual(self.problems(*ends, node("b", 300, 200), edge("e", "a", "c")), [])

    def test_orthogonal_arrow_between_diagonal_nodes_turns_once(self):
        # draw.io leaves the source sideways and enters the target from above.
        ends = [node("a", 0, 0), node("c", 500, 400)]
        link = edge("e", "a", "c", ORTHOGONAL)
        self.assertEqual(self.problems(*ends, node("above", 500, 150), link)[0]["crosses"], ["above"])
        self.assertEqual(self.problems(*ends, node("beside", 200, 400), link), [])

    def test_orthogonal_arrow_between_nodes_in_a_row_bends_in_the_gap(self):
        ends = [node("a", 0, 0), node("c", 500, 100)]
        link = edge("e", "a", "c", ORTHOGONAL)
        self.assertEqual(self.problems(*ends, node("gap", 250, 20, 120, 100), link)[0]["crosses"], ["gap"])
        self.assertEqual(self.problems(*ends, node("far", 250, 300), link), [])

    def test_connection_sides_and_bend_points_route_around(self):
        cells = [node("a", 0, 0), node("b", 300, 0), node("c", 600, 0)]
        self.assertEqual(self.problems(*cells, edge("e", "a", "c", ORTHOGONAL))[0]["crosses"], ["b"])
        around = edge("e", "a", "c", ORTHOGONAL + "exitX=0.5;exitY=1;entryX=0.5;entryY=1;",
                      points=[(60, 140), (660, 140)])
        self.assertEqual(self.problems(*cells, around), [])
        through = edge("e", "a", "c", ORTHOGONAL + "exitX=0.5;exitY=1;entryX=0;entryY=0.5;")
        self.assertEqual(self.problems(*cells, node("low", 300, 200), through), [])

    def test_label_on_top_of_a_node(self):
        cells = [node("a", 0, 0), node("b", 160, 0)]
        found = self.problems(*cells, edge("e", "a", "b", label="a long label that cannot fit in the gap"))
        self.assertEqual(found, [{"edge": "e", "from": "a", "to": "b", "label_covers": ["a", "b"]}])
        self.assertEqual(self.problems(*cells, edge("e", "a", "b", label="ok")), [])

    def test_containers_and_backdrops_are_not_crossed(self):
        group = node("g", 300, 0, 300, 200, style="container=1;")
        inside = node("in", 40, 60, parent="g")
        self.assertEqual(self.problems(node("a", 0, 60), group, inside, edge("e", "a", "in")), [])
        # A plain rectangle behind nodes, as hand-written C4 boundaries are.
        backdrop = node("box", 280, -40, 400, 300)
        placed = node("in", 340, 60)
        self.assertEqual(self.problems(node("a", 0, 60), backdrop, placed, edge("e", "a", "in")), [])

    def test_sequence_diagrams_are_left_alone(self):
        self.file.write_text(document(), encoding="utf-8")
        self.cli("apply", data=json.dumps({"page": "p", "operations": [{
            "op": "add_sequence", "id": "s", "participants": [
                {"id": "a", "label": "A"}, {"id": "b", "label": "B"}, {"id": "c", "label": "C"}],
            "messages": [{"from": "a", "to": "c", "label": "a message that passes the middle lifeline"},
                         {"fragment": "opt", "label": "x", "messages": [{"from": "c", "to": "a"}]}]}]}))
        self.assertTrue(self.cli("check")["clean"])

    def test_apply_warns_about_what_the_batch_broke(self):
        self.file.write_text(document(node("a", 0, 0), node("b", 300, 0), node("c", 600, 0),
                                      edge("old", "a", "c")), encoding="utf-8")
        result = self.cli("apply", data=json.dumps({"page": "p", "operations": [
            {"op": "add_node", "id": "d", "label": "D", "placement": {"x": 0, "y": 300}},
            {"op": "add_node", "id": "mid", "label": "Mid", "placement": {"x": 0, "y": 150}},
            {"op": "connect", "from": "a", "to": "d", "id": "new"}]}))
        # The crossing that was there before is not repeated.
        self.assertEqual(result["warnings"], [{"edge": "new", "from": "a", "to": "d", "crosses": ["mid"],
                                               "page": "p"}])
        self.assertEqual(result["problems"], 2)  # With the old crossing
        moved = self.cli("apply", data=json.dumps({"page": "p", "operations": [
            {"op": "move_node", "id": "mid", "placement": {"x": 300, "y": 300}}]}))
        self.assertNotIn("warnings", moved)
        self.assertEqual(moved["problems"], 1)
        self.cli("apply", data=json.dumps({"page": "p", "operations": [
            {"op": "move_node", "id": "b", "placement": {"x": 300, "y": 600}}]}))
        self.assertTrue(self.cli("check")["clean"])

    def test_replace_and_summary_report_problems(self):
        self.file.write_text(document(node("a", 0, 0)), encoding="utf-8")
        summary = self.cli("inspect", "--summary")
        self.assertNotIn("problems", summary["pages"][0])
        page = model(node("a", 0, 0), node("b", 300, 0), node("c", 600, 0), edge("e", "a", "c"))
        result = self.cli("replace", "--revision", summary["revision"], "--page", "q", data=page)
        self.assertEqual(result["warnings"], [{"edge": "e", "from": "a", "to": "c", "crosses": ["b"],
                                               "page": "q"}])
        pages = self.cli("inspect", "--summary")["pages"]
        self.assertEqual([page.get("problems") for page in pages], [None, 1])
        self.assertEqual([page["id"] for page in self.cli("check", "--page", "q")["pages"]], ["q"])
        self.assertEqual(self.cli("check", "--page", "nope", code=2)["error"], "unknown_page")

    def test_check_lists_overlaps_but_not_backdrops(self):
        found = self.problems(node("panel", 0, 0, 500, 300), node("a", 40, 40), node("b", 100, 60))
        self.assertEqual(found, [{"overlap": ["a", "b"]}])


if __name__ == "__main__":
    unittest.main()
