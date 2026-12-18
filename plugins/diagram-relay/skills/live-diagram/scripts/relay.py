"""Show changes to one local draw.io document in a persistent browser tab."""
import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import registry

ASSETS = Path(__file__).parent
POLL_SECONDS = 0.075
IDLE_MINUTES = 30
SNAPSHOT_SECONDS = 20  # How long a tab may take to draw a picture; it first shows the latest file
START_SECONDS = 15  # How long `start` waits for the relay it started to answer
EMPTY_DIAGRAM = ('<mxfile><diagram id="main" name="Page-1"><mxGraphModel><root><mxCell id="0"/>'
                 '<mxCell id="1" parent="0"/></root></mxGraphModel></diagram></mxfile>\n')


def heartbeat_seconds():
    # The heartbeat is how the relay notices a closed tab. Tests shorten it.
    try:
        return max(0.1, float(os.environ.get("DIAGRAM_RELAY_HEARTBEAT", 10)))
    except ValueError:
        return 10.0
MAX_BYTES = 16 * 1024 * 1024


def fingerprint(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def read_snapshot(path):
    """Use one descriptor for contents and timestamps, including during atomic saves."""
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        raw = stream.read(MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
    if fingerprint(before) != fingerprint(after):
        raise ValueError("File is being written")
    if len(raw) > MAX_BYTES:
        raise ValueError("Diagram exceeds 16 MiB")
    xml = raw.decode("utf-8-sig")
    validate_diagram(xml)
    return {
        "xml": xml,
        "name": path.name,
        "version": hashlib.sha256(raw).hexdigest(),
        "modified": after.st_mtime_ns // 1_000_000,
    }


def validate_diagram(xml):
    if "<!DOCTYPE" in xml:
        raise ValueError("Unsupported XML declaration")
    root = ET.fromstring(xml)
    if root.tag == "mxfile":
        pages = root.findall("diagram")
        if not pages:
            raise ValueError("Missing diagram pages")
        for page in pages:
            if page.find("mxGraphModel/root") is None and not (page.text or "").strip():
                raise ValueError("Incomplete page")
    elif root.tag != "mxGraphModel" or root.find("root") is None:
        raise ValueError("Expected draw.io XML")


def events(path, requests=None):
    """Publish only changed versions. Recheck invalid files and recover on the next save.

    `requests` returns what the relay wants from the tab meanwhile, such as a picture of a page."""
    previous = None
    # Lets an open tab notice that its port now serves another file.
    file_id = hashlib.sha256(os.fsencode(str(path))).hexdigest()[:16]
    last_sent = time.monotonic()
    heartbeat = heartbeat_seconds()
    invalid = False
    while True:
        try:
            current = fingerprint(path.stat())
            if current != previous:
                snapshot = read_snapshot(path)
                previous = current
                invalid = False
                last_sent = time.monotonic()
                yield "diagram", {**snapshot, "file": file_id}
        except (OSError, ValueError, ET.ParseError):
            previous = None
            if not invalid:
                invalid = True
                yield "invalid", {}
        for request in requests() if requests else ():
            last_sent = time.monotonic()
            yield "snapshot", request
        if time.monotonic() - last_sent >= heartbeat:
            yield "ping", {}
            last_sent = time.monotonic()
        time.sleep(POLL_SECONDS)


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second socket bind a port that is still in use, which would
    # split a remembered port between two relays. Bind exclusively there and fall back to a free port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lock = threading.Lock()
        self.viewers = 0
        self.idle_since = time.monotonic()
        self.stopped_idle = False
        self.stopping = threading.Event()
        self.shots = {}
        self.shot_number = 0

    def ask_snapshot(self, page):
        """Ask the open tabs for a picture of a page. Returns the request to wait on."""
        with self.lock:
            self.shot_number += 1
            shot = {"id": self.shot_number, "page": page, "done": threading.Event(), "png": None, "error": None}
            self.shots[shot["id"]] = shot
        return shot

    def pending_snapshots(self):
        """A reader for one tab: each call returns the requests that tab has not seen yet."""
        seen = 0

        def unseen():
            nonlocal seen
            with self.lock:
                found = [{"id": key, "page": shot["page"]} for key, shot in self.shots.items() if key > seen]
            seen = max([seen, *(item["id"] for item in found)])
            return found
        return unseen

    def answer_snapshot(self, number, png=None, error=None):
        """The first tab to answer wins; later answers to the same request are dropped."""
        with self.lock:
            shot = self.shots.pop(number, None)
        if shot is None:
            return False
        shot["png"], shot["error"] = png, error
        shot["done"].set()
        return True

    def viewer_joined(self):
        """Count a tab, unless the relay already decided to stop: that tab would lose it at once."""
        with self.lock:
            if self.stopped_idle:
                return False
            self.viewers += 1
            return True

    def touch(self):
        """Someone is about to share this relay's URL: give a tab the full idle time to open it."""
        with self.lock:
            if self.viewers == 0:
                self.idle_since = time.monotonic()

    def viewer_left(self):
        with self.lock:
            self.viewers -= 1
            if self.viewers == 0:
                self.idle_since = time.monotonic()

    def watch_idle(self, minutes):
        """Stop once no tab has been connected for this long. An open tab keeps the relay alive."""
        timeout = minutes * 60
        while not self.stopping.wait(max(0.2, min(5.0, timeout / 5))):
            with self.lock:
                # Decide under the lock, so a tab cannot join between the check and the stop.
                idle = self.viewers == 0 and time.monotonic() - self.idle_since >= timeout
                if idle:
                    self.stopped_idle = True
            if idle:
                self.shutdown()
                return


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def post_snapshot(self, number):
        """A tab hands in the picture it was asked for, or says why it has none."""
        length = self.headers.get("Content-Length", "")
        if re.fullmatch(r"[0-9]{1,8}", length) is None or not 0 < int(length) <= 2 * MAX_BYTES:
            return self.send_error(413)
        try:
            self.connection.settimeout(10)
            body = self.rfile.read(int(length))
        except TimeoutError:
            return self.send_error(408)
        if len(body) != int(length):
            return self.send_error(400)
        prefix = b"data:image/png;base64,"
        if self.headers.get_content_type() == "application/json":
            try:
                error = str(json.loads(body)["error"])[:200]
            except (ValueError, KeyError, TypeError):
                return self.send_error(400)
            known = self.server.answer_snapshot(number, error=error)
        elif body.startswith(prefix):
            try:
                png = base64.b64decode(body[len(prefix):], validate=True)
            except (binascii.Error, ValueError):
                return self.send_error(400)
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                return self.send_error(400)
            known = self.server.answer_snapshot(number, png=png)
        else:
            return self.send_error(415)
        self.reply(200 if known else 410, {"accepted": known})

    def get_snapshot(self, query):
        """Wait for an open tab to draw the page. The command line asks; a web page cannot read the answer."""
        page = parse_qs(query).get("page", [None])[0]
        if self.server.viewers == 0:
            return self.reply(409, {"error": "no_viewer", "message":
                                    "No editor tab is open for this diagram. Open the viewer URL first"})
        shot = self.server.ask_snapshot(page)
        if not shot["done"].wait(SNAPSHOT_SECONDS):
            self.server.answer_snapshot(shot["id"], error="timeout")
        if shot["png"] is not None:
            return self.reply(200, shot["png"], "image/png")
        messages = {"unknown_page": f"The diagram in the editor has no page {page!r}",
                    "stale": "The editor tab does not show the latest file: it holds edits it could not save, "
                             "or failed to update. Ask the user to reload the tab",
                    "timeout": "The editor tab did not answer in time. It may be loading, or in the background "
                               "of a browser that paused it"}
        error = shot["error"] or "failed"
        self.reply({"timeout": 504, "stale": 409}.get(error, 422),
                   {"error": error, "message": messages.get(error, "The editor could not draw the page")})

    def do_POST(self):
        EditError, replace_diagram = self.server.edits
        match = re.fullmatch(r"/snapshot/([0-9]{1,9})", self.path)
        if self.path != "/save" and match is None:
            return self.send_error(404)
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != "http://" + self.server.authority):
            return self.send_error(403)
        if match is not None:
            return self.post_snapshot(int(match.group(1)))
        if self.headers.get_content_type() != "application/xml":
            return self.send_error(415)
        revision = self.headers.get("If-Match", "")
        if re.fullmatch(r'"[0-9a-f]{64}"', revision) is None:
            return self.send_error(428)
        length = self.headers.get("Content-Length", "")
        if re.fullmatch(r"[0-9]{1,8}", length) is None or not 0 < int(length) <= MAX_BYTES:
            return self.send_error(413)
        try:
            self.connection.settimeout(10)
            data = self.rfile.read(int(length))
            if len(data) != int(length):
                return self.send_error(400)
            result = replace_diagram(self.server.diagram, data, revision[1:-1], autosave=True)
        except EditError as error:
            status = {"conflict": 412, "busy": 409}.get(error.code, 400)
            self.send_error(status)
        except (ValueError, ET.ParseError):
            self.send_error(400)
        except TimeoutError:
            self.send_error(408)
        except OSError:
            self.send_error(500)
        else:
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_GET(self):
        origin = "http://" + self.server.authority
        if self.headers.get("Host") != self.server.authority:
            return self.send_error(403)
        if self.headers.get("Origin", origin) != origin:
            return self.send_error(403)
        if self.path == "/":
            data = self.server.viewer
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; "
                             "frame-src https://embed.diagrams.net; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        elif self.path in ("/status", "/status?touch=1"):
            if self.path.endswith("touch=1"):
                self.server.touch()
            body = json.dumps({"path": str(self.server.diagram), "pid": os.getpid(),
                               "viewers": self.server.viewers, "home": str(registry.home())},
                              ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/events":
            if not self.server.viewer_joined():
                return self.send_error(503)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(b"retry: 1000\n\n")
                for event, payload in events(self.server.diagram, self.server.pending_snapshots()):
                    data = json.dumps(payload, ensure_ascii=False)
                    self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode())
                    self.wfile.flush()
            except (ConnectionError, TimeoutError):
                return
            finally:
                self.server.viewer_left()
        elif urlsplit(self.path).path == "/snapshot":
            self.get_snapshot(urlsplit(self.path).query)
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="'relay.py start FILE' starts the relay as a process of its own and returns with its URL. "
               "Use 'relay.py inspect --help', 'relay.py apply --help' or 'relay.py replace --help' for file edits, "
               "'relay.py check FILE' for layout problems. "
               "'relay.py recent' lists recently used diagrams, 'relay.py running' the relays that run, "
               "'relay.py stop FILE' or 'relay.py stop --all' stops them.",
    )
    parser.add_argument("diagram", type=Path, help="Local UTF-8 draw.io XML file")
    parser.add_argument("--port", type=int,
                        help="Loopback port (0 selects a free port). By default the file's previous port, "
                             "so an open tab reconnects, or a free port for a new file")
    parser.add_argument("--open", action="store_true", help="Open the draw.io editor in the default browser")
    parser.add_argument("--idle-timeout", type=float, default=IDLE_MINUTES, metavar="MINUTES",
                        help=f"Stop after this many minutes without an open tab (default {IDLE_MINUTES}, 0 never stops)")
    args = parser.parse_args()
    path = args.diagram.expanduser().resolve()
    if not path.is_file():
        parser.error(f"Cannot find a file at {path}")
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("Choose a port between 0 and 65535")
    if not args.idle_timeout >= 0:
        parser.error("Choose an idle timeout of 0 minutes or more")
    previous = registry.port(path)
    # An explicit --port 0 asks for a fresh relay, so only a remembered or named port can attach.
    # Touch it: the URL is about to be shared, so an idle relay must not stop before a tab opens it.
    running = registry.live_url(path, previous if args.port is None else args.port, touch=True)
    if running:
        # Another session's relay already serves this file: share its tab instead of a second one.
        registry.remember(path)
        print(running, flush=True)
        print(f"Attached: a running relay already serves {path}. Nothing to stop.", flush=True)
        if args.open:
            webbrowser.open(running)
        return
    server = None
    for number in [args.port] if args.port is not None else [previous, 0]:
        if number is None:
            continue
        try:
            server = Server(("127.0.0.1", number), Handler)
            break
        except OSError as exc:
            error = exc
    if server is None:
        parser.error(f"{error}. Try --port 0 to use an available port.")
    with server:
        # Load everything the server serves now: a plugin update may delete this folder while it runs.
        from edits import EditError, replace_diagram
        server.edits = EditError, replace_diagram
        server.viewer = (ASSETS / "viewer.html").read_bytes()
        server.diagram = path
        server.authority = f"127.0.0.1:{server.server_port}"
        url = f"http://{server.authority}/"
        registry.remember(path, port=server.server_port, closed=False)
        # Ctrl+C counts as on purpose from the moment the URL is out, not only once serving starts.
        try:
            print(url, flush=True)
            if args.idle_timeout:
                print(f"Watching {path}. Stops {args.idle_timeout:g} minutes after the last tab closes, "
                      "or press Ctrl+C.", flush=True)
                threading.Thread(target=server.watch_idle, args=(args.idle_timeout,), daemon=True).start()
            else:
                print(f"Watching {path}. Press Ctrl+C to stop.", flush=True)
            if args.open:
                webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            # Stopped on purpose: edits should not ask the agent to bring it back.
            registry.remember(path, closed=True)
        finally:
            server.stopping.set()
        if server.stopped_idle:
            registry.remember(path, closed=True)
            print(f"Stopped: no tab was open for {args.idle_timeout:g} minutes. Run the same command to "
                  "show the diagram again; a tab on this port reconnects.", flush=True)


def listening_relays(number):
    """PIDs of relay.py processes listening on a port, for relays too old to report their PID."""
    import shutil
    import subprocess

    if os.name == "nt" or not shutil.which("lsof"):
        return None
    found = subprocess.run(["lsof", "-nP", f"-iTCP:{number}", "-sTCP:LISTEN", "-t"],
                           capture_output=True, text=True, timeout=5).stdout.split()
    pids = []
    for pid in found:
        command = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True,
                                 timeout=5).stdout
        if "relay.py" in command and pid.isdigit():
            pids.append(int(pid))
    return pids


def listening_ports():
    """Ports that relay.py processes listen on, found with lsof; None where lsof is missing."""
    import shutil
    import subprocess

    if os.name == "nt" or not shutil.which("lsof"):
        return None
    try:
        listing = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pcn"],
                                 capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    ports, pid, python = set(), None, False
    for line in listing.splitlines():
        if line.startswith("p"):
            pid, python = line[1:], False
        elif line.startswith("c"):
            python = "python" in line.lower()
        elif line.startswith("n") and python and pid:
            match = re.search(r":(\d+)$", line)
            if match:
                ports.add((int(match.group(1)), pid))
    found = set()
    for number, pid in ports:
        command = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True,
                                 timeout=5).stdout
        if "relay.py" in command:
            found.add(number)
    return found


def running():
    """Relays for this registry: on remembered ports, plus any other relay.py that lsof finds."""
    candidates = {registry.port(key) for key in registry.load()}
    candidates |= listening_ports() or set()
    own = str(registry.home())
    default = str(Path.home() / ".diagram-relay")
    relays = []
    for number in sorted(item for item in candidates if item):
        data = registry.status(number)
        if not data or not isinstance(data.get("path"), str):
            continue
        # Relays from before 0.9.0 do not report their home; they used the default one.
        if data.get("home", default) != own:
            continue
        relays.append({"path": data["path"], "url": f"http://127.0.0.1:{number}/", "pid": data.get("pid"),
                       "viewers": data.get("viewers")})
    return {"relays": relays}


def stop_file(path, number=None):
    import signal

    remembered = registry.port(path)
    number = number or remembered
    data = registry.status(number)
    if not data or data.get("path") != str(path):
        return {"path": str(path), "stopped": False, "status": "not_running"}, 0
    pids = [data["pid"]] if isinstance(data.get("pid"), int) else listening_relays(number)
    if not pids:
        return {"path": str(path), "stopped": False, "status": "manual", "port": number, "message":
                f"Stop the relay on port {number} by hand, for example with Ctrl+C in its terminal"}, 2
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 5
    while registry.live_url(path, number) and time.monotonic() < deadline:
        time.sleep(0.1)
    if registry.live_url(path, number):
        return {"path": str(path), "stopped": False, "status": "still_running", "port": number, "pids": pids}, 2
    # Stopped on purpose, so edits do not ask to bring it back. A stray relay on another port
    # says nothing about the remembered one.
    if number == remembered:
        registry.remember(path, closed=True)
    return {"path": str(path), "stopped": True, "port": number, "pids": pids}, 0


def snapshot(argv):
    """Save a picture of a page as PNG, drawn by the editor tab that is open for the diagram."""
    import tempfile
    import urllib.error
    import urllib.request
    from urllib.parse import quote

    parser = argparse.ArgumentParser(prog="relay.py snapshot", description=snapshot.__doc__)
    parser.add_argument("diagram", type=Path)
    parser.add_argument("--page", help="Page ID. Default: the page the tab shows")
    parser.add_argument("--out", type=Path, help="Where to save the PNG. Default: a file in the temporary folder")
    args = parser.parse_args(argv)
    path = args.diagram.expanduser().resolve()
    url = registry.live_url(path, registry.port(path), touch=True)

    def fail(error, message):
        print(json.dumps({"error": error, "message": message}, ensure_ascii=False))
        return 2

    if url is None:
        return fail("not_running", "No relay serves this diagram. Start it and open its URL in a browser first")
    query = "?page=" + quote(args.page, safe="") if args.page else ""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "snapshot" + query, timeout=SNAPSHOT_SECONDS + 10) as response:
            png = response.read(2 * MAX_BYTES)
    except urllib.error.HTTPError as error:
        try:
            data = json.loads(error.read(4096))
            return fail(str(data["error"]), str(data["message"]))
        except (ValueError, KeyError, TypeError):
            return fail("failed", f"The relay answered {error.code}. A relay started before this version "
                                  "cannot take pictures: stop it and start it again")
    except OSError as error:
        return fail("failed", f"The relay did not answer: {error}")
    out = args.out.expanduser().resolve() if args.out else None
    if out is None:
        folder = Path(tempfile.gettempdir()) / "diagram-relay-snapshots"
        folder.mkdir(mode=0o700, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{path.stem}.{args.page or 'current'}")
        out = folder / f"{name}.png"
    out.write_bytes(png)
    print(json.dumps({"path": str(out), "page": args.page, "bytes": len(png)}, ensure_ascii=False))
    return 0


def start(argv):
    """Start the relay for a file as a process of its own, print its URL as JSON and return.

    The relay goes on after this command and stops by itself once no tab has been open for the
    idle time. A file that is not there yet is created as an empty diagram. Options other than
    --open go to the relay, such as --idle-timeout."""
    import subprocess

    parser = argparse.ArgumentParser(prog="relay.py start", description=start.__doc__)
    parser.add_argument("diagram", type=Path)
    parser.add_argument("--open", action="store_true", help="Open the draw.io editor in the default browser")
    args, options = parser.parse_known_args(argv)
    path = args.diagram.expanduser().resolve()

    def done(result, code=0):
        print(json.dumps(result, ensure_ascii=False))
        return code

    result = {}
    if not path.exists():
        try:
            with path.open("x", encoding="utf-8") as file:
                file.write(EMPTY_DIAGRAM)
        except OSError as error:
            return done({"error": "cannot_create", "message": f"Cannot create {path}: {error.strerror}"}, 2)
        result["created"] = True
    elif not path.is_file():
        return done({"error": "not_a_file", "message": f"{path} is not a file"}, 2)
    url = registry.live_url(path, registry.port(path), touch=True)
    if url:
        # Another session's relay already serves this file: share its tab instead of a second one.
        registry.remember(path)
        result.update(url=url, attached=True)
    else:
        folder = registry.home() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        log = folder / (hashlib.sha256(os.fsencode(str(path))).hexdigest()[:16] + ".log")
        # A session of its own, so the relay outlives the shell that ran this command.
        detached = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                    if os.name == "nt" else {"start_new_session": True})
        with log.open("wb") as output:
            child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(path), *options],
                                     stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, **detached)
        deadline = time.monotonic() + START_SECONDS
        while True:
            url = registry.live_url(path, registry.port(path))
            if url or child.poll() is not None or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        url = url or registry.live_url(path, registry.port(path))
        if url is None:
            if child.poll() is None:
                child.terminate()
            said = log.read_text(encoding="utf-8", errors="replace").strip()
            if result.get("created"):
                path.unlink(missing_ok=True)  # Leave nothing behind from a start that failed
            return done({"error": "failed", "message": said[-600:] or "The relay did not start"}, 2)
        result.update(url=url, pid=child.pid)
    if args.open:
        webbrowser.open(url)
    return done(result)


def stop(argv):
    """Stop the relay serving a file, such as one that is alive but fails to save, or every relay."""
    parser = argparse.ArgumentParser(prog="relay.py stop", description=stop.__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("diagram", type=Path, nargs="?")
    target.add_argument("--all", action="store_true", help="Stop every running relay")
    args = parser.parse_args(argv)
    if args.all:
        results = [stop_file(Path(item["path"]), int(item["url"].rsplit(":", 1)[1].strip("/")))
                   for item in running()["relays"]]
        print(json.dumps({"relays": [result for result, _ in results]}, ensure_ascii=False))
        return max((code for _, code in results), default=0)
    result, code = stop_file(args.diagram.expanduser().resolve())
    print(json.dumps({key: value for key, value in result.items() if key != "path"}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "start":
        sys.exit(start(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "stop":
        sys.exit(stop(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "snapshot":
        sys.exit(snapshot(sys.argv[2:]))
    if sys.argv[1:] == ["running"]:
        print(json.dumps(running(), ensure_ascii=False, indent=1))
        sys.exit(0)
    if sys.argv[1:] in (["recent"], ["recent", "--all"]):
        print(json.dumps(registry.recent(registry.LIMIT if "--all" in sys.argv else 10),
                         ensure_ascii=False, indent=1))
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] in {"inspect", "check", "apply", "replace", "history", "restore"}:
        from edits import main as edit_main
        sys.exit(edit_main(sys.argv[1:]))
    main()
