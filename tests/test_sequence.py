import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins/diagram-relay/skills/live-diagram/scripts"))
import edits

EMPTY = ('<mxfile><diagram id="p" name="Page"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
         "</root></mxGraphModel></diagram></mxfile>")
PEOPLE = [{"id": "client", "label": "Client", "kind": "client"}, {"id": "api", "label": "API"},
          {"id": "db", "label": "Orders DB", "kind": "database"}]
LOGIN = {"op": "add_sequence", "id": "s", "title": "Login", "participants": PEOPLE, "messages": [
    {"from": "client", "to": "api", "label": "POST /login"},
    {"from": "api", "to": "db", "label": "find user"},
    {"fragment": "alt", "label": "found", "messages": [
        {"from": "api", "to": "client", "label": "tokens", "reply": True}],
     "else": [{"messages": [{"from": "api", "to": "client", "label": "401", "reply": True}]}]},
    {"divider": "Later"},
    {"note": "Tokens last 5 minutes"}]}


class SequenceTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"DIAGRAM_RELAY_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "design.drawio"
        self.file.write_text(EMPTY, encoding="utf-8")

    def cli(self, command, *args, data=None, code=0):
        proc = subprocess.run([sys.executable, str(ROOT / "relay.py"), command, str(self.file), *args],
                              input=None if data is None else json.dumps(data), text=True, capture_output=True)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def ops(self, *operations, code=0, revision=False):
        request = {"page": "p", "operations": operations}
        if revision:
            request["revision"] = self.cli("inspect")["revision"]
        return self.cli("apply", data=request, code=code)

    def cells(self):
        return {cell.get("id"): cell for cell in ET.parse(self.file).getroot().iter("mxCell")}

    def bounds(self, cell_id):
        geometry = self.cells()[cell_id].find("mxGeometry")
        return tuple(float(geometry.get(key)) for key in ("x", "y", "width", "height"))

    def steps(self):
        return self.cli("inspect", "--summary")["pages"][0]["sequences"][0]["steps"]

    def test_lifelines_move_apart_only_where_a_label_needs_room(self):
        people = PEOPLE + [{"id": "bus", "label": "Bus", "kind": "queue"}]
        long = "createOrder(cart, paymentMethod, shippingAddress, coupon)"
        frame = self.ops({"op": "add_sequence", "id": "s", "participants": people, "messages": [
            {"from": "client", "to": "api", "label": long},
            {"from": "api", "to": "db", "label": "save"},
            {"from": "db", "to": "bus", "label": "changed"},
            {"from": "bus", "to": "bus", "label": "fan out to every subscriber"}]})["changes"][0]
        lefts = [self.bounds(f"s.{key}")[0] for key in ("client", "api", "db", "bus")]
        gaps = [after - before for before, after in zip(lefts, lefts[1:])]
        self.assertEqual(gaps[1:], [edits.SEQ_GAP, edits.SEQ_GAP])
        self.assertGreaterEqual(gaps[0], len(long) * 6.5)
        # The label of a loop on the last lifeline fits into the frame.
        self.assertGreaterEqual(frame["width"], lefts[3] + 70 + 48 + len("fan out to every subscriber") * 6.5)
        self.assertLess(frame["width"], 3 * gaps[0])

    def test_summary_lists_the_steps_of_a_sequence(self):
        self.ops(LOGIN, {"op": "add_node", "id": "n", "label": "Next to it", "placement": {"right": "s"}})
        page = self.cli("inspect", "--summary")["pages"][0]
        self.assertEqual(page["nodes"], ["Login [s]", "Next to it [n]"])
        self.assertEqual(page["sequences"], [{
            "id": "s", "participants": ["Client [s.client]", "API [s.api]", "Orders DB [s.db]"],
            "steps": ["client -> api: POST /login [s.msg-1]",
                      "api -> db: find user [s.msg-2]",
                      "alt [found] [s.frag-1]",
                      "  api --> client: tokens [s.msg-3]",
                      "else [s.frag-1-else-1]",
                      "  api --> client: 401 [s.msg-4]",
                      "end",
                      "== Later == [s.divider-5]",
                      "note: Tokens last 5 minutes [s.note-6]"]}])
        self.assertNotIn("links", page)

    def test_edit_sequence_adds_rows_and_participants_in_place(self):
        self.ops(LOGIN, {"op": "set_color", "id": "s.msg-2", "color": "red"})
        before = self.cells()
        result = self.ops({"op": "edit_sequence", "id": "s",
                           "participants": [{"id": "cache", "label": "Cache", "kind": "cache", "after": "api"}],
                           "messages": [{"from": "api", "to": "cache", "label": "get session"},
                                        {"from": "cache", "to": "api", "label": "miss", "reply": True}],
                           "after": "s.msg-1"})["changes"][0]
        self.assertEqual(result["added"], ["s.cache", "s.msg-7", "s.msg-8"])
        self.assertEqual(self.steps()[:4], ["client -> api: POST /login [s.msg-1]",
                                            "api -> cache: get session [s.msg-7]",
                                            "cache --> api: miss [s.msg-8]",
                                            "api -> db: find user [s.msg-2]"])
        lefts = [self.bounds(f"s.{key}")[0] for key in ("client", "api", "cache", "db")]
        self.assertEqual(lefts, sorted(lefts))
        after = self.cells()
        self.assertEqual(self.bounds("s")[2:], (result["width"], result["height"]))
        self.assertGreater(result["height"], float(before["s"].find("mxGeometry").get("height")))
        # The rows that were there are the same cells, with what was done to them.
        self.assertIn("strokeColor=", after["s.msg-2"].get("style"))
        self.assertEqual(after["s.msg-2"].get("value"), before["s.msg-2"].get("value"))
        self.assertTrue(set(before) <= set(after))

        self.ops({"op": "edit_sequence", "id": "s", "messages": [{"from": "client", "to": "s.db", "label": "end"}]})
        self.assertEqual(self.steps()[-1], "client -> db: end [s.msg-9]")
        self.ops({"op": "edit_sequence", "id": "s", "participants": [{"id": "user", "label": "User", "before": "client"}]})
        self.assertLess(self.bounds("s.user")[0], self.bounds("s.client")[0])

    def test_edit_sequence_places_rows_inside_fragments(self):
        self.ops(LOGIN)
        self.ops({"op": "edit_sequence", "id": "s", "after": "frag-1-else-1",
                  "messages": [{"from": "api", "to": "db", "label": "count failure"}]},
                 {"op": "edit_sequence", "id": "s", "before": "s.frag-1-else-1",
                  "messages": [{"note": "Signed with the key of the day", "over": "api"}]},
                 {"op": "edit_sequence", "id": "s", "before": "s.frag-1",
                  "messages": [{"fragment": "opt", "label": "locked", "messages": [
                      {"from": "api", "to": "client", "label": "423", "reply": True}]}]})
        self.assertEqual(self.steps()[2:12], ["opt [locked] [s.frag-2]",
                                              "  api --> client: 423 [s.msg-9]",
                                              "end",
                                              "alt [found] [s.frag-1]",
                                              "  api --> client: tokens [s.msg-3]",
                                              "  note over api: Signed with the key of the day [s.note-8]",
                                              "else [s.frag-1-else-1]",
                                              "  api -> db: count failure [s.msg-7]",
                                              "  api --> client: 401 [s.msg-4]",
                                              "end"])
        _, top, _, height = self.bounds("s.frag-1")
        lane = self.bounds("s.api")
        row = lane[1] + float(re.search(r"exitY=([0-9.]+)", self.cells()["s.msg-7"].get("style")).group(1)) * lane[3]
        self.assertTrue(self.bounds("s.frag-1-else-1")[1] < row < top + height)

        def nest(depth):
            inner = [{"from": "api", "to": "db", "label": "x"}] if depth == 1 else [nest(depth - 1)]
            return {"fragment": "loop", "messages": inner}

        before = self.file.read_bytes()
        for request, code in (({"id": "s", "after": "s.msg-3", "messages": [nest(3)]}, "invalid_edit"),
                              ({"id": "s", "after": "s.nope", "messages": [nest(1)]}, "unknown_cell"),
                              ({"id": "s", "messages": [{"from": "api", "to": "nobody"}]}, "unknown_cell"),
                              ({"id": "s"}, "invalid_edit"),
                              ({"id": "s.api", "messages": [nest(1)]}, "invalid_edit"),
                              ({"id": "s", "participants": [{"id": "api", "label": "Again"}]}, "invalid_edit")):
            error = self.ops({"op": "edit_sequence", **request}, code=2)
            self.assertEqual(error["error"], code, request)
        self.assertEqual(self.file.read_bytes(), before)
        self.ops({"op": "edit_sequence", "id": "s", "after": "s.msg-3", "messages": [nest(2)]})

    def test_edit_sequence_moves_steps_into_a_new_fragment(self):
        self.ops(LOGIN)
        before = self.cells()
        result = self.ops({"op": "edit_sequence", "id": "s", "messages": [
            {"fragment": "loop", "label": "retry twice", "messages": [
                {"note": "On a timeout"}, {"move": ["s.msg-2", "s.frag-1"]}]}]})["changes"][0]
        self.assertEqual(result["added"], ["s.frag-2"])  # The note is in it; the steps that moved are not new
        self.assertEqual(self.steps(), ["client -> api: POST /login [s.msg-1]",
                                        "loop [retry twice] [s.frag-2]",
                                        "  note: On a timeout [s.note-7]",
                                        "  api -> db: find user [s.msg-2]",
                                        "  alt [found] [s.frag-1]",
                                        "    api --> client: tokens [s.msg-3]",
                                        "  else [s.frag-1-else-1]",
                                        "    api --> client: 401 [s.msg-4]",
                                        "  end",
                                        "end",
                                        "== Later == [s.divider-5]",
                                        "note: Tokens last 5 minutes [s.note-6]"])
        after = self.cells()
        self.assertEqual(after["s.msg-3"].get("value"), before["s.msg-3"].get("value"))
        outer, inner = self.bounds("s.frag-2"), self.bounds("s.frag-1")
        self.assertTrue(outer[0] < inner[0] and outer[1] < inner[1] and inner[1] + inner[3] < outer[1] + outer[3])
        # One step moves up; a step moves out of a fragment, which goes when it is left empty.
        self.ops({"op": "edit_sequence", "id": "s", "before": "s.msg-1", "messages": [{"move": "s.divider-5"}]},
                 {"op": "edit_sequence", "id": "s", "after": "s.note-6", "messages": [{"move": "msg-4"}]})
        steps = self.steps()
        self.assertEqual((steps[0], steps[-1]), ("== Later == [s.divider-5]", "api --> client: 401 [s.msg-4]"))
        self.assertNotIn("s.frag-1-else-1", self.cells())
        unchanged = self.file.read_bytes()
        for request in ({"after": "s.msg-3", "messages": [{"move": "s.frag-1"}]},  # Into itself
                        {"messages": [{"move": ["s.msg-3", "s.msg-2"]}]},  # Not one section
                        {"after": "s.msg-1", "messages": [{"move": "s.api"}]},
                        {"messages": [{"move": "s.msg-1"}]},  # No place to go
                        {"messages": [{"fragment": "opt", "messages": [{"fragment": "opt", "messages": [
                            {"move": "s.frag-2"}]}]}]}):  # Too deep
            self.ops({"op": "edit_sequence", "id": "s", **request}, code=2)
        self.assertEqual(self.file.read_bytes(), unchanged)

    def test_else_rows_add_sections_to_a_fragment(self):
        self.ops(LOGIN)
        gone = {"from": "api", "to": "client", "label": "410", "reply": True}
        result = self.ops({"op": "edit_sequence", "id": "s", "after": "s.frag-1", "messages": [
            {"else": "locked", "messages": [{"from": "api", "to": "client", "label": "423", "reply": True}]},
            {"note": "After five failures"}]})["changes"][0]
        self.assertEqual(result["added"], ["s.frag-1-else-2", "s.note-8"])
        # Inside a section, the section ends there and what follows goes into the new one.
        self.ops({"op": "edit_sequence", "id": "s", "before": "s.msg-4", "messages": [
            {"else": "[expired]", "messages": [gone]}]})
        self.assertEqual(self.steps()[2:13], ["alt [found] [s.frag-1]",
                                              "  api --> client: tokens [s.msg-3]",
                                              "else [expired] [s.frag-1-else-3]",
                                              "  api --> client: 410 [s.msg-9]",
                                              "  api --> client: 401 [s.msg-4]",
                                              "else [locked] [s.frag-1-else-2]",
                                              "  api --> client: 423 [s.msg-7]",
                                              "  note: After five failures [s.note-8]",
                                              "end",
                                              "== Later == [s.divider-5]",
                                              "note: Tokens last 5 minutes [s.note-6]"])
        lines = [self.bounds(f"s.frag-1-else-{number}")[1] for number in (3, 2)]
        self.assertEqual(lines, sorted(lines))
        error = self.ops({"op": "edit_sequence", "id": "s", "after": "s.msg-1",
                          "messages": [{"note": "fine"}, {"else": "nowhere", "messages": [gone]}]}, code=2)
        self.assertEqual((error["error"], error["item"]), ("invalid_edit", 1))

    def test_remove_closes_the_gap(self):
        self.ops(LOGIN)
        height = self.bounds("s")[3]
        removed = self.ops({"op": "remove", "id": "s.msg-2"})["changes"][0]["removed"]
        self.assertEqual(removed, ["s.msg-2"])
        self.assertEqual(self.bounds("s")[3], height - edits.SEQ_ROW)
        # The last row of a section takes the section with it, the last section the fragment.
        self.assertEqual(self.ops({"op": "remove", "id": "s.msg-4"})["changes"][0]["removed"],
                         ["s.frag-1-else-1", "s.frag-1-else-1-label", "s.msg-4"])
        self.assertEqual(self.ops({"op": "remove", "id": "s.msg-3"})["changes"][0]["removed"],
                         ["s.frag-1", "s.frag-1-label", "s.msg-3"])
        self.assertEqual(self.steps(), ["client -> api: POST /login [s.msg-1]", "== Later == [s.divider-5]",
                                        "note: Tokens last 5 minutes [s.note-6]"])

    def test_removing_a_fragment_keeps_its_rows_unless_cascade(self):
        self.ops(LOGIN)
        removed = self.ops({"op": "remove", "id": "s.frag-1"})["changes"][0]["removed"]
        self.assertEqual(removed, ["s.frag-1", "s.frag-1-else-1", "s.frag-1-else-1-label", "s.frag-1-label"])
        self.assertEqual(self.steps()[2:4], ["api --> client: tokens [s.msg-3]", "api --> client: 401 [s.msg-4]"])
        self.ops({"op": "edit_sequence", "id": "s", "before": "s.divider-5", "messages": [
            {"fragment": "loop", "label": "3 times", "messages": [
                {"from": "api", "to": "db", "label": "retry"}, {"note": "With backoff"}]}]})
        removed = self.ops({"op": "remove", "id": "s.frag-1", "cascade": True}, revision=True)["changes"][0]["removed"]
        self.assertEqual(removed, ["s.frag-1", "s.frag-1-label", "s.msg-7", "s.note-8"])
        self.assertEqual(len(self.steps()), 6)

    def test_removing_a_participant_takes_its_messages(self):
        self.ops(LOGIN, {"op": "edit_sequence", "id": "s", "after": "s.msg-2",
                         "messages": [{"note": "Read replica", "over": "db"}]})
        error = self.ops({"op": "remove", "id": "s.db"}, code=2)
        self.assertEqual((error["error"], error["ids"]), ("has_dependents", ["s.msg-2"]))
        width = self.bounds("s")[2]
        removed = self.ops({"op": "remove", "id": "s.db", "cascade": True}, revision=True)["changes"][0]["removed"]
        self.assertEqual(removed, ["s.db", "s.msg-2", "s.note-7"])
        self.assertEqual(self.bounds("s")[2], width - edits.SEQ_GAP)
        self.ops({"op": "remove", "id": "s.client", "cascade": True}, revision=True)
        error = self.ops({"op": "remove", "id": "s.api", "cascade": True}, revision=True, code=2)
        self.assertIn("remove its frame", error["message"])

    def test_notes_stand_over_their_participants(self):
        self.ops({"op": "add_sequence", "id": "s", "participants": PEOPLE, "messages": [
            {"from": "client", "to": "api", "label": "call"},
            {"note": "Checks the signature and the expiry of the token", "over": "api"},
            {"note": "One transaction", "over": ["db", "api"]},
            {"from": "api", "to": "db", "label": "write"}]})
        cells = self.cells()

        def centre(key):
            x, _, width, _ = self.bounds(key)
            return x + width / 2

        one, two = self.bounds("s.note-2"), self.bounds("s.note-3")
        self.assertIn("shape=note", cells["s.note-2"].get("style"))
        self.assertEqual(one[0] + one[2] / 2, centre("s.api"))
        self.assertLessEqual(one[2], edits.SEQ_NOTE_WIDTH)
        self.assertGreater(one[3], 28)  # Wrapped onto more lines
        self.assertGreaterEqual(two[1], one[1] + one[3])
        self.assertTrue(two[0] < centre("s.api") and centre("s.db") < two[0] + two[2])
        self.assertEqual(self.steps()[1:3], [
            "note over api: Checks the signature and the expiry of the token [s.note-2]",
            "note over api, db: One transaction [s.note-3]"])
        error = self.ops({"op": "edit_sequence", "id": "s", "messages": [{"note": "?", "over": "nobody"}]}, code=2)
        self.assertEqual((error["error"], error["item"]), ("unknown_cell", 0))

    def test_only_alt_names_its_other_sections_else(self):
        branches = {"messages": [{"from": "api", "to": "db", "label": "a"}],
                    "else": [{"messages": [{"from": "api", "to": "client", "label": "b"}]}]}
        self.ops({"op": "add_sequence", "id": "s", "participants": PEOPLE, "messages": [
            {"fragment": "par", **branches}, {"fragment": "alt", **branches}]})
        cells = self.cells()
        self.assertIn("s.frag-1-else-1", cells)
        self.assertNotIn("s.frag-1-else-1-label", cells)
        self.assertEqual(cells["s.frag-2-else-1-label"].get("value"), "[else]")

    def test_labels_and_ends_of_messages_change_in_place(self):
        self.ops(LOGIN)
        width = self.bounds("s")[2]
        self.ops({"op": "set_label", "id": "s.msg-1", "label": "POST /login with the name and the password of the user"},
                 {"op": "set_label", "id": "s.frag-1-label", "label": "user exists"},
                 {"op": "set_edge", "id": "s.msg-2", "to": "api", "label": "check"},
                 {"op": "set_edge", "id": "s.msg-3", "dashed": False},
                 {"op": "set_label", "id": "s", "label": "Login with a password"})
        cells = self.cells()
        self.assertGreater(self.bounds("s")[2], width)
        self.assertEqual(cells["s.frag-1-label"].get("value"), "[user exists]")
        loop = cells["s.msg-2"]
        self.assertEqual((loop.get("source"), loop.get("target")), ("s.api", "s.api"))
        self.assertEqual(len(loop.findall("mxGeometry/Array/mxPoint")), 2)
        self.assertIn("endArrow=block", cells["s.msg-3"].get("style"))
        self.assertIn(f"width={len('Login with a password') * 8 + 40};", cells["s"].get("style"))
        self.assertEqual(self.steps()[1:4], ["api -> api: check [s.msg-2]", "alt [user exists] [s.frag-1]",
                                             "  api -> client: tokens [s.msg-3]"])
        self.ops({"op": "set_edge", "id": "s.msg-2", "to": "s.db", "dashed": True})
        loop = self.cells()["s.msg-2"]
        self.assertIsNone(loop.find("mxGeometry/Array"))
        self.assertIn("endArrow=open", loop.get("style"))
        self.assertNotIn("spacingLeft", loop.get("style"))
        error = self.ops({"op": "set_edge", "id": "s.msg-2", "to": "s"}, code=2)
        self.assertEqual(error["error"], "unknown_cell")

    def test_the_order_in_the_editor_counts_and_drawing_again_changes_nothing(self):
        self.ops(LOGIN)
        document = edits.Document(self.file.read_text(encoding="utf-8"))
        page = document.model("p")

        def state():
            return {cell.id: (dict(cell.cell.attrib), ET.tostring(cell.cell.find("mxGeometry")))
                    for cell in page.cells.values() if cell.cell.find("mxGeometry") is not None}

        before = state()
        edits.Sequence(page, page.cells["s"]).draw()
        self.assertEqual(state(), before)
        # The user drags the second message above the first one.
        first, second = page.cells["s.msg-1"], page.cells["s.msg-2"]
        early, late = first.style_value("exitY"), second.style_value("exitY")
        first.update_style({"exitY": late, "entryY": late})
        second.update_style({"exitY": early, "entryY": early})
        sequence = edits.Sequence(page, page.cells["s"])
        self.assertEqual(sequence.steps()[:2], ["api -> db: find user [s.msg-2]",
                                                "client -> api: POST /login [s.msg-1]"])
        sequence.draw()
        self.assertEqual(state(), before | {key: state()[key] for key in ("s.msg-1", "s.msg-2")})


if __name__ == "__main__":
    unittest.main()
