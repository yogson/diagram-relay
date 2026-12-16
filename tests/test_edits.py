import base64
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import quote
from xml.etree import ElementTree as ET
import zlib

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "plugins/diagram-relay/skills/live-diagram/scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import edits


def before_edges(snapshot):
    return [{key: edge[key] for key in edge if key != "style"} for edge in snapshot["edges"]]


class EditTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"DIAGRAM_RELAY_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "design.drawio"
        self.original = (ROOT / "examples/service.drawio").read_bytes()
        self.file.write_bytes(self.original)

    def cli(self, command, *args, data=None, code=0):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "relay.py"), command, str(self.file), *args],
            input=None if data is None else json.dumps(data), text=True, capture_output=True,
        )
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def batch(self, snapshot, *operations, code=0):
        return self.cli("apply", data={
            "page": snapshot["page"], "revision": snapshot["revision"], "operations": operations,
        }, code=code)

    def test_batch_and_relative_placement_preserve_existing_geometry(self):
        before = self.cli("inspect", "--geometry")
        self.batch(before,
                   {"op": "add_node", "id": "jobs", "label": "Очередь <API>", "kind": "queue",
                    "placement": {"below": "w2"}},
                   {"op": "connect", "from": "w2", "to": "jobs", "label": "Задания", "dashed": True})
        after = self.cli("inspect", "--geometry", "--style")
        old_nodes = {item["id"]: item for item in before["nodes"]}
        new_nodes = {item["id"]: item for item in after["nodes"]}
        self.assertEqual(new_nodes["jobs"]["label"], "Очередь <API>")
        qx, qy, qw, qh = new_nodes["jobs"]["bounds"]
        _, y, _, h = old_nodes["w2"]["bounds"]
        self.assertGreaterEqual(qy, y + h + edits.GAP)
        self.assertLess(qy, 482, "Find a nearby free slot instead of jumping below the detail panel")
        for node in old_nodes.values():
            x, y, w, h = node["bounds"]
            self.assertTrue(qx + qw <= x or x + w <= qx or qy + qh <= y or y + h <= qy)
        for key, node in old_nodes.items():
            self.assertEqual(new_nodes[key]["bounds"], node["bounds"])
        self.assertTrue(any(edge["from"] == "w2" and edge["to"] == "jobs"
                            and "dashed=1" in edge["style"] for edge in after["edges"]))

    def test_unknown_reference_rolls_back_whole_batch(self):
        before = self.cli("inspect")
        result = self.batch(before, {"op": "set_label", "id": "w2", "label": "Valid"},
                            {"op": "connect", "from": "w2", "to": "missing"}, code=2)
        self.assertEqual(result["operation"], 1)
        self.assertEqual(result["error"], "unknown_cell")
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_stale_revision_and_noop(self):
        before = self.cli("inspect")
        noop = self.batch(before, {"op": "set_label", "id": "w2", "label": "Воркер 2"})
        self.assertEqual(noop["changes"], [])
        self.assertEqual(self.file.read_bytes(), self.original)
        snapshot = self.batch(before, {"op": "set_label", "id": "w2", "label": "Orders"})
        result = self.batch(before, {"op": "set_label", "id": "w2", "label": "Other"}, code=2)
        self.assertEqual(result["error"], "conflict")
        self.assertEqual(result["revision"], snapshot["revision"])
        self.assertEqual(self.cli("inspect", "--match", "w2")["nodes"][0]["label"], "Orders")

    def test_remove_nic_and_reconnect_in_one_batch(self):
        before = self.cli("inspect")
        nic = self.batch(before, {"op": "remove", "id": "dispatch2"},
                         {"op": "add_node", "id": "nic", "label": "NIC", "placement": {"x": 510, "y": 260}},
                         {"op": "connect", "from": "lb", "to": "nic"},
                         {"op": "connect", "from": "nic", "to": "w2"})
        error = self.batch(nic, {"op": "remove", "id": "nic"}, code=2)
        self.assertEqual(error["error"], "has_dependents")
        self.batch(nic, {"op": "remove", "id": "nic", "cascade": True},
                   {"op": "connect", "id": "dispatch2", "from": "lb", "to": "w2"})
        result = self.cli("inspect")
        self.assertFalse(any("nic" in (edge["from"], edge["to"]) for edge in result["edges"]))
        self.assertTrue(any(edge["id"] == "dispatch2" and edge["to"] == "w2" for edge in result["edges"]))

    def test_compressed_page_wrapped_cells_and_untouched_page(self):
        model = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>' \
            '<object id="item" label="Wrapped"><mxCell vertex="1" parent="1" style="html=1">' \
            '<mxGeometry width="30" height="20" as="geometry"/></mxCell></object></root></mxGraphModel>'
        compressor = zlib.compressobj(wbits=-15)
        payload = base64.b64encode(compressor.compress(quote(model).encode()) + compressor.flush()).decode()
        self.file.write_text(
            f'<mxfile><diagram id="one" name="One">{payload}</diagram>'
            f'<diagram id="two" name="Two">{payload}</diagram></mxfile>', encoding="utf-8"
        )
        before = self.cli("inspect", "--page", "two")
        self.assertEqual(before["nodes"], [{"id": "item", "label": "Wrapped"}])
        self.batch(before, {"op": "set_label", "id": "item", "label": "Changed\n& ready"},
                   {"op": "move_node", "id": "item", "placement": {"x": 95.125, "y": 120}})
        root = ET.parse(self.file).getroot()
        self.assertEqual(root.find("./diagram[@id='one']").text, payload)
        self.assertIsNotNone(root.find("./diagram[@id='two']/mxGraphModel"))
        result = self.cli("inspect", "--page", "two", "--geometry")
        self.assertEqual(result["nodes"][0]["label"], "Changed\n& ready")
        self.assertEqual(result["nodes"][0]["bounds"], [95.125, 120, 30, 20])

    def test_busy_writes_leave_the_file_untouched(self):
        before = self.cli("inspect")
        with edits.file_lock(self.file.resolve()):
            result = self.batch(before, {"op": "set_label", "id": "w2", "label": "Orders"}, code=2)
        self.assertEqual(result["error"], "busy")
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_invalid_unicode_does_not_replace_file(self):
        before = self.cli("inspect")
        self.batch(before, {"op": "set_label", "id": "w2", "label": "\ud800"}, code=2)
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_xml_replace_uses_same_revision_as_json_edits(self):
        before = self.cli("inspect")
        draft = self.original.replace("Воркер 2".encode(), b"Draft")
        applied = self.batch(before, {"op": "set_label", "id": "w2", "label": "Orders"})
        with self.assertRaises(edits.EditError) as error:
            edits.replace_diagram(self.file, draft, before["revision"])
        self.assertEqual(error.exception.code, "conflict")
        self.assertEqual(self.cli("inspect", "--match", "w2")["nodes"][0]["label"], "Orders")

        saved = edits.replace_diagram(self.file, draft, applied["revision"])
        self.assertEqual(self.file.read_bytes(), draft)
        self.assertEqual(saved, edits.replace_diagram(self.file, draft, applied["revision"]))


    def test_xml_replace_retries_while_the_file_is_unreadable(self):
        before = self.cli("inspect")
        self.file.write_bytes(b"<mxfile><diagram")
        with self.assertRaises(edits.EditError) as error:
            edits.replace_diagram(self.file, self.original, before["revision"])
        self.assertEqual(error.exception.code, "busy")
        self.assertEqual(self.file.read_bytes(), b"<mxfile><diagram")

    def replace_page(self, revision, xml, *args, code=0):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "relay.py"), "replace", str(self.file),
             "--revision", revision, *args],
            input=xml, text=True, capture_output=True,
        )
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_page_operations_add_rename_and_remove_pages(self):
        before = self.cli("inspect")
        first = before["page"]
        result = self.cli("apply", data={"revision": before["revision"], "page": "flows", "operations": [
            {"op": "add_page", "id": "flows", "name": "Flows"},
            {"op": "add_node", "id": "start", "label": "Start", "kind": "client"},
        ]})
        self.assertEqual([change["op"] for change in result["changes"]], ["add_page", "add_node"])
        after = self.cli("inspect", "--page", "flows")
        self.assertIn({"id": "flows", "name": "Flows"}, after["pages"])
        self.assertEqual(after["nodes"], [{"id": "start", "label": "Start"}])

        renamed = self.cli("apply", data={"revision": after["revision"], "operations": [
            {"op": "rename_page", "id": "flows", "name": "Auth flows"},
        ]})
        self.assertNotIn("page", renamed)
        removed = self.cli("apply", data={"revision": renamed["revision"], "operations": [
            {"op": "remove_page", "id": "flows"},
        ]})
        pages = self.cli("inspect")["pages"]
        self.assertEqual([page["id"] for page in pages], [page["id"] for page in before["pages"]])
        self.assertEqual(self.cli("inspect", "--page", first)["nodes"], before["nodes"])

        only = [{"op": "remove_page", "id": page["id"]} for page in pages]
        error = self.cli("apply", data={"revision": removed["revision"], "operations": only}, code=2)
        self.assertEqual(error["operation"], len(only) - 1)
        self.assertEqual(self.cli("inspect")["revision"], removed["revision"])

    def test_cell_operations_require_a_page(self):
        before = self.cli("inspect")
        error = self.cli("apply", data={"revision": before["revision"], "operations": [
            {"op": "set_label", "id": "w2", "label": "Orders"}]}, code=2)
        self.assertEqual(error["operation"], 0)
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_page_operations_wrap_a_bare_graph_model(self):
        self.file.write_text('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
                             '</root></mxGraphModel>', encoding="utf-8")
        before = self.cli("inspect")
        self.cli("apply", data={"revision": before["revision"], "operations": [
            {"op": "add_page", "id": "second"}]})
        after = self.cli("inspect", "--page", "second")
        self.assertEqual(after["pages"], [{"id": "main", "name": "Page-1"}, {"id": "second", "name": "second"}])

    def test_replace_page_adds_and_replaces_one_page(self):
        before = self.cli("inspect")
        page = ('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
                '<mxCell id="n" value="Login" vertex="1" parent="1">'
                '<mxGeometry x="10" y="10" width="80" height="40" as="geometry"/></mxCell>'
                '</root></mxGraphModel>')
        added = self.replace_page(before["revision"], page, "--page", "login", "--name", "Login")
        self.assertEqual(added["page"], "login")
        self.assertEqual(self.cli("inspect", "--page", "login")["nodes"], [{"id": "n", "label": "Login"}])
        self.assertEqual(self.cli("inspect", "--page", before["page"])["nodes"], before["nodes"])

        replaced = self.replace_page(added["revision"], page.replace("Login", "Sign in"), "--page", "login")
        after = self.cli("inspect", "--page", "login")
        self.assertEqual(after["revision"], replaced["revision"])
        self.assertEqual(after["nodes"], [{"id": "n", "label": "Sign in"}])
        self.assertIn({"id": "login", "name": "Login"}, after["pages"])

        stale = self.replace_page(added["revision"], page, "--page", "login", code=2)
        self.assertEqual(stale["error"], "conflict")
        broken = self.replace_page(replaced["revision"], page.replace('parent="1">', 'parent="9">'),
                                   "--page", "login", code=2)
        self.assertEqual(broken["error"], "invalid_diagram")

    def test_sequence_lays_out_lifelines_and_attached_messages(self):
        before = self.cli("inspect", "--geometry")
        result = self.batch(before, {
            "op": "add_sequence", "id": "login", "title": "Login",
            "participants": [{"id": "client", "label": "Client", "kind": "client"},
                             {"id": "auth", "label": "Auth Service"},
                             {"id": "db", "label": "Auth DB", "kind": "database"}],
            "messages": [{"from": "client", "to": "auth", "label": "POST /auth/login"},
                         {"from": "auth", "to": "db", "label": "find user"},
                         {"from": "auth", "to": "auth", "label": "check password"},
                         {"divider": "Success"},
                         {"from": "auth", "to": "client", "label": "tokens", "reply": True},
                         {"note": "401 on a wrong password"}],
        })
        frame = result["changes"][0]
        after = self.cli("inspect", "--geometry", "--style")
        nodes = {node["id"]: node for node in after["nodes"]}
        edges = {edge["id"]: edge for edge in after["edges"]}
        fx, fy, fw, fh = nodes["login"]["bounds"]
        self.assertEqual([frame["x"], frame["y"], frame["width"], frame["height"]], [fx, fy, fw, fh])
        for node in before["nodes"]:
            x, y, w, h = node["bounds"]
            if node["parent"] == nodes["login"]["parent"]:
                self.assertTrue(fx + fw <= x or x + w <= fx or fy + fh <= y or y + h <= fy)
        lifelines = [nodes[f"login.{key}"] for key in ("client", "auth", "db")]
        self.assertTrue(all(node["parent"] == "login" for node in lifelines))
        self.assertTrue(all("umlLifeline" in node["style"] for node in lifelines))
        self.assertEqual(sorted(node["bounds"][0] for node in lifelines), [node["bounds"][0] for node in lifelines])
        for node in lifelines:
            x, y, w, h = node["bounds"]
            self.assertTrue(0 <= x and x + w <= fw and 0 <= y and y + h <= fh)
        self.assertEqual((edges["login.msg-1"]["from"], edges["login.msg-1"]["to"]), ("login.client", "login.auth"))
        self.assertIn("dashed=1", edges["login.msg-5"]["style"])
        self.assertEqual(nodes["login.divider-4"]["label"], "Success")
        self.assertEqual(nodes["login.note-6"]["label"], "401 on a wrong password")
        exits = [float(re.search(r"exitY=([0-9.]+)", edges[f"login.msg-{row}"]["style"]).group(1))
                 for row in (1, 2, 3, 5)]
        self.assertEqual(exits, sorted(exits))
        self.assertTrue(all(0 < value < 1 for value in exits))

        latest = self.cli("inspect")
        self.batch(latest, {"op": "remove", "id": "login", "cascade": True})
        remaining = self.cli("inspect")
        self.assertFalse(any(node["id"].startswith("login") for node in remaining["nodes"]))
        self.assertEqual(remaining["edges"], before_edges(before))

    def test_sequence_fragments_wrap_their_messages(self):
        before = self.cli("inspect")
        result = self.batch(before, {
            "op": "add_sequence", "id": "flow", "title": "Auth",
            "participants": [{"id": "client", "label": "Client"}, {"id": "auth", "label": "Auth"}],
            "messages": [
                {"from": "client", "to": "auth", "label": "login"},
                {"fragment": "alt", "label": "password ok", "messages": [
                    {"from": "auth", "to": "client", "label": "tokens", "reply": True}],
                 "else": [{"label": "wrong password", "messages": [
                     {"from": "auth", "to": "client", "label": "401", "reply": True},
                     {"fragment": "opt", "label": "[5 failures]", "messages": [
                         {"from": "auth", "to": "client", "label": "429", "reply": True}]}]}]},
                {"from": "client", "to": "auth", "label": "after"}]})
        self.assertNotIn("warnings", result)
        after = self.cli("inspect", "--geometry", "--style")
        nodes = {node["id"]: node for node in after["nodes"]}
        edges = {edge["id"]: edge for edge in after["edges"]}
        outer, inner = nodes["flow.frag-1"], nodes["flow.frag-2"]
        self.assertEqual((outer["label"], inner["label"]), ("alt", "opt"))
        self.assertIn("shape=umlFrame", outer["style"])
        self.assertNotIn("container=1", outer["style"])
        self.assertEqual(nodes["flow.frag-1-label"]["label"], "[password ok]")
        self.assertEqual(nodes["flow.frag-1-else-1-label"]["label"], "[wrong password]")
        self.assertEqual(nodes["flow.frag-2-label"]["label"], "[5 failures]")
        lifeline = nodes["flow.client"]["bounds"]

        def row_y(edge_id):
            fraction = float(re.search(r"exitY=([0-9.]+)", edges[edge_id]["style"]).group(1))
            return lifeline[1] + fraction * lifeline[3]

        def inside(box, y):
            return box["bounds"][1] < y < box["bounds"][1] + box["bounds"][3]

        rows = {edge["label"]: edge["id"] for edge in after["edges"] if edge["id"].startswith("flow.msg-")}
        self.assertFalse(inside(outer, row_y(rows["login"])))
        self.assertFalse(inside(outer, row_y(rows["after"])))
        self.assertTrue(all(inside(outer, row_y(rows[label])) for label in ("tokens", "401", "429")))
        self.assertTrue(inside(inner, row_y(rows["429"])))
        self.assertFalse(any(inside(inner, row_y(rows[label])) for label in ("tokens", "401")))
        divider = nodes["flow.frag-1-else-1"]["bounds"]
        self.assertTrue(row_y(rows["tokens"]) < divider[1] < row_y(rows["401"]))
        ox, _, ow, _ = outer["bounds"]
        ix, _, iw, _ = inner["bounds"]
        self.assertTrue(ox < ix and ix + iw < ox + ow)

    def test_sequence_fragments_reject_bad_shapes_without_writing(self):
        before = self.cli("inspect")
        base = {"op": "add_sequence", "id": "seq",
                "participants": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}
        message = {"from": "a", "to": "b", "label": "x"}

        def nest(depth):
            return message if depth == 0 else {"fragment": "opt", "messages": [nest(depth - 1)]}

        for messages in ([{"fragment": "maybe", "messages": [message]}],
                         [{"fragment": "opt", "messages": [message], "else": [{"messages": [message]}]}],
                         [{"fragment": "loop", "messages": []}],
                         [nest(4)]):
            error = self.batch(before, {**base, "messages": messages}, code=2)
            self.assertEqual(error["error"], "invalid_edit", messages)
        self.assertEqual(self.file.read_bytes(), self.original)
        self.batch(before, {**base, "messages": [nest(3)]})

    def test_sequence_keeps_its_height_and_participant_ids(self):
        before = self.cli("inspect")
        self.batch(before, {
            "op": "add_sequence", "id": "plain",
            "participants": [{"id": "note-1-store", "label": "Store"}, {"id": "msg-2-api", "label": "API"}],
            "messages": [{"from": "note-1-store", "to": "msg-2-api", "label": "a"},
                         {"from": "msg-2-api", "to": "note-1-store", "label": "b", "reply": True}]})
        nodes = {node["id"]: node for node in self.cli("inspect", "--geometry")["nodes"]}
        # Header, half a row, two rows and half a row, as before fragments existed.
        self.assertEqual(nodes["plain.note-1-store"]["bounds"][3],
                         edits.SEQ_HEADER + edits.SEQ_ROW * 3)
        latest = self.cli("inspect")
        error = self.batch(latest, {
            "op": "add_sequence", "id": "taken", "participants": [{"id": "frag-1-x", "label": "X"}],
            "messages": [{"from": "frag-1-x", "to": "frag-1-x", "label": "x"}]}, code=2)
        self.assertEqual(error["error"], "invalid_edit")

    def test_fragments_let_clicks_through_and_frame_their_dividers(self):
        before = self.cli("inspect")
        self.batch(before, {
            "op": "add_sequence", "id": "retry",
            "participants": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            "messages": [{"fragment": "loop", "label": "until ok", "messages": [
                {"divider": "retry"}, {"note": "backoff"}, {"from": "a", "to": "b", "label": "call"}]}]})
        nodes = {node["id"]: node for node in self.cli("inspect", "--geometry", "--style")["nodes"]}
        for key in ("retry.frag-1", "retry.frag-1-label"):
            self.assertIn("pointerEvents=0", nodes[key]["style"])
        bx, _, bw, _ = nodes["retry.frag-1"]["bounds"]
        for key in ("retry.divider-1", "retry.note-2"):
            x, _, w, _ = nodes[key]["bounds"]
            self.assertTrue(bx < x and x + w < bx + bw, key)

    def test_nodes_in_a_hand_made_uml_frame_still_warn_on_overlap(self):
        def overlaps(inner):
            xml = ('<mxfile><diagram id="d" name="D"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
                   '<mxCell id="box" vertex="1" parent="1" style="shape=umlFrame;container=1;">'
                   '<mxGeometry x="0" y="0" width="600" height="400" as="geometry"/></mxCell>'
                   f'<mxCell id="{inner}p" vertex="1" parent="box" value="P">'
                   '<mxGeometry x="20" y="40" width="120" height="60" as="geometry"/></mxCell>'
                   f'<mxCell id="{inner}q" vertex="1" parent="box" value="Q">'
                   '<mxGeometry x="60" y="60" width="120" height="60" as="geometry"/></mxCell>'
                   '</root></mxGraphModel></diagram></mxfile>')
            return edits.Document(xml).model("d").overlaps()

        self.assertEqual(overlaps(""), {("p", "q")})  # Nodes a user put in a UML frame
        self.assertEqual(overlaps("box."), set())  # Cells add_sequence laid out in its frame

    def test_history_restores_a_page_deleted_by_accident(self):
        start = self.cli("inspect")
        pages = self.cli("apply", data={"revision": start["revision"], "operations": [
            {"op": "add_page", "id": "flow", "name": "Flow"},
            {"op": "add_node", "page": "flow", "id": "a", "label": "A", "placement": {"x": 0, "y": 0}},
            {"op": "add_node", "page": "flow", "id": "b", "label": "B", "placement": {"right": "a"}}]})
        self.assertEqual(len(pages["changes"]), 3)
        kept = self.cli("history")
        self.assertEqual(kept["current"], pages["revision"])
        self.assertEqual(kept["versions"][0]["revision"], start["revision"])

        # Someone empties the page in the editor, and the main page changes after that.
        emptied = self.replace_page(pages["revision"], '<mxGraphModel><root><mxCell id="0"/>'
                                    '<mxCell id="1" parent="0"/></root></mxGraphModel>', "--page", "flow")
        later = self.cli("apply", data={"page": start["page"], "revision": emptied["revision"],
                                        "operations": [{"op": "set_label", "id": "w2", "label": "Orders"}]})
        versions = self.cli("history")["versions"]
        full = next(item for item in versions if item["revision"] == pages["revision"])
        self.assertEqual({page["id"]: page["nodes"] for page in full["pages"]}["flow"], 2)

        restored = self.cli("restore", "--from", pages["revision"][:10], "--revision", later["revision"],
                            "--page", "flow")
        self.assertEqual(restored["restored"], pages["revision"])
        summary = self.cli("inspect", "--summary")
        outline = {page["id"]: page for page in summary["pages"]}
        self.assertEqual(sorted(outline["flow"]["nodes"]), ["A [a]", "B [b]"])
        self.assertIn("Orders [w2]", json.dumps(outline[start["page"]]["nodes"], ensure_ascii=False))
        # The restore itself is kept, so it can be undone the same way.
        self.assertEqual(self.cli("history")["versions"][0]["revision"], later["revision"])

    def test_restore_checks_the_version_and_the_current_revision(self):
        start = self.cli("inspect")
        changed = self.batch(start, {"op": "set_label", "id": "w2", "label": "Orders"})
        error = self.cli("restore", "--from", "0123456789", "--revision", changed["revision"], code=2)
        self.assertEqual(error["error"], "unknown_version")
        error = self.cli("restore", "--from", start["revision"], "--revision", start["revision"], code=2)
        self.assertEqual(error["error"], "conflict")
        whole = self.cli("restore", "--from", start["revision"], "--revision", changed["revision"])
        self.assertEqual(whole["revision"], start["revision"])
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_history_keeps_a_bounded_number_of_versions(self):
        with mock.patch.object(edits.registry, "HISTORY_LIMIT", 3):
            for index in range(5):
                edits.registry.keep_version(self.file, f"{index:064d}", b"<mxfile/>")
                time.sleep(0.002)
        kept = [revision for revision, _, _ in edits.registry.versions(self.file)]
        self.assertEqual(kept, [f"{index:064d}" for index in (4, 3, 2)])

    def test_restore_takes_a_revision_kept_more_than_once(self):
        start = self.cli("inspect")
        first = self.batch(start, {"op": "set_label", "id": "w2", "label": "Orders"})
        back = self.cli("restore", "--from", start["revision"], "--revision", first["revision"])
        self.assertEqual(back["revision"], start["revision"])
        again = self.batch(self.cli("inspect"), {"op": "set_label", "id": "w2", "label": "Billing"})
        kept = [revision for revision, _, _ in edits.registry.versions(self.file.resolve())]
        self.assertEqual(kept.count(start["revision"]), 2)
        restored = self.cli("restore", "--from", start["revision"], "--revision", again["revision"])
        self.assertEqual(restored["restored"], start["revision"])
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_editor_autosaves_keep_one_version_per_burst(self):
        path = self.file.resolve()
        for index in range(4):
            edits.registry.keep_version(path, f"{index:064d}", b"<mxfile/>", autosave=True)
            time.sleep(0.002)
        self.assertEqual([revision for revision, _, _ in edits.registry.versions(path)], [f"{0:064d}"])
        # Agent writes are always kept.
        edits.registry.keep_version(path, f"{9:064d}", b"<mxfile/>")
        self.assertEqual(len(edits.registry.versions(path)), 2)
        with mock.patch.object(edits.registry, "AUTOSAVE_SPACING", 0):
            edits.registry.keep_version(path, f"{5:064d}", b"<mxfile/>", autosave=True)
        self.assertEqual(len(edits.registry.versions(path)), 3)

    def test_sequence_rejects_unknown_participants_without_writing(self):
        before = self.cli("inspect")
        error = self.batch(before, {
            "op": "add_sequence", "id": "seq", "participants": [{"id": "a", "label": "A"}],
            "messages": [{"from": "a", "to": "b", "label": "?"}]}, code=2)
        self.assertEqual(error["error"], "unknown_cell")
        self.assertEqual((error["operation"], error["item"]), (0, 0))
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_page_replace_and_apply_retry_while_the_file_is_unreadable(self):
        before = self.cli("inspect")
        self.file.write_bytes(b"<mxfile><diagram")
        page = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>'
        replaced = self.replace_page(before["revision"], page, "--page", "login", code=2)
        self.assertEqual(replaced["error"], "busy")
        applied = self.batch(before, {"op": "set_label", "id": "w2", "label": "Orders"}, code=2)
        self.assertEqual(applied["error"], "busy")
        pages = self.cli("apply", data={"revision": before["revision"], "operations": [
            {"op": "add_page", "id": "flows"}]}, code=2)
        self.assertEqual(pages["error"], "busy")
        self.assertEqual(self.file.read_bytes(), b"<mxfile><diagram")

    def test_writes_report_busy_while_another_writer_is_saving(self):
        before = self.cli("inspect")
        page = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>'
        saving = ValueError("File is being written")
        with mock.patch.object(edits, "read_snapshot", side_effect=saving):
            with self.assertRaises(edits.EditError) as replaced:
                edits.replace_page(self.file, page.encode(), before["revision"], "login")
            with self.assertRaises(edits.EditError) as applied:
                edits.apply(self.file, {"revision": before["revision"], "page": before["page"],
                                        "operations": [{"op": "set_label", "id": "w2", "label": "Orders"}]})
        self.assertEqual((replaced.exception.code, applied.exception.code), ("busy", "busy"))
        self.assertEqual(self.file.read_bytes(), self.original)

    def nodes(self, *args):
        return {node["id"]: node for node in self.cli("inspect", "--geometry", "--style", *args)["nodes"]}

    def test_apply_without_revision_uses_the_current_file(self):
        before = self.cli("inspect")
        result = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_label", "id": "w2", "label": "Orders"}]})
        self.assertEqual(result["changes"], [{"op": "set_label", "id": "w2"}])
        self.assertEqual(self.cli("inspect")["revision"], result["revision"])
        missing = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_label", "id": "gone", "label": "x"}]}, code=2)
        self.assertEqual(missing["error"], "unknown_cell")

    def test_set_kind_changes_shape_and_keeps_links(self):
        before = self.cli("inspect")
        self.batch(before, {"op": "add_node", "id": "q", "label": "Queue", "placement": {"x": 900, "y": 100}},
                   {"op": "connect", "id": "q-link", "from": "w2", "to": "q"})
        self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_kind", "id": "q", "kind": "database"}]})
        node = self.nodes()["q"]
        self.assertIn("shape=cylinder3", node["style"])
        self.assertNotIn("rounded=1", node["style"])
        self.assertIn("html=1", node["style"])
        # 160x62 service at (900, 100) becomes a 150x88 database at the same corner.
        self.assertEqual(node["bounds"], [900.0, 100.0, 150.0, 88.0])
        self.assertEqual(node["label"], "Queue")
        back = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_kind", "id": "q", "kind": "service"}]})
        node = self.nodes()["q"]
        self.assertNotIn("shape=cylinder3", node["style"])
        self.assertEqual(node["bounds"], [900.0, 100.0, 160.0, 62.0])
        self.assertTrue(any(edge["id"] == "q-link" for edge in self.cli("inspect")["edges"]))
        same = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_kind", "id": "q", "kind": "service"}]})
        self.assertEqual(same["changes"], [])
        self.assertEqual(same["revision"], back["revision"])

    def test_set_color_sets_named_and_hex_colours(self):
        before = self.cli("inspect")
        edge = before["edges"][0]["id"]
        self.batch(before, {"op": "set_color", "id": "w2", "color": "green"},
                   {"op": "set_color", "id": "lb", "fill": "#FFF", "stroke": "none", "text": "#123456"},
                   {"op": "set_color", "id": edge, "color": "red"})
        after = self.cli("inspect", "--style")
        styles = {item["id"]: item["style"] for item in after["nodes"] + after["edges"]}
        self.assertIn("fillColor=#DCFCE7;", styles["w2"])
        self.assertIn("strokeColor=#16A34A;", styles["w2"])
        self.assertEqual(styles["w2"].count("fillColor="), 1)
        self.assertIn("fillColor=#FFF;", styles["lb"])
        self.assertIn("strokeColor=none;", styles["lb"])
        self.assertIn("fontColor=#123456;", styles["lb"])
        self.assertIn("strokeColor=#DC2626;", styles[edge])
        self.assertNotIn("fillColor", styles[edge])
        for operation, message in (({"op": "set_color", "id": "w2", "fill": "green"}, "fill"),
                                   ({"op": "set_color", "id": "w2", "color": "teal"}, "teal"),
                                   ({"op": "set_color", "id": edge, "fill": "#FFF"}, "fill"),
                                   ({"op": "set_color", "id": "w2"}, "Give")):
            error = self.batch(after, operation, code=2)
            self.assertIn(message, error["message"])

    def test_connect_sides(self):
        before = self.cli("inspect")
        self.batch(before, {"op": "connect", "id": "side", "from": "w2", "to": "lb",
                            "from_side": "right", "to_side": "top"})
        style = next(e["style"] for e in self.cli("inspect", "--style")["edges"] if e["id"] == "side")
        self.assertIn("exitX=1;exitY=0.5;", style)
        self.assertIn("entryX=0.5;entryY=0;", style)
        error = self.batch(self.cli("inspect"), {"op": "connect", "from": "w2", "to": "lb",
                                                 "id": "bad", "from_side": "up"}, code=2)
        self.assertIn("from_side", error["message"])

    def test_groups_wrap_nodes_and_grow(self):
        before = self.cli("inspect")
        self.batch(before,
                   {"op": "add_node", "id": "a", "label": "A", "placement": {"x": 1000, "y": 100}},
                   {"op": "add_node", "id": "b", "label": "B", "placement": {"x": 1000, "y": 200}},
                   {"op": "connect", "id": "a-w2", "from": "w2", "to": "a"},
                   {"op": "add_group", "id": "workers", "label": "Workers", "children": ["a", "b"],
                    "color": "gray"})
        nodes = self.nodes()
        gx, gy, gw, gh = nodes["workers"]["bounds"]
        self.assertEqual((gx, gy), (1000, 100))
        self.assertEqual(nodes["a"]["group"], "workers")
        self.assertEqual(nodes["a"]["bounds"][:2], [edits.GROUP_PAD, edits.GROUP_HEADER])
        self.assertIn("container=1", nodes["workers"]["style"])
        self.assertNotIn("warnings", self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_label", "id": "a", "label": "A"}]}))
        root = ET.parse(self.file).getroot().find(".//root")
        order = [cell.get("id") for cell in root.iter("mxCell")]
        self.assertLess(order.index("workers"), order.index("a"))

        # A node placed next to a grouped node joins the group, which grows to fit it.
        added = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "add_node", "id": "c", "label": "C", "placement": {"below": "b"}}]})
        self.assertEqual(added["changes"][0]["parent"], "workers")
        nodes = self.nodes()
        cx, cy, cw, ch = nodes["c"]["bounds"]
        self.assertEqual(nodes["c"]["group"], "workers")
        self.assertGreaterEqual(nodes["workers"]["bounds"][3], cy + ch + edits.GROUP_PAD)

        # Moving the group keeps the children in place inside it; a child can move within it.
        self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "move_node", "id": "workers", "placement": {"x": 1200, "y": 400}},
            {"op": "move_node", "id": "a", "placement": {"right": "b"}}]})
        nodes = self.nodes()
        self.assertEqual(nodes["workers"]["bounds"][:2], [1200.0, 400.0])
        ax, ay, aw, ah = nodes["a"]["bounds"]
        bx, by, bw, bh = nodes["b"]["bounds"]
        self.assertGreaterEqual(ax, bx + bw + edits.GROUP_GAP)
        self.assertGreaterEqual(nodes["workers"]["bounds"][2], ax + aw + edits.GROUP_PAD)

        error = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "add_group", "id": "mixed", "label": "Mixed", "children": ["a", "w2"]}]}, code=2)
        self.assertIn("share one container", error["message"])
        error = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_kind", "id": "workers", "kind": "service"}]}, code=2)
        self.assertEqual(error["error"], "has_dependents")
        error = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "remove", "id": "workers", "cascade": True}]}, code=2)
        self.assertEqual(error["error"], "revision_required")
        self.batch(self.cli("inspect"), {"op": "remove", "id": "workers", "cascade": True})
        self.assertFalse({"workers", "a", "b", "c"} & set(self.nodes()))

    def test_a_node_becomes_a_group_and_keeps_its_links(self):
        before = self.cli("inspect")
        links = [edge for edge in before["edges"] if "w2" in (edge["from"], edge["to"])]
        self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_kind", "id": "w2", "kind": "group"},
            {"op": "add_node", "id": "w2-1", "label": "Worker 1", "parent": "w2"},
            {"op": "add_node", "id": "w2-2", "label": "Worker 2", "parent": "w2"}]})
        nodes = self.nodes()
        self.assertEqual(nodes["w2-1"]["bounds"][:2], [edits.GROUP_PAD, edits.GROUP_HEADER])
        self.assertGreater(nodes["w2-2"]["bounds"][1], nodes["w2-1"]["bounds"][1])
        x, y, w, h = nodes["w2"]["bounds"]
        self.assertGreaterEqual(h, nodes["w2-2"]["bounds"][1] + nodes["w2-2"]["bounds"][3] + edits.GROUP_PAD)
        after = [edge for edge in self.cli("inspect")["edges"] if "w2" in (edge["from"], edge["to"])]
        self.assertEqual(after, links)
        error = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "add_node", "id": "x", "label": "X", "parent": "lb"}]}, code=2)
        self.assertIn("not a group", error["message"])


    def test_apply_warns_about_new_overlaps_only(self):
        before = self.cli("inspect", "--geometry")
        w2 = next(node for node in before["nodes"] if node["id"] == "w2")
        x, y, _, _ = w2["bounds"]
        result = self.batch(before, {"op": "add_node", "id": "over", "label": "Over",
                                     "placement": {"x": x + 10, "y": y + 10}})
        self.assertEqual(result["warnings"], [{"overlap": ["over", "w2"], "page": before["page"]}])
        result = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "set_label", "id": "over", "label": "Still over"}]})
        self.assertNotIn("warnings", result)
        sequence = self.cli("apply", data={"page": before["page"], "operations": [
            {"op": "add_sequence", "id": "seq", "placement": {"x": 2000, "y": 0},
             "participants": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
             "messages": [{"from": "a", "to": "b", "label": "hi"}, {"divider": "Then"},
                          {"note": "done"}]}]})
        self.assertNotIn("warnings", sequence)


    def test_growing_group_pushes_neighbours_instead_of_overlapping(self):
        demo = self.file.with_name("demo.drawio")
        demo.write_text('<mxfile><diagram id="p" name="P"><mxGraphModel><root><mxCell id="0"/>'
                        '<mxCell id="1" parent="0"/></root></mxGraphModel></diagram></mxfile>')
        self.file = demo
        self.cli("apply", data={"page": "p", "operations": [
            {"op": "add_node", "id": "api", "label": "API", "placement": {"x": 100, "y": 100}},
            {"op": "add_node", "id": "db", "kind": "database", "label": "DB", "placement": {"right": "api"}},
            {"op": "add_node", "id": "queue", "label": "Queue", "placement": {"below": "api"}},
            {"op": "add_node", "id": "far", "label": "Far", "placement": {"x": 0, "y": 0}}]})
        before = self.nodes()
        api, db, queue = (before[key]["bounds"] for key in ("api", "db", "queue"))
        self.assertEqual(db[0], api[0] + api[2] + edits.GAP)
        self.assertEqual(queue[1], api[1] + api[3] + edits.GAP)
        result = self.cli("apply", data={"page": "p", "operations": [
            {"op": "set_kind", "id": "api", "kind": "group"},
            {"op": "add_node", "id": "w1", "label": "W1", "parent": "api"},
            {"op": "add_node", "id": "w2", "label": "W2", "placement": {"below": "w1"}},
            {"op": "add_node", "id": "w3", "label": "W3", "placement": {"right": "w1"}}]})
        self.assertNotIn("warnings", result)
        after = self.nodes()
        self.assertEqual(after["api"]["bounds"][:2], before["api"]["bounds"][:2])
        self.assertEqual(after["far"]["bounds"], before["far"]["bounds"])
        w1, w2, w3 = (after[key]["bounds"] for key in ("w1", "w2", "w3"))
        self.assertEqual(w2[1], w1[1] + w1[3] + edits.GROUP_GAP)
        self.assertEqual(w3[0], w1[0] + w1[2] + edits.GROUP_GAP)
        ax, ay, aw, ah = after["api"]["bounds"]
        self.assertGreaterEqual(after["db"]["bounds"][0], ax + aw)
        self.assertGreaterEqual(after["queue"]["bounds"][1], ay + ah)


    def blank(self):
        self.file = self.file.with_name("blank.drawio")
        self.file.write_text('<mxfile><diagram id="p" name="P"><mxGraphModel><root><mxCell id="0"/>'
                             '<mxCell id="1" parent="0"/></root></mxGraphModel></diagram></mxfile>')

    def apply_ops(self, *operations, code=0):
        return self.cli("apply", data={"page": "p", "operations": operations}, code=code)

    def test_sequence_frames_are_not_groups(self):
        self.blank()
        self.apply_ops({"op": "add_sequence", "id": "s", "placement": {"x": 0, "y": 0},
                        "participants": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
                        "messages": [{"from": "a", "to": "b", "label": "hi"}, {"divider": "Then"}]})
        before = self.nodes()
        error = self.apply_ops({"op": "move_node", "id": "s.b", "placement": {"x": 300, "y": 48}}, code=2)
        self.assertIn("drawing layer or in a group", error["message"])
        error = self.apply_ops({"op": "add_node", "id": "n", "label": "N", "parent": "s"}, code=2)
        self.assertIn("not a group", error["message"])
        self.apply_ops({"op": "add_node", "id": "n", "label": "N", "placement": {"x": 600, "y": 0}})
        after = self.nodes()
        for key in ("s", "s.a", "s.b", "s.divider-2"):
            self.assertEqual(after[key]["bounds"], before[key]["bounds"])

    def test_growth_only_pushes_nodes_in_its_way(self):
        self.blank()
        self.apply_ops({"op": "add_node", "id": "a", "label": "A", "placement": {"x": 0, "y": 0}},
                       {"op": "add_node", "id": "right", "label": "R", "placement": {"x": 200, "y": 0}},
                       {"op": "add_node", "id": "next", "label": "N", "placement": {"x": 400, "y": 0}},
                       {"op": "add_node", "id": "below", "label": "B", "placement": {"x": 0, "y": 100}},
                       {"op": "add_node", "id": "far", "label": "F", "placement": {"x": 2000, "y": 3000}},
                       {"op": "add_node", "id": "low", "label": "L", "placement": {"x": 600, "y": 400}})
        before = self.nodes()
        self.assertNotIn("warnings", self.apply_ops({"op": "set_kind", "id": "a", "kind": "group"}))
        after = self.nodes()
        dw, dh = 240 - 160, 160 - 62
        self.assertEqual(after["right"]["bounds"][0], before["right"]["bounds"][0] + dw)
        self.assertEqual(after["next"]["bounds"][0], before["next"]["bounds"][0] + dw)
        self.assertEqual(after["below"]["bounds"][1], before["below"]["bounds"][1] + dh)
        self.assertEqual(after["far"]["bounds"], before["far"]["bounds"])
        self.assertEqual(after["low"]["bounds"], before["low"]["bounds"])

    def test_native_draw_io_groups_do_not_adopt_new_nodes(self):
        self.file = self.file.with_name("native.drawio")
        self.file.write_text(
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="g" value="" style="group" vertex="1" parent="1">'
            '<mxGeometry x="100" y="100" width="160" height="62" as="geometry"/></mxCell>'
            '<mxCell id="n" value="N" style="rounded=1;" vertex="1" parent="g">'
            '<mxGeometry width="160" height="62" as="geometry"/></mxCell>'
            '</root></mxGraphModel></diagram></mxfile>')
        error = self.apply_ops({"op": "add_node", "id": "m", "label": "M", "placement": {"below": "n"}}, code=2)
        self.assertIn("same group or on a drawing layer", error["message"])
        self.assertNotIn("m", self.nodes())

    def test_set_kind_keeps_text_formatting(self):
        self.blank()
        self.apply_ops({"op": "add_node", "id": "q", "label": "Q", "placement": {"x": 0, "y": 0}})
        tree = ET.parse(self.file)
        node = tree.getroot().find(".//mxCell[@id='q']")
        node.set("style", node.get("style") + "fontStyle=1;align=left;")
        tree.write(self.file)
        self.apply_ops({"op": "set_kind", "id": "q", "kind": "database"})
        style = self.nodes()["q"]["style"]
        self.assertIn("fontStyle=1;", style)
        self.assertIn("align=left;", style)
        self.apply_ops({"op": "set_kind", "id": "q", "kind": "group"})
        self.apply_ops({"op": "set_kind", "id": "q", "kind": "service"})
        style = self.nodes()["q"]["style"]
        self.assertNotIn("container=1", style)
        self.assertNotIn("align=left", style)
        self.assertEqual(style.count("fillColor="), 1)

    def test_group_is_drawn_below_edges_between_its_nodes(self):
        self.file = self.file.with_name("edges-first.drawio")
        self.file.write_text(
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="e" edge="1" parent="1" source="a" target="b"><mxGeometry relative="1" as="geometry"/>'
            '</mxCell><mxCell id="a" value="A" vertex="1" parent="1">'
            '<mxGeometry x="0" y="0" width="160" height="62" as="geometry"/></mxCell>'
            '<mxCell id="b" value="B" vertex="1" parent="1">'
            '<mxGeometry x="0" y="200" width="160" height="62" as="geometry"/></mxCell>'
            '</root></mxGraphModel></diagram></mxfile>')
        self.apply_ops({"op": "add_group", "id": "g", "label": "G", "children": ["a", "b"]})
        order = [cell.get("id") for cell in ET.parse(self.file).getroot().iter("mxCell")]
        self.assertLess(order.index("g"), order.index("e"))

    def test_destructive_batches_need_a_revision(self):
        before = self.cli("inspect")
        for operation in ({"op": "remove", "id": "dispatch2", "cascade": True},
                          {"op": "remove_page", "id": before["page"]}):
            error = self.cli("apply", data={"page": before["page"], "operations": [operation]}, code=2)
            self.assertEqual(error["error"], "revision_required")
        self.assertEqual(self.file.read_bytes(), self.original)
        self.cli("apply", data={"page": before["page"], "operations": [{"op": "remove", "id": "dispatch2"}]})


    def test_summary_outlines_every_page_with_groups(self):
        self.cli("apply", data={"page": "service-architecture", "operations": [
            {"op": "add_group", "id": "pool", "label": "Workers", "children": ["w1", "w2"]},
            {"op": "add_page", "id": "flows", "name": "Flows"},
        ]})
        result = self.cli("inspect", "--summary")
        self.assertEqual(result["path"], str(self.file.resolve()))
        self.assertEqual([page["name"] for page in result["pages"]], ["Архитектура сервиса", "Flows"])
        first = result["pages"][0]
        self.assertGreater(first["edges"], 0)
        groups = [entry for entry in first["nodes"] if isinstance(entry, dict)]
        self.assertEqual(list(groups[0]), ["Workers [pool]"])
        self.assertEqual([entry.rsplit(" ", 1)[1] for entry in groups[0]["Workers [pool]"]], ["[w1]", "[w2]"])
        self.assertTrue(any(entry.endswith("[client]") for entry in first["nodes"] if isinstance(entry, str)))
        self.assertEqual(result["pages"][1]["nodes"], [])

    def test_layers_under_a_custom_root_id(self):
        self.file.write_text(
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root>'
            '<mxCell id="c-0"/><mxCell id="c-1" parent="c-0"/>'
            '<mxCell id="box" value="Box" style="container=1;" vertex="1" parent="c-1">'
            '<mxGeometry x="0" y="0" width="200" height="200" as="geometry"/></mxCell>'
            '<mxCell id="inner" value="Inner" vertex="1" parent="box">'
            '<mxGeometry x="20" y="40" width="80" height="40" as="geometry"/></mxCell>'
            '</root></mxGraphModel></diagram></mxfile>', encoding="utf-8")
        nodes = {node["id"]: node for node in self.cli("inspect")["nodes"]}
        self.assertNotIn("group", nodes["box"])
        self.assertEqual(nodes["inner"]["group"], "box")
        summary = self.cli("inspect", "--summary")["pages"][0]["nodes"]
        self.assertEqual(summary, [{"Box [box]": ["Inner [inner]"]}])

    def test_summary_does_not_count_edge_labels_as_missing_nodes(self):
        self.file.write_text(
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="a" value="A" vertex="1" parent="1"><mxGeometry width="80" height="40" as="geometry"/></mxCell>'
            '<mxCell id="b" value="B" vertex="1" parent="1"><mxGeometry x="200" width="80" height="40" as="geometry"/></mxCell>'
            '<mxCell id="e" edge="1" parent="1" source="a" target="b"><mxGeometry relative="1" as="geometry"/></mxCell>'
            '<mxCell id="e-label" value="calls" style="edgeLabel;" vertex="1" connectable="0" parent="e">'
            '<mxGeometry x="-0.1" relative="1" as="geometry"/></mxCell>'
            '</root></mxGraphModel></diagram></mxfile>', encoding="utf-8")
        page = self.cli("inspect", "--summary")["pages"][0]
        self.assertEqual(page["nodes"], ["A [a]", "B [b]"])
        self.assertEqual(page["edges"], 1)

    def test_summary_reports_nodes_beyond_the_limit(self):
        result = edits.summary(self.file.resolve(), limit=3)
        nodes = result["pages"][0]["nodes"]
        self.assertEqual(len(nodes), 4)
        self.assertRegex(nodes[-1], r"^\.\.\. [0-9]+ more nodes$")

    def board(self):
        self.file.write_text(
            '<mxfile><diagram id="req" name="Requirements"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="later" value="Later" style="text;" vertex="1" parent="1">'
            '<mxGeometry x="300" y="0" width="100" height="30" as="geometry"/></mxCell>'
            '<mxCell id="pay" value="&lt;b&gt;Payments&lt;/b&gt;&lt;br&gt;via Stripe&lt;ul&gt;&lt;li&gt;cards&lt;/li&gt;'
            '&lt;li&gt;refunds&lt;/li&gt;&lt;/ul&gt;" style="shape=note;html=1;" vertex="1" parent="1">'
            '<mxGeometry x="0" y="40" width="160" height="80" as="geometry"/></mxCell>'
            '<mxCell id="must" value="Must" style="text;" vertex="1" parent="1">'
            '<mxGeometry x="0" y="0" width="100" height="30" as="geometry"/></mxCell>'
            '<mxCell id="box" value="Ops" style="container=1;" vertex="1" parent="1">'
            '<mxGeometry x="300" y="40" width="200" height="120" as="geometry"/></mxCell>'
            '<mxCell id="sms" value="SMS alerts" style="shape=note;" vertex="1" parent="box">'
            '<mxGeometry x="20" y="40" width="160" height="60" as="geometry"/></mxCell>'
            '</root></mxGraphModel></diagram></mxfile>', encoding="utf-8")

    def test_html_labels_keep_lines_and_list_items(self):
        self.board()
        nodes = {node["id"]: node["label"] for node in self.cli("inspect")["nodes"]}
        self.assertEqual(nodes["pay"], "Payments\nvia Stripe\n- cards\n- refunds")
        matched = self.cli("inspect", "--match", "via stripe - cards")["nodes"]
        self.assertEqual([node["id"] for node in matched], ["pay"])

    def test_summary_reads_top_to_bottom_and_shows_positions(self):
        self.board()
        plain = self.cli("inspect", "--summary")["pages"][0]["nodes"]
        self.assertEqual(plain, ["Must [must]", "Later [later]",
                                 "Payments\nvia Stripe\n- cards\n- refunds [pay]", {"Ops [box]": ["SMS alerts [sms]"]}])
        placed = self.cli("inspect", "--summary", "--geometry")["pages"][0]["nodes"]
        self.assertEqual(placed[0], "Must [must] @0,0 100x30")
        # Grouped nodes report page coordinates, not ones relative to their group.
        self.assertEqual(placed[3], {"Ops [box] @300,40 200x120": ["SMS alerts [sms] @320,80 160x60"]})


    def test_summary_keeps_rows_of_slightly_misaligned_notes(self):
        cells = "".join(
            f'<mxCell id="{key}" value="{key.upper()}" vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y}" width="160" height="80" as="geometry"/></mxCell>'
            for key, x, y in [("b", 200, 40), ("c", 400, 40), ("a", 0, 41), ("d", 0, 160), ("e", 200, 158)])
        self.file.write_text(
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            f'{cells}</root></mxGraphModel></diagram></mxfile>', encoding="utf-8")
        nodes = self.cli("inspect", "--summary")["pages"][0]["nodes"]
        self.assertEqual(nodes, ["A [a]", "B [b]", "C [c]", "D [d]", "E [e]"])

    def test_summary_of_one_page_is_complete(self):
        cells = "".join(
            f'<mxCell id="n{index}" value="Note {index}" vertex="1" parent="1">'
            f'<mxGeometry x="{index % 10 * 200}" y="{index // 10 * 100}" width="160" height="80" as="geometry"/>'
            '</mxCell>' for index in range(70))
        self.file.write_text(
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            f'{cells}</root></mxGraphModel></diagram>'
            '<diagram id="q" name="Q"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            '</root></mxGraphModel></diagram></mxfile>', encoding="utf-8")
        cut = self.cli("inspect", "--summary")["pages"][0]["nodes"]
        self.assertEqual((len(cut), cut[-1]), (61, "... 10 more nodes"))
        whole = self.cli("inspect", "--summary", "--geometry", "--page", "p")["pages"]
        self.assertEqual([page["id"] for page in whole], ["p"])
        self.assertEqual(len(whole[0]["nodes"]), 70)
        self.assertEqual(whole[0]["nodes"][69], "Note 69 [n69] @1800,600 160x80")
        error = self.cli("inspect", "--summary", "--page", "missing", code=2)
        self.assertEqual(error["error"], "unknown_page")


if __name__ == "__main__":
    unittest.main()
