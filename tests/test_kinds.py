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

    def boxes(self, page="p"):
        found = self.cli("inspect", "--geometry", "--page", page)
        return {node["id"]: node["bounds"] for node in found["nodes"] if node.get("bounds")}

    def editor_root(self, change):
        root = ET.parse(self.file).getroot()
        change(root)
        revision = self.cli("inspect")["revision"]
        edits.replace_diagram(self.file.resolve(), ET.tostring(root, encoding="utf-8"), revision, autosave=True)

    def test_edits_on_a_page_the_agent_did_not_touch_are_remembered(self):
        self.build_chain()
        self.ops({"op": "add_page", "id": "q", "name": "Q"},
                 {"op": "add_node", "id": "x", "label": "X", "page": "q"},
                 {"op": "add_node", "id": "y", "label": "Y", "page": "q"},
                 {"op": "connect", "from": "x", "to": "y", "page": "q"}, {"op": "layout", "page": "q"})
        self.editor_edit(lambda cells: cells["y"].find("mxGeometry").set("y", "600"))
        self.ops({"op": "set_label", "id": "api", "label": "REST API"})  # On page p only.
        result = self.cli("apply", data={"page": "q", "operations": [{"op": "layout"}]})
        self.assertEqual(self.boxes("q")["y"][1], 600)
        self.assertEqual(result["changes"][-1]["kept"], ["y"])

    def test_on_a_page_the_user_arranged_layout_places_only_new_nodes(self):
        self.build_chain()
        client = self.boxes()["client"]

        def change(cells):
            cells["auth"].find("mxGeometry").set("x", f"{client[0]:g}")
            cells["auth"].find("mxGeometry").set("y", f"{client[1] + 200:g}")
            cells["e2"].set("style", cells["e2"].get("style") + "rounded=0;")
            array = ET.SubElement(cells["e2"].find("mxGeometry"), "Array", attrib={"as": "points"})
            ET.SubElement(array, "mxPoint", x="300", y="500")
        self.editor_edit(change)
        before = self.boxes()
        e2 = ET.tostring(self.cell("e2"))
        result = self.ops({"op": "add_node", "id": "db", "label": "DB"},
                          {"op": "add_node", "id": "cdn", "label": "CDN"},
                          {"op": "connect", "from": "api", "to": "db"},
                          {"op": "connect", "from": "cdn", "to": "client"}, {"op": "layout"})
        self.assertEqual(result["changes"][-1]["arranged"], "new nodes only")
        self.assertEqual(result["changes"][-1]["kept"], ["auth", "e2"])
        after = self.boxes()
        for key, box in before.items():
            self.assertEqual(after[key], box, key)
        self.assertEqual(ET.tostring(self.cell("e2")), e2)
        api, db, cdn = after["api"], after["db"], after["cdn"]
        self.assertGreater(db[0], api[0] + api[2])  # After the node that feeds it,
        self.assertLess(cdn[0] + cdn[2], client[0] + 1)  # before the node it feeds.
        for key, box in after.items():
            for other, around in after.items():
                if key < other:
                    apart = (box[0] >= around[0] + around[2] or around[0] >= box[0] + box[2]
                             or box[1] >= around[1] + around[3] or around[1] >= box[1] + box[3])
                    self.assertTrue(apart, (key, other))
        # With reset the whole page is arranged again and the marks are gone.
        result = self.ops({"op": "layout", "reset": True})
        self.assertNotIn("kept", result["changes"][-1])
        self.assertEqual(edits.registry.user_cells(self.file.resolve()), {})

    def test_a_page_removed_and_added_again_starts_over(self):
        self.build_chain()
        self.ops({"op": "add_page", "id": "q", "name": "Q"}, {"op": "add_node", "id": "x", "label": "X", "page": "q"})
        self.editor_edit(lambda cells: cells["x"].find("mxGeometry").set("y", "600"))
        self.ops({"op": "set_label", "id": "api", "label": "REST API"})
        self.assertIn("x", edits.registry.user_cells(self.file.resolve()).get("q", set()))
        revision = self.cli("inspect")["revision"]
        self.cli("apply", data={"revision": revision, "operations": [
            {"op": "remove_page", "id": "q"}, {"op": "add_page", "id": "q", "name": "Q"},
            {"op": "add_node", "id": "x", "label": "X", "page": "q"}]})
        self.assertNotIn("q", edits.registry.user_cells(self.file.resolve()))

    def test_without_the_agent_record_no_marks_are_used(self):
        self.build_chain()
        self.editor_edit(lambda cells: cells["auth"].find("mxGeometry").set("y", "700"))
        self.ops({"op": "set_label", "id": "api", "label": "REST API"})
        edits.registry.forget_agent_write(self.file.resolve())
        self.assertEqual(edits.registry.user_cells(self.file.resolve()), {})

    def test_a_group_the_user_resized_keeps_its_size(self):
        self.build_chain()
        self.ops({"op": "add_group", "id": "g", "label": "API", "children": ["api"]}, {"op": "layout"})
        self.editor_edit(lambda cells: cells["g"].find("mxGeometry").set("width", "500"))
        self.ops({"op": "add_node", "id": "db", "label": "DB"},
                 {"op": "connect", "from": "lb", "to": "db"}, {"op": "layout"})
        self.assertEqual(self.boxes()["g"][2], 500)

    def test_a_node_in_a_box_drawn_around_it_stays_inside(self):
        self.build_chain()
        api = self.boxes()["api"]

        def change(root):
            layer = root.find(".//mxCell[@id='1']")
            parent = root.find(".//root")
            box = ET.Element("mxCell", id="zone", vertex="1", parent="1", value="", style="rounded=0;fillColor=none;")
            ET.SubElement(box, "mxGeometry", x=f"{api[0] - 20:g}", y=f"{api[1] - 20:g}",
                          width=f"{api[2] + 40:g}", height=f"{api[3] + 40:g}", attrib={"as": "geometry"})
            parent.insert(list(parent).index(layer) + 1, box)
        self.editor_root(change)
        self.ops({"op": "set_label", "id": "lb", "label": "LB"})
        edits.registry.keep_user_cells(self.file.resolve(), {})  # As if the agent had drawn the box.
        self.editor_edit(lambda cells: cells["api"].find("mxGeometry").set("x", f"{api[0] - 10:g}"))
        self.ops({"op": "add_node", "id": "cdn", "label": "CDN"},
                 {"op": "connect", "from": "cdn", "to": "client"}, {"op": "layout"})
        boxes = self.boxes()
        zone, api = boxes["zone"], boxes["api"]
        self.assertTrue(zone[0] <= api[0] and api[0] + api[2] <= zone[0] + zone[2]
                        and zone[1] <= api[1] and api[1] + api[3] <= zone[1] + zone[3], (zone, api))

    def test_reset_in_a_group_keeps_the_user_edits_outside_it(self):
        self.build_chain()
        self.ops({"op": "add_group", "id": "g", "label": "API", "children": ["api"]}, {"op": "layout"})
        self.editor_edit(lambda cells: (cells["auth"].find("mxGeometry").set("y", "700"),
                                        cells["api"].find("mxGeometry").set("x", "200")))
        result = self.ops({"op": "layout", "group": "g", "reset": True})
        self.assertEqual(result["changes"][-1]["nodes"], 1)
        self.ops({"op": "layout"})
        self.assertEqual(self.boxes()["auth"][1], 700)

    def test_a_failed_record_of_the_agent_write_leaves_none(self):
        self.build_chain()
        record = edits.registry.history_dir(self.file.resolve()) / "agent-write.xml"
        self.assertTrue(record.exists())
        with mock.patch.object(edits.registry.os, "replace", side_effect=OSError("disk full")):
            edits.registry.keep_agent_write(self.file.resolve(), b"<mxfile/>")
        self.assertFalse(record.exists())

    def test_an_id_removed_and_added_again_is_the_agents(self):
        self.build_chain()
        self.editor_edit(lambda cells: cells["e3"].set("source", "client"))
        self.ops({"op": "remove", "id": "e3"}, {"op": "connect", "from": "lb", "to": "auth", "id": "e3"})
        self.assertNotIn("e3", edits.registry.user_cells(self.file.resolve()).get("p", set()))

    def test_a_whole_file_from_the_agent_clears_the_user_marks(self):
        self.build_chain()
        self.editor_edit(lambda cells: cells["auth"].find("mxGeometry").set("y", "700"))
        self.ops({"op": "set_label", "id": "api", "label": "REST API"})
        data = self.file.read_bytes()
        revision = self.cli("inspect")["revision"]
        proc = subprocess.run([sys.executable, str(ROOT / "relay.py"), "replace", str(self.file), "--revision", revision],
                              input=data.replace(b"REST API", b"Public API"), capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = self.ops({"op": "layout"})
        self.assertNotIn("kept", result["changes"][-1])

    def test_a_page_drawn_in_the_editor_is_the_users(self):
        self.build_chain()

        def change(root):
            page = ET.SubElement(root, "diagram", id="hand", name="Hand")
            model = ET.SubElement(page, "mxGraphModel")
            cells = ET.SubElement(model, "root")
            ET.SubElement(cells, "mxCell", id="0")
            ET.SubElement(cells, "mxCell", id="1", parent="0")
            for key, x in (("a", 500), ("b", 40)):
                cell = ET.SubElement(cells, "mxCell", id=key, value=key.upper(), vertex="1", parent="1", style="rounded=1;")
                ET.SubElement(cell, "mxGeometry", x=str(x), y="300", width="120", height="60", attrib={"as": "geometry"})
            edge = ET.SubElement(cells, "mxCell", id="ab", edge="1", parent="1", source="a", target="b", style="")
            ET.SubElement(edge, "mxGeometry", relative="1", attrib={"as": "geometry"})
        self.editor_root(change)
        result = self.cli("apply", data={"page": "hand", "operations": [{"op": "layout"}]})
        self.assertEqual(self.boxes("hand")["a"][:2], [500, 300])
        self.assertEqual(self.boxes("hand")["b"][:2], [40, 300])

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
