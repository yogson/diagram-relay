"""Show changes to one local draw.io document in a persistent browser tab."""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree as ET

import registry

ASSETS = Path(__file__).parent
POLL_SECONDS = 0.075
HEARTBEAT_SECONDS = 10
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


def events(path):
    """Publish only changed versions. Recheck invalid files and recover on the next save."""
    previous = None
    # Lets an open tab notice that its port now serves another file.
    file_id = hashlib.sha256(os.fsencode(str(path))).hexdigest()[:16]
    last_sent = time.monotonic()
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
        if time.monotonic() - last_sent >= HEARTBEAT_SECONDS:
            yield "ping", {}
            last_sent = time.monotonic()
        time.sleep(POLL_SECONDS)


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second socket bind a port that is still in use, which would
    # split a remembered port between two relays. Bind exclusively there and fall back to a free port.
    allow_reuse_address = os.name != "nt"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        EditError, replace_diagram = self.server.edits
        if self.path != "/save":
            return self.send_error(404)
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != "http://" + self.server.authority):
            return self.send_error(403)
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
            result = replace_diagram(self.server.diagram, data, revision[1:-1])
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
        elif self.path == "/status":
            body = json.dumps({"path": str(self.server.diagram), "pid": os.getpid()}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(b"retry: 1000\n\n")
                for event, payload in events(self.server.diagram):
                    data = json.dumps(payload, ensure_ascii=False)
                    self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode())
                    self.wfile.flush()
            except (ConnectionError, TimeoutError):
                return
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Use 'relay.py inspect --help', 'relay.py apply --help' or 'relay.py replace --help' for file edits. "
               "'relay.py recent' lists recently used diagrams; 'relay.py stop FILE' stops the relay serving a file.",
    )
    parser.add_argument("diagram", type=Path, help="Local UTF-8 draw.io XML file")
    parser.add_argument("--port", type=int,
                        help="Loopback port (0 selects a free port). By default the file's previous port, "
                             "so an open tab reconnects, or a free port for a new file")
    parser.add_argument("--open", action="store_true", help="Open the draw.io editor in the default browser")
    args = parser.parse_args()
    path = args.diagram.expanduser().resolve()
    if not path.is_file():
        parser.error(f"Cannot find a file at {path}")
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("Choose a port between 0 and 65535")
    previous = registry.port(path)
    # An explicit --port 0 asks for a fresh relay, so only a remembered or named port can attach.
    running = registry.live_url(path, previous if args.port is None else args.port)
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
        print(url, flush=True)
        print(f"Watching {path}. Press Ctrl+C to stop.", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            # Stopped on purpose: edits should not ask the agent to bring it back.
            registry.remember(path, closed=True)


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


def stop(argv):
    """Stop the relay serving a file, such as one that is alive but fails to save."""
    import signal

    parser = argparse.ArgumentParser(prog="relay.py stop", description=stop.__doc__)
    parser.add_argument("diagram", type=Path)
    path = parser.parse_args(argv).diagram.expanduser().resolve()
    number = registry.port(path)
    data = registry.status(number)
    if not data or data.get("path") != str(path):
        print(json.dumps({"stopped": False, "status": "not_running"}))
        return 0
    pids = [data["pid"]] if isinstance(data.get("pid"), int) else listening_relays(number)
    if not pids:
        print(json.dumps({"stopped": False, "status": "manual", "port": number, "message":
                          f"Stop the relay on port {number} by hand, for example with Ctrl+C in its terminal"}))
        return 2
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 5
    while registry.live_url(path, number) and time.monotonic() < deadline:
        time.sleep(0.1)
    if registry.live_url(path, number):
        print(json.dumps({"stopped": False, "status": "still_running", "port": number, "pids": pids}))
        return 2
    # Stopped on purpose, so edits do not ask to bring it back.
    registry.remember(path, closed=True)
    print(json.dumps({"stopped": True, "port": number, "pids": pids}))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "stop":
        sys.exit(stop(sys.argv[2:]))
    if sys.argv[1:] in (["recent"], ["recent", "--all"]):
        print(json.dumps(registry.recent(registry.LIMIT if "--all" in sys.argv else 10),
                         ensure_ascii=False, indent=1))
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] in {"inspect", "apply", "replace"}:
        from edits import main as edit_main
        sys.exit(edit_main(sys.argv[1:]))
    main()
