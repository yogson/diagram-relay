import hashlib
import json
import os
import shutil
import urllib.error
import urllib.request
import signal
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/diagram-relay"
sys.path.insert(0, str(PLUGIN / "skills/live-diagram/scripts"))
import registry
import relay


def isolated_home(test):
    """Keep the list of recent diagrams out of the user's home directory."""
    home = tempfile.TemporaryDirectory()
    test.addCleanup(home.cleanup)
    env = patch.dict(os.environ, {"DIAGRAM_RELAY_HOME": home.name})
    env.start()
    test.addCleanup(env.stop)


class DiagramTests(unittest.TestCase):
    def setUp(self):
        isolated_home(self)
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
        with patch.dict(os.environ, {"DIAGRAM_RELAY_HEARTBEAT": "0"}):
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



class RelayProcess:
    """Run relay.py as the agent does, against this test's file."""

    def run_relay(self, *args, **kwargs):
        return subprocess.run([sys.executable, str(ROOT / "relay.py"), *args], text=True,
                              capture_output=True, timeout=20, **kwargs)

    def start(self):
        proc = subprocess.Popen([sys.executable, str(ROOT / "relay.py"), str(self.file)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        url = proc.stdout.readline().strip()
        self.assertTrue(url.startswith("http://127.0.0.1:"), proc.stderr.read() if not url else url)
        return proc, url

    def stop(self, proc):
        proc.terminate()
        proc.wait(10)


class ResumeTests(RelayProcess, unittest.TestCase):
    def setUp(self):
        isolated_home(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = (Path(directory.name) / "design.drawio").resolve()
        self.file.write_bytes((ROOT / "examples/service.drawio").read_bytes())

    def test_second_start_attaches_and_restart_reuses_the_port(self):
        first, url = self.start()
        self.assertEqual(registry.live_url(self.file, int(url.rsplit(":", 1)[1].strip("/"))), url)
        attached = self.run_relay(str(self.file))
        self.assertEqual(attached.returncode, 0, attached.stderr)
        self.assertEqual(attached.stdout.splitlines()[0], url)
        self.assertIn("Attached", attached.stdout)
        self.stop(first)
        _, again = self.start()
        self.assertEqual(again, url)

    def test_explicit_port_zero_still_selects_a_new_port(self):
        first, url = self.start()
        self.stop(first)
        proc = subprocess.Popen([sys.executable, str(ROOT / "relay.py"), str(self.file), "--port", "0"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        self.assertTrue(proc.stdout.readline().startswith("http://127.0.0.1:"))

    def test_recent_lists_existing_diagrams_with_their_relay(self):
        proc, url = self.start()
        gone = self.file.with_name("gone.drawio")
        registry.remember(gone, port=1)
        listed = json.loads(self.run_relay("recent").stdout)["diagrams"]
        self.assertEqual([item["path"] for item in listed], [str(self.file)])
        self.assertEqual(listed[0]["relay"], url)
        self.assertEqual(listed[0]["pages"], ["Архитектура сервиса"])
        self.stop(proc)
        listed = json.loads(self.run_relay("recent").stdout)["diagrams"]
        self.assertIsNone(listed[0]["relay"])

    def test_edits_report_a_stopped_relay(self):
        def edit():
            request = {"page": "service-architecture", "operations": [{"op": "set_label", "id": "lb", "label": "Load balancer"}]}
            proc = self.run_relay("apply", str(self.file), input=json.dumps(request))
            self.assertEqual(proc.returncode, 0, proc.stdout)
            return json.loads(proc.stdout)

        self.assertNotIn("relay", edit())
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            free = probe.getsockname()[1]
        registry.remember(self.file, port=free)
        self.assertEqual(edit()["relay"], "stopped")
        proc, _ = self.start()
        self.assertNotIn("relay", edit())
        self.stop(proc)

    def test_status_names_the_served_file_only(self):
        other = self.file.with_name("other.drawio")
        other.write_bytes(self.file.read_bytes())
        proc, url = self.start()
        number = int(url.rsplit(":", 1)[1].strip("/"))
        self.assertEqual(registry.live_url(self.file, number), url)
        self.assertIsNone(registry.live_url(other, number))
        self.stop(proc)


    def test_explicit_port_zero_starts_a_second_relay_beside_a_running_one(self):
        _, url = self.start()
        proc = subprocess.Popen([sys.executable, str(ROOT / "relay.py"), str(self.file), "--port", "0"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        fresh = proc.stdout.readline().strip()
        self.assertTrue(fresh.startswith("http://127.0.0.1:"))
        self.assertNotEqual(fresh, url)
        self.assertNotIn("Attached", proc.stdout.readline())

    def test_a_relay_stopped_on_purpose_is_not_reported(self):
        def edit():
            request = {"page": "service-architecture",
                       "operations": [{"op": "set_label", "id": "lb", "label": "LB"}]}
            proc = self.run_relay("apply", str(self.file), input=json.dumps(request))
            self.assertEqual(proc.returncode, 0, proc.stdout)
            return json.loads(proc.stdout)

        proc, _ = self.start()
        proc.send_signal(signal.SIGINT)
        proc.wait(10)
        self.assertTrue(registry.entry(self.file)["closed"])
        self.assertNotIn("relay", edit())
        # A relay that dies without Ctrl+C, for example with its session, is still reported.
        proc, _ = self.start()
        self.assertFalse(registry.entry(self.file)["closed"])
        self.stop(proc)
        self.assertEqual(edit()["relay"], "stopped")

    def test_malformed_recent_list_never_breaks_edits_or_listing(self):
        home = registry.home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "recent.json").write_text(json.dumps({"diagrams": {
            "/elsewhere/a.drawio": {"seen": "x"}, str(self.file): {"seen": None, "port": "p"},
            "/elsewhere/b.drawio": [1]}}), encoding="utf-8")
        request = {"page": "service-architecture", "operations": [{"op": "set_label", "id": "lb", "label": "LB"}]}
        proc = self.run_relay("apply", str(self.file), input=json.dumps(request))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("revision", json.loads(proc.stdout))
        listed = self.run_relay("recent")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual([item["path"] for item in json.loads(listed.stdout)["diagrams"]], [str(self.file)])

    def test_remembered_port_is_bound_exclusively_on_windows(self):
        self.assertEqual(relay.Server.allow_reuse_address, os.name != "nt")



class PluginUpdateTests(RelayProcess, unittest.TestCase):
    def setUp(self):
        isolated_home(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.file = (self.root / "design.drawio").resolve()
        self.file.write_bytes((ROOT / "examples/service.drawio").read_bytes())

    def test_relay_keeps_saving_after_its_plugin_folder_is_removed(self):
        # Codex deletes the previous plugin version when it updates the plugin during a session.
        scripts = self.root / "plugin"
        shutil.copytree(relay.ASSETS, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        proc = subprocess.Popen([sys.executable, str(scripts / "relay.py"), str(self.file), "--port", "0"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        url = proc.stdout.readline().strip()
        self.assertTrue(url.startswith("http://127.0.0.1:"), proc.stderr.read() if not url else url)
        shutil.rmtree(scripts)
        authority = url[len("http://"):].rstrip("/")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=10) as page:
            self.assertIn(b"Diagram Relay", page.read())
        original = self.file.read_bytes()
        changed = original.replace("Воркер 2".encode(), b"Worker B")
        self.assertNotEqual(changed, original)
        request = urllib.request.Request(url + "save", data=changed, method="POST", headers={
            "Host": authority, "Origin": "http://" + authority, "Content-Type": "application/xml",
            "If-Match": '"%s"' % hashlib.sha256(original).hexdigest()})
        with opener.open(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(self.file.read_bytes(), changed)


    def test_editor_saves_in_a_burst_keep_one_earlier_version(self):
        _, url = self.start()
        authority = url[len("http://"):].rstrip("/")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        original = self.file.read_bytes()
        current = original
        for label in (b"Worker B", b"Worker C", b"Worker D"):
            changed = original.replace("Воркер 2".encode(), label)
            request = urllib.request.Request(url + "save", data=changed, method="POST", headers={
                "Host": authority, "Origin": "http://" + authority, "Content-Type": "application/xml",
                "If-Match": '"%s"' % hashlib.sha256(current).hexdigest()})
            with opener.open(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
            current = changed
        kept = registry.versions(self.file)
        self.assertEqual([revision for revision, _, _ in kept], [hashlib.sha256(original).hexdigest()])

    def test_status_reports_the_relay_process(self):
        proc, url = self.start()
        data = registry.status(int(url.rsplit(":", 1)[1].strip("/")))
        self.assertEqual(data, {"path": str(self.file), "pid": proc.pid, "viewers": 0,
                                "home": str(registry.home())})

    def test_stop_ends_the_relay_of_this_file_only(self):
        other = self.file.with_name("other.drawio")
        other.write_bytes(self.file.read_bytes())
        proc, url = self.start()
        number = int(url.rsplit(":", 1)[1].strip("/"))
        # A stale record that points another file at this port must not stop this relay.
        registry.remember(other.resolve(), port=number)
        result = self.run_relay("stop", str(other))
        self.assertEqual(json.loads(result.stdout), {"stopped": False, "status": "not_running"})
        self.assertIsNone(proc.poll())
        result = self.run_relay("stop", str(self.file))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {"stopped": True, "port": number, "pids": [proc.pid]})
        proc.wait(10)
        self.assertIsNone(registry.live_url(self.file, number))
        self.assertTrue(registry.entry(self.file)["closed"])
        self.assertEqual(json.loads(self.run_relay("stop", str(self.file)).stdout)["status"], "not_running")

    @unittest.skipIf(os.name == "nt" or not shutil.which("lsof"), "needs lsof")
    def test_stop_finds_an_old_relay_without_a_pid_by_its_port(self):
        # Relays before 0.8.1 answer /status without their PID.
        old = self.file.parent / "old" / "relay.py"
        old.parent.mkdir()
        old.write_text(
            "import json, sys\n"
            "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
            "class H(BaseHTTPRequestHandler):\n"
            "    def do_GET(self):\n"
            "        body = json.dumps({'path': sys.argv[1]}).encode()\n"
            "        self.send_response(200); self.send_header('Content-Length', str(len(body)))\n"
            "        self.end_headers(); self.wfile.write(body)\n"
            "    def log_message(self, *args): pass\n"
            "server = HTTPServer(('127.0.0.1', 0), H)\n"
            "print(server.server_port, flush=True)\n"
            "server.serve_forever()\n", encoding="utf-8")
        proc = subprocess.Popen([sys.executable, str(old), str(self.file)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        number = int(proc.stdout.readline())
        registry.remember(self.file, port=number)
        result = self.run_relay("stop", str(self.file))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["pids"], [proc.pid])
        proc.wait(10)



class SnapshotTests(RelayProcess, unittest.TestCase):
    PNG = b"\x89PNG\r\n\x1a\n" + b"picture"

    def setUp(self):
        isolated_home(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = (Path(directory.name) / "design.drawio").resolve()
        self.file.write_bytes((ROOT / "examples/service.drawio").read_bytes())
        self.out = Path(directory.name) / "page.png"

    def tab(self, url, answer):
        """An editor tab: reads the event stream and answers each request for a picture."""
        import base64

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        stream = opener.open(url + "events", timeout=10)
        self.addCleanup(stream.close)
        self.requests = []

        def serve():
            try:
                for line in stream:
                    if line.startswith(b"event: snapshot"):
                        request = json.loads(stream.readline()[len(b"data: "):])
                        self.requests.append(request)
                        body, kind = answer(request)
                        if kind == "text/plain":
                            body = b"data:image/png;base64," + base64.b64encode(body)
                        post = urllib.request.Request(f"{url}snapshot/{request['id']}", data=body, method="POST",
                                                      headers={"Content-Type": kind, "Origin": url.rstrip("/")})
                        opener.open(post, timeout=10).close()
            except (OSError, ValueError):
                pass
        threading.Thread(target=serve, daemon=True).start()
        deadline = time.monotonic() + 5
        while registry.status(int(url.rsplit(":", 1)[1].strip("/")))["viewers"] == 0:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def test_snapshot_saves_the_picture_an_open_tab_draws(self):
        _, url = self.start()
        self.tab(url, lambda request: (self.PNG, "text/plain"))
        result = self.run_relay("snapshot", str(self.file), "--page", "service-architecture", "--out", str(self.out))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {"path": str(self.out.resolve()), "page": "service-architecture",
                                                     "bytes": len(self.PNG)})
        self.assertEqual(self.out.read_bytes(), self.PNG)
        self.assertEqual(self.requests[0]["page"], "service-architecture")
        # Without --page the tab draws the page it shows, and the file goes to the temporary folder.
        result = self.run_relay("snapshot", str(self.file))
        saved = Path(json.loads(result.stdout)["path"])
        self.addCleanup(saved.unlink, missing_ok=True)
        self.assertEqual(saved.read_bytes(), self.PNG)
        self.assertIsNone(self.requests[1]["page"])

    def test_snapshot_reports_why_there_is_no_picture(self):
        result = self.run_relay("snapshot", str(self.file))
        self.assertEqual((result.returncode, json.loads(result.stdout)["error"]), (2, "not_running"))
        _, url = self.start()
        result = self.run_relay("snapshot", str(self.file))
        self.assertEqual((result.returncode, json.loads(result.stdout)["error"]), (2, "no_viewer"))
        self.tab(url, lambda request: (json.dumps({"error": "unknown_page"}).encode(), "application/json"))
        result = self.run_relay("snapshot", str(self.file), "--page", "nope", "--out", str(self.out))
        self.assertEqual((result.returncode, json.loads(result.stdout)["error"]), (2, "unknown_page"))
        self.assertFalse(self.out.exists())

    def test_only_the_relay_page_may_hand_in_a_picture(self):
        _, url = self.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for headers, body, status in [
                ({"Content-Type": "text/plain", "Origin": "http://evil.example"}, b"data:image/png;base64,AAAA", 403),
                ({"Content-Type": "text/plain", "Origin": url.rstrip("/")}, b"data:image/png;base64,AAAA", 400),
                ({"Content-Type": "text/plain", "Origin": url.rstrip("/")}, b"<svg/>", 415)]:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                opener.open(urllib.request.Request(url + "snapshot/1", data=body, method="POST", headers=headers),
                            timeout=10)
            self.assertEqual(caught.exception.code, status)


class LifecycleTests(RelayProcess, unittest.TestCase):
    def setUp(self):
        isolated_home(self)
        env = patch.dict(os.environ, {"DIAGRAM_RELAY_HEARTBEAT": "0.2"})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = (Path(directory.name) / "design.drawio").resolve()
        self.file.write_bytes((ROOT / "examples/service.drawio").read_bytes())

    def start_idle(self, minutes):
        proc = subprocess.Popen([sys.executable, str(ROOT / "relay.py"), str(self.file), "--idle-timeout", minutes],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        url = proc.stdout.readline().strip()
        self.assertTrue(url.startswith("http://127.0.0.1:"), proc.stderr.read() if not url else url)
        return proc, url

    def tab(self, url):
        """An open editor tab: a live /events stream."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        stream = opener.open(url + "events", timeout=10)
        self.assertEqual(stream.readline(), b"retry: 1000\n")
        return stream

    def test_relay_without_a_tab_stops_after_the_idle_timeout(self):
        proc, url = self.start_idle("0.02")  # 1.2 seconds
        proc.wait(10)
        self.assertIn("Stopped: no tab was open", proc.stdout.read())
        self.assertIsNone(registry.live_url(self.file, int(url.rsplit(":", 1)[1].strip("/"))))
        self.assertTrue(registry.entry(self.file)["closed"])

    def test_an_open_tab_keeps_the_relay_until_it_closes(self):
        proc, url = self.start_idle("0.02")
        stream = self.tab(url)
        number = int(url.rsplit(":", 1)[1].strip("/"))
        time.sleep(2.5)
        self.assertIsNone(proc.poll())
        self.assertEqual(registry.status(number)["viewers"], 1)
        stream.close()
        proc.wait(15)
        self.assertEqual(proc.returncode, 0)

    def test_zero_idle_timeout_never_stops(self):
        proc, _ = self.start_idle("0")
        time.sleep(1.5)
        self.assertIsNone(proc.poll())

    def test_running_lists_relays_and_stop_all_ends_them(self):
        other = self.file.with_name("other.drawio")
        other.write_bytes(self.file.read_bytes())
        first, url = self.start_idle("0")
        stream = self.tab(url)
        self.addCleanup(stream.close)
        second = subprocess.Popen([sys.executable, str(ROOT / "relay.py"), str(other), "--idle-timeout", "0"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(second.wait, 10)
        self.addCleanup(second.terminate)
        second.stdout.readline()
        listed = {item["path"]: item for item in json.loads(self.run_relay("running").stdout)["relays"]}
        self.assertEqual(set(listed), {str(self.file), str(other)})
        self.assertEqual((listed[str(self.file)]["url"], listed[str(self.file)]["viewers"]), (url, 1))
        result = self.run_relay("stop", "--all")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(all(item["stopped"] for item in json.loads(result.stdout)["relays"]))
        first.wait(10)
        second.wait(10)
        self.assertEqual(json.loads(self.run_relay("running").stdout), {"relays": []})


    def test_start_creates_the_file_runs_the_relay_apart_and_returns(self):
        new = self.file.with_name("new.drawio")
        result = self.run_relay("start", str(new), "--idle-timeout", "0.05")  # 3 seconds
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        started = json.loads(result.stdout)
        self.addCleanup(self.run_relay, "stop", str(new))
        self.assertEqual(set(started), {"created", "url", "pid"})
        self.assertEqual(ET.parse(new).getroot().find("diagram").get("id"), "main")
        number = int(started["url"].rsplit(":", 1)[1].strip("/"))
        self.assertEqual(registry.status(number)["pid"], started["pid"])  # It runs on after the command
        again = json.loads(self.run_relay("start", str(new)).stdout)
        self.assertEqual(again, {"url": started["url"], "attached": True})
        self.assertEqual(new.read_bytes(), relay.EMPTY_DIAGRAM.encode())
        deadline = time.monotonic() + 10
        while registry.live_url(new, number) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIsNone(registry.live_url(new, number))  # And stops by itself without a tab

    def test_start_says_why_it_failed_and_leaves_no_file(self):
        for target, options, error in ((self.file.with_name("missing") / "new.drawio", (), "cannot_create"),
                                       (self.file.parent, (), "not_a_file"),
                                       (self.file.with_name("new.drawio"), ("--port", "70000"), "failed")):
            result = self.run_relay("start", str(target), *options)
            self.assertEqual((result.returncode, json.loads(result.stdout)["error"]), (2, error), result.stdout)
        self.assertIn("port", json.loads(result.stdout)["message"])
        self.assertFalse(self.file.with_name("new.drawio").exists())

    def test_attaching_restarts_the_idle_timer(self):
        proc, url = self.start_idle("0.05")  # 3 seconds
        time.sleep(2)
        attached = self.run_relay(str(self.file))
        self.assertIn("Attached", attached.stdout)
        time.sleep(2)  # past the first 3 seconds, but not 3 seconds after attaching
        self.assertIsNone(proc.poll())
        proc.wait(10)
        self.assertIn("Stopped: no tab was open", proc.stdout.read())

    def test_listing_relays_does_not_keep_them_alive(self):
        proc, _ = self.start_idle("0.03")  # 1.8 seconds
        for _ in range(4):
            self.run_relay("running")
            time.sleep(0.3)
        proc.wait(10)
        self.assertEqual(proc.returncode, 0)

    def test_a_tab_is_refused_once_the_relay_decided_to_stop(self):
        server = relay.Server(("127.0.0.1", 0), relay.Handler)
        self.addCleanup(server.server_close)
        server.diagram = self.file
        server.authority = f"127.0.0.1:{server.server_port}"
        server.stopped_idle = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            opener.open(f"http://127.0.0.1:{server.server_address[1]}/events", timeout=5)
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(server.viewers, 0)

    @unittest.skipIf(os.name == "nt" or not shutil.which("lsof"), "needs lsof")
    def test_running_and_stop_all_find_a_relay_the_registry_forgot(self):
        first, first_url = self.start_idle("0")
        second = subprocess.Popen([sys.executable, str(ROOT / "relay.py"), str(self.file), "--port", "0",
                                   "--idle-timeout", "0"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(second.wait, 10)
        self.addCleanup(second.terminate)
        second_url = second.stdout.readline().strip()
        self.assertNotEqual(first_url, second_url)
        listed = {item["url"] for item in json.loads(self.run_relay("running").stdout)["relays"]}
        self.assertEqual(listed, {first_url, second_url})
        result = self.run_relay("stop", "--all")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        first.wait(10)
        second.wait(10)
        self.assertEqual(json.loads(self.run_relay("running").stdout), {"relays": []})


if __name__ == "__main__":
    unittest.main()
