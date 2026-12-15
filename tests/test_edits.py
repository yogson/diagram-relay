import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote
from xml.etree import ElementTree as ET
import zlib

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "plugins/diagram-relay/skills/live-diagram/scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import edits


class EditTests(unittest.TestCase):
    def setUp(self):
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
        self.assertEqual(result["nodes"][0]["label"], "Changed & ready")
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

if __name__ == "__main__":
    unittest.main()
