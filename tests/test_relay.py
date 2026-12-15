import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/diagram-relay"
sys.path.insert(0, str(PLUGIN / "skills/live-diagram/scripts"))
import relay


class DiagramTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "design.drawio"
        self.example = (ROOT / "examples/service.drawio").read_bytes()
        self.file.write_bytes(self.example)

    def test_partial_save_then_atomic_replacement(self):
        stream = relay.events(self.file)
        self.addCleanup(stream.close)
        event, first = next(stream)
        self.assertEqual(event, "diagram")
        self.file.write_bytes(b"<mxfile>")
        self.assertEqual(next(stream)[0], "invalid")
        tmp = self.file.with_suffix(".tmp")
        tmp.write_bytes(self.example.replace(b"Redis", b"Cache"))
        tmp.replace(self.file)
        event, second = next(stream)
        self.assertEqual(event, "diagram")
        self.assertNotEqual(first["version"], second["version"])
        self.assertIn("Cache", second["xml"])

    def test_missing_then_restored(self):
        stream = relay.events(self.file)
        self.addCleanup(stream.close)
        first = next(stream)[1]
        self.file.unlink()
        self.assertEqual(next(stream)[0], "invalid")
        self.file.write_bytes(self.example)
        self.assertEqual(next(stream)[1]["version"], first["version"])

    def test_unchanged_file_only_sends_heartbeat(self):
        with patch.object(relay, "HEARTBEAT_SECONDS", 0):
            stream = relay.events(self.file)
            self.assertEqual(next(stream)[0], "diagram")
            self.assertEqual(next(stream)[0], "ping")
            self.assertEqual(next(stream)[0], "ping")

    def test_raw_model(self):
        self.file.write_text("<mxGraphModel><root/></mxGraphModel>", encoding="utf-8")
        self.assertEqual(relay.read_snapshot(self.file)["name"], "design.drawio")

    def test_invalid_inputs(self):
        for raw in [b"<other/>", b"<mxfile/>", b"<mxfile><diagram/></mxfile>",
                    b"<!DOCTYPE x><mxGraphModel><root/></mxGraphModel>", b"\xff", b"<mxfile>"]:
            with self.subTest(raw=raw):
                self.file.write_bytes(raw)
                with self.assertRaises((ValueError, ET.ParseError)):
                    relay.read_snapshot(self.file)

    def test_size_limit(self):
        with patch.object(relay, "MAX_BYTES", 100):
            with self.assertRaises(ValueError):
                relay.read_snapshot(self.file)

    def test_example_connected_correctly(self):
        cells = ET.fromstring(self.example).findall(".//mxCell")
        ids = {c.get("id") for c in cells}
        self.assertEqual(len(ids), len(cells))
        links = [(c.get("source"), c.get("target")) for c in cells if c.get("edge")]
        self.assertEqual(len(links), len(set(links)))
        for source, target in links:
            self.assertIn(source, ids)
            self.assertIn(target, ids)
        for worker in ("w1", "w2", "w3"):
            self.assertIn(("lb", worker), links)
            self.assertNotIn(("auth", worker), links)
            for db in ("redis", "pg"):
                self.assertIn((worker, db), links)

    def test_plugin_includes_viewer(self):
        catalog = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
        entry = catalog["plugins"][0]
        self.assertEqual(ROOT / entry["source"]["path"], PLUGIN)
        self.assertEqual(json.loads((PLUGIN / "plugin.json").read_text())["name"], entry["name"])
        self.assertTrue((relay.ASSETS.parent / "SKILL.md").is_file())
        self.assertTrue((relay.ASSETS / "viewer.html").is_file())


if __name__ == "__main__":
    unittest.main()
