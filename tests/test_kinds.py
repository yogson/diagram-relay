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
import edits  # noqa: E402
EMPTY = ('<mxfile><diagram id="p" name="Page"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
         "</root></mxGraphModel></diagram></mxfile>")


class KindTests(unittest.TestCase):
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

    def ops(self, *operations, code=0):
        return self.cli("apply", data={"page": "p", "operations": operations}, code=code)

    def cell(self, cell_id):
        return next(cell for cell in ET.parse(self.file).getroot().iter("mxCell") if cell.get("id") == cell_id)

    def node(self, cell_id):
        found = self.cli("inspect", "--geometry", "--style")
        return next(node for node in found["nodes"] if node["id"] == cell_id)

    def editor_edit(self, change):
        """Change the file the way the editor's autosave does."""
        root = ET.parse(self.file).getroot()
        change({cell.get("id"): cell for cell in root.iter("mxCell")})
        data = ET.tostring(root, encoding="utf-8")
        revision = self.cli("inspect")["revision"]
        edits.replace_diagram(self.file.resolve(), data, revision, autosave=True)

    def build_chain(self):
        self.ops({"op": "add_node", "id": "client", "label": "Client"},
                 {"op": "add_node", "id": "lb", "label": "Load Balancer"},
                 {"op": "add_node", "id": "api", "label": "API"},
                 {"op": "add_node", "id": "auth", "label": "Auth"},
                 {"op": "connect", "from": "client", "to": "lb", "id": "e1"},
                 {"op": "connect", "from": "lb", "to": "api", "id": "e2"},
                 {"op": "connect", "from": "lb", "to": "auth", "id": "e3"},
                 {"op": "layout"})

    def test_layout_keeps_what_the_user_moved_and_reconnected_in_the_editor(self):
        self.build_chain()

        def change(cells):
            cells["auth"].find("mxGeometry").set("x", "40")
            cells["auth"].find("mxGeometry").set("y", "400")
            style = "".join(part + ";" for part in cells["e3"].get("style").split(";")
                            if part and not part.startswith(("exit", "entry")))
            cells["e3"].set("style", style + "exitX=0.5;exitY=1;entryX=0;entryY=0.5;")
        self.editor_edit(change)
        result = self.ops({"op": "add_node", "id": "db", "label": "DB"},
                          {"op": "connect", "from": "api", "to": "db", "id": "e4"},
                          {"op": "layout"})
        self.assertEqual(result["changes"][-1]["kept"], ["auth", "e3"])
        self.assertEqual(self.node("auth")["bounds"][:2], [40, 400])
        style = self.cell("e3").get("style")
        self.assertIn("exitX=0.5;exitY=1;entryX=0;entryY=0.5;", style)
        # The rest is arranged as before: the new node lands after the API.
        self.assertGreater(self.node("db")["bounds"][0], self.node("api")["bounds"][0])
        # The next turn keeps them too, though the agent has written the file since.
        result = self.ops({"op": "set_label", "id": "api", "label": "REST API"}, {"op": "layout"})
        self.assertEqual(self.node("auth")["bounds"][:2], [40, 400])
        self.assertIn("exitX=0.5;exitY=1;entryX=0;entryY=0.5;", self.cell("e3").get("style"))

    def test_a_connection_to_a_kept_node_is_left_to_draw_io(self):
        self.build_chain()
        self.editor_edit(lambda cells: cells["auth"].find("mxGeometry").set("y", "500"))
        self.ops({"op": "add_node", "id": "db", "label": "DB"},
                 {"op": "connect", "from": "api", "to": "db"}, {"op": "layout"})
        e3 = self.cell("e3")
        self.assertNotIn("exitX", e3.get("style"))
        self.assertNotIn("entryX", e3.get("style"))
        self.assertIsNone(e3.find("mxGeometry/Array"))

    def test_layout_reset_arranges_the_user_edits_too(self):
        self.build_chain()
        placed = self.node("auth")["bounds"][:2]
        self.editor_edit(lambda cells: cells["auth"].find("mxGeometry").set("x", "900"))
        result = self.ops({"op": "layout", "reset": True})
        self.assertNotIn("kept", result["changes"][-1])
        self.assertEqual(self.node("auth")["bounds"][:2], placed)
        # After a reset the agent arranges it again, until the user moves it next.
        self.ops({"op": "move_node", "id": "auth", "placement": {"x": 900, "y": 900}}, {"op": "layout"})
        self.assertEqual(self.node("auth")["bounds"][:2], placed)

    def test_agent_moves_are_not_mistaken_for_user_edits(self):
        self.build_chain()
        self.ops({"op": "move_node", "id": "auth", "placement": {"x": 700, "y": 700}})
        result = self.ops({"op": "layout"})
        self.assertNotIn("kept", result["changes"][-1] if result["changes"] else {})
        self.assertNotEqual(self.node("auth")["bounds"][:2], [700, 700])

    def test_c4_elements_say_what_they_are(self):
        self.ops({"op": "add_node", "id": "user", "kind": "person", "label": "Customer", "description": "Buys books"},
                 {"op": "add_node", "id": "api", "kind": "container", "label": "API", "technology": "Kotlin, Ktor",
                  "description": "Serves the storefront & the back office"},
                 {"op": "add_node", "id": "shop", "kind": "system", "label": "Bookly"},
                 {"op": "add_node", "id": "db", "kind": "database", "label": "Orders", "technology": "PostgreSQL"},
                 {"op": "connect", "from": "user", "to": "api", "id": "uses", "label": "Orders books",
                  "technology": "HTTPS"})
        self.assertEqual(self.node("user")["label"], "Customer\n[Person]\nBuys books")
        self.assertEqual(self.node("api")["label"],
                         "API\n[Container: Kotlin, Ktor]\nServes the storefront & the back office")
        self.assertEqual(self.cell("api").get("value"),
                         '<b>API</b><br>[Container: Kotlin, Ktor]<br><font style="font-size: 11px">'
                         "Serves the storefront &amp; the back office</font>")
        self.assertEqual(self.node("shop")["label"], "Bookly\n[Software System]")
        self.assertEqual(self.node("db")["label"], "Orders\n[PostgreSQL]")
        self.assertEqual(self.cli("inspect")["edges"][0]["label"], "Orders books\n[HTTPS]")
        # A dark fill takes white text, once; a kind's own settings win over the defaults.
        style = self.cell("api").get("style")
        self.assertEqual(style.count("fontColor="), 1)
        self.assertIn("fontColor=#FFFFFF;", style)
        self.assertIn("shape=mxgraph.c4.person2;", self.cell("user").get("style"))
        # A one-line label renames; what the element is and does stays, and so does a protocol.
        self.ops({"op": "set_label", "id": "api", "label": "Public API"},
                 {"op": "set_edge", "id": "uses", "label": "Buys books"})
        self.assertEqual(self.node("api")["label"],
                         "Public API\n[Container: Kotlin, Ktor]\nServes the storefront & the back office")
        self.assertEqual(self.cli("inspect")["edges"][0]["label"], "Buys books\n[HTTPS]")
        # All lines replace all lines, and keep their formatting.
        self.ops({"op": "set_label", "id": "api", "label": "Public API\n[Container: Kotlin]\nServes everyone"})
        self.assertTrue(self.cell("api").get("value").startswith("<b>Public API</b><br>[Container: Kotlin]<br><font"))

    def test_plain_nodes_stay_plain(self):
        self.ops({"op": "add_node", "id": "a", "label": "Plain <node>"})
        self.assertEqual(self.cell("a").get("value"), "Plain &lt;node&gt;")
        style = self.cell("a").get("style")
        self.assertEqual(style, "rounded=1;fillColor=#DBEAFE;strokeColor=#2563EB;html=1;whiteSpace=wrap;"
                                "fontColor=#172033;fontSize=14;strokeWidth=1.5;")

    def test_flow_and_state_kinds(self):
        self.ops({"op": "add_node", "id": "s", "kind": "initial", "label": ""},
                 {"op": "add_node", "id": "d", "kind": "decision", "label": "Spam?"},
                 {"op": "add_node", "id": "e", "kind": "final", "label": ""},
                 {"op": "add_node", "id": "t", "kind": "title", "label": "Ticket states"},
                 {"op": "add_node", "id": "n", "kind": "note", "label": "Blue: ours\nGray: external"},
                 {"op": "connect", "from": "s", "to": "d"}, {"op": "connect", "from": "d", "to": "e", "label": "no"},
                 {"op": "layout", "direction": "down"})
        self.assertIn("rhombus;", self.cell("d").get("style"))
        self.assertIn("shape=endState;", self.cell("e").get("style"))
        self.assertEqual(self.cell("t").get("style").count("fontSize="), 1)
        self.assertIn("fontSize=20;", self.cell("t").get("style"))
        self.assertTrue(self.cli("check")["clean"])
        error = self.ops({"op": "add_node", "id": "x", "kind": "actor", "label": "X"}, code=2)
        self.assertIn("person", error["kinds"])

    def test_free_text_takes_the_room_it_needs(self):
        legend = "Legend\n" + "\n".join(f"Colour {number} = something worth a longer explanation" for number in range(6))
        self.ops({"op": "add_node", "id": "note", "kind": "note", "label": legend},
                 {"op": "add_node", "id": "short", "kind": "note", "label": "ok"},
                 {"op": "add_node", "id": "title", "kind": "title", "label": "Bookly: System Context"})
        self.assertGreater(self.node("note")["bounds"][3], 7 * 14 * 1.3)
        self.assertGreater(self.node("note")["bounds"][2], 300)
        self.assertLess(self.node("short")["bounds"][3], 60)
        self.assertLess(self.node("title")["bounds"][2], 400)

    def test_the_diagram_goes_under_its_title(self):
        self.ops({"op": "add_node", "id": "title", "kind": "title", "label": "Checkout", "placement": {"x": 40, "y": 20}},
                 {"op": "add_node", "id": "a", "label": "A"}, {"op": "add_node", "id": "b", "label": "B"},
                 {"op": "connect", "from": "a", "to": "b"}, {"op": "layout"})
        title, a = self.node("title")["bounds"], self.node("a")["bounds"]
        self.assertEqual(title[:2], [40.0, 20.0])
        self.assertEqual(a[0], 40.0)
        self.assertGreaterEqual(a[1], title[1] + title[3] + 32)
        self.assertEqual(self.ops({"op": "layout"})["changes"], [])

    def test_set_kind_drops_what_the_old_kind_brought(self):
        self.ops({"op": "add_node", "id": "a", "kind": "system", "label": "A"})
        self.ops({"op": "set_kind", "id": "a", "kind": "service"})
        self.assertNotIn("fontColor=#FFFFFF", self.cell("a").get("style"))
        self.ops({"op": "set_kind", "id": "a", "kind": "external"})
        self.assertEqual(self.cell("a").get("style").count("fontColor="), 1)

    def test_tables_for_entities_and_classes(self):
        result = self.ops({"op": "add_table", "id": "users", "title": "users",
                           "rows": ["PK id bigint", "email varchar(255) <unique>"]},
                          {"op": "add_table", "id": "notifier", "title": "«abstract» Notifier",
                           "rows": ["# channel: String", "---", "+ notify(ticket: Ticket)"]})
        self.assertEqual([change["op"] for change in result["changes"]], ["add_table", "add_table"])
        self.assertEqual(self.node("users")["label"], "users\nPK id bigint\nemail varchar(255) <unique>")
        self.assertEqual(self.node("notifier")["label"], "«abstract» Notifier\n# channel: String\n+ notify(ticket: Ticket)")
        self.assertEqual(self.cell("notifier").get("value").count("<hr"), 2)
        before = self.node("users")["bounds"]
        self.ops({"op": "set_rows", "id": "users",
                  "rows": ["PK id bigint", "email varchar(255)", "name varchar(120)", "created_at timestamp"]})
        after = self.node("users")
        self.assertEqual(after["label"].splitlines()[0], "users")
        self.assertEqual(len(after["label"].splitlines()), 5)
        self.assertGreater(after["bounds"][3], before[3])
        self.ops({"op": "set_rows", "id": "users", "title": "accounts", "rows": ["PK id bigint"]})
        self.assertEqual(self.node("users")["label"], "accounts\nPK id bigint")
        self.ops({"op": "add_node", "id": "plain", "label": "Plain"})
        self.assertIn("not a table", self.ops({"op": "set_rows", "id": "plain", "rows": []}, code=2)["message"])
        self.assertIn("rows", self.ops({"op": "add_table", "id": "t", "title": "T", "rows": "a"}, code=2)["message"])

    def test_relations_draw_line_ends(self):
        self.ops({"op": "add_table", "id": "a", "title": "A", "rows": ["x"]},
                 {"op": "add_table", "id": "b", "title": "B", "rows": ["y"]},
                 {"op": "connect", "from": "a", "to": "b", "id": "e", "relation": "one-to-many"})
        style = self.cell("e").get("style")
        self.assertIn("startArrow=ERmandOne;", style)
        self.assertIn("endArrow=ERzeroToMany;", style)
        self.assertEqual(style.count("endArrow="), 1)
        self.ops({"op": "set_edge", "id": "e", "relation": "implements"})
        style = self.cell("e").get("style")
        self.assertNotIn("startArrow", style)
        for part in ("endArrow=block;", "endFill=0;", "dashed=1;"):
            self.assertIn(part, style)
        self.ops({"op": "set_edge", "id": "e", "relation": "composition"})
        style = self.cell("e").get("style")
        for part in ("startArrow=diamondThin;", "startFill=1;", "endArrow=none;"):
            self.assertIn(part, style)
        self.assertNotIn("dashed", style)  # The dashes belonged to the relation before
        self.ops({"op": "connect", "from": "a", "to": "b", "id": "async", "relation": "association", "dashed": True})
        self.assertIn("dashed=1;", self.cell("async").get("style"))
        self.assertEqual(self.ops({"op": "set_edge", "id": "e", "relation": "composition"})["changes"], [])
        error = self.ops({"op": "set_edge", "id": "e", "relation": "extends"}, code=2)
        self.assertIn("inherits", error["relations"])
        self.assertIn("relation", self.ops({"op": "connect", "from": "a", "to": "b", "relation": "x"}, code=2)["message"])


if __name__ == "__main__":
    unittest.main()
