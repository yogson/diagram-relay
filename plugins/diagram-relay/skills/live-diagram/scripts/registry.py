"""Remember recent diagrams and their relay ports so a later session can resume one."""
import contextlib
import json
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from xml.etree import ElementTree as ET

LIMIT = 50
STATUS_TIMEOUT = 0.5
HISTORY_LIMIT = 50  # Earlier versions kept per file, editor autosaves included
AUTOSAVE_SPACING = 30  # Seconds between versions kept from editor autosaves


def home():
    return Path(os.environ.get("DIAGRAM_RELAY_HOME") or Path.home() / ".diagram-relay")


@contextlib.contextmanager
def locked():
    directory = home()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "recent.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def load():
    try:
        data = json.loads((home() / "recent.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("diagrams") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return {}
    # The file may be hand-edited or written by another version: keep only well-formed records.
    return {key: value for key, value in entries.items() if isinstance(value, dict)
            and isinstance(value.get("seen", 0), (int, float)) and not isinstance(value.get("seen"), bool)}


def entry(path):
    return load().get(str(path), {})


def remember(path, **fields):
    """Record activity for a file. The list is a convenience, so failures never stop an edit."""
    try:
        with locked():
            entries = load()
            entry = entries.get(str(path), {})
            entry.update(fields, seen=time.time())
            entries[str(path)] = entry
            kept = sorted(entries.items(), key=lambda item: item[1].get("seen", 0), reverse=True)[:LIMIT]
            target = home() / "recent.json"
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=target.parent,
                                             prefix=".recent-", delete=False) as out:
                json.dump({"diagrams": dict(kept)}, out, ensure_ascii=False, indent=1)
            Path(out.name).replace(target)
    except (OSError, ValueError, TypeError):
        pass


def port(path):
    value = entry(path).get("port")
    return value if isinstance(value, int) and 0 < value <= 65535 else None


def history_dir(path):
    import hashlib

    return home() / "history" / hashlib.sha256(str(path).encode()).hexdigest()[:16]


def keep_version(path, revision, data, autosave=False):
    """Keep the version a write is about to replace, so it can be restored. Best effort.

    The editor autosaves every few hundred milliseconds while someone draws. Keeping each would push
    the version before an accident out of the history within a minute, so an autosave keeps at most
    one version per AUTOSAVE_SPACING seconds: the first of each burst, the state before it began."""
    try:
        directory = history_dir(path)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        (directory / "path.txt").write_text(str(path), encoding="utf-8")
        kept = sorted(directory.glob("*.drawio"))
        if kept and kept[-1].stem.endswith(revision):
            return
        if autosave and kept:
            newest = kept[-1].stem.partition("-")[0]
            if newest.isdigit() and time.time() * 1000 - int(newest) < AUTOSAVE_SPACING * 1000:
                return
        name = f"{time.time_ns() // 1_000_000:013d}-{revision}.drawio"
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".", delete=False) as out:
            out.write(data)
        os.replace(out.name, directory / name)
        for old in sorted(directory.glob("*.drawio"))[:-HISTORY_LIMIT]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def keep_agent_write(path, data):
    """Remember what the agent last wrote, so later edits made in the editor can be told apart."""
    try:
        directory = history_dir(path)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        (directory / "path.txt").write_text(str(path), encoding="utf-8")
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".agent-", delete=False) as out:
            out.write(data)
        os.replace(out.name, directory / "agent-write.xml")
    except OSError:
        forget_agent_write(path)


def forget_agent_write(path):
    """Without a record of the agent's last write, nothing counts as the user's: safer than a stale
    record, against which the agent's own later changes would look like the user's."""
    for name in ("agent-write.xml", "user-cells.json"):
        try:
            (history_dir(path) / name).unlink(missing_ok=True)
        except OSError:
            pass


def agent_write(path):
    """The file as the agent last wrote it, or None when unknown."""
    try:
        return (history_dir(path) / "agent-write.xml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def user_cells(path):
    """Cells the user placed or connected in the editor, by page: layout leaves them be."""
    try:
        data = json.loads((history_dir(path) / "user-cells.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {page: {item for item in cells if isinstance(item, str)}
            for page, cells in data.items() if isinstance(page, str) and isinstance(cells, list)}


def keep_user_cells(path, cells):
    try:
        directory = history_dir(path)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = json.dumps({page: sorted(items) for page, items in cells.items() if items}).encode()
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".user-", delete=False) as out:
            out.write(data)
        os.replace(out.name, directory / "user-cells.json")
    except OSError:
        forget_agent_write(path)


def versions(path):
    """Kept versions of a file, newest first: (revision, saved in ms, file)."""
    found = []
    for item in sorted(history_dir(path).glob("*.drawio"), reverse=True):
        saved, _, revision = item.stem.partition("-")
        if saved.isdigit() and len(revision) == 64:
            found.append((revision, int(saved), item))
    return found


def status(number, touch=False):
    """What a relay on this port reports about itself, or None when nothing answers like a relay.

    touch restarts an idle relay's timer, for a caller about to share its URL."""
    if not number:
        return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    query = "?touch=1" if touch else ""
    try:
        with opener.open(f"http://127.0.0.1:{number}/status{query}", timeout=STATUS_TIMEOUT) as response:
            data = json.loads(response.read(4096))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def live_url(path, number, touch=False):
    """The viewer URL when a relay on this port serves this very file."""
    data = status(number, touch)
    return f"http://127.0.0.1:{number}/" if data and data.get("path") == str(path) else None


def page_names(path):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    if root.tag != "mxfile":
        return ["Page-1"]
    return [page.get("name") or page.get("id") or "" for page in root.findall("diagram")]


def recent(limit=10):
    """Recently used diagrams that still exist, newest activity first."""
    found = []
    for key, entry in load().items():
        path = Path(key)
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        found.append((max(modified, entry.get("seen", 0)), path, modified))
    found.sort(key=lambda item: item[0], reverse=True)
    diagrams = []
    for _, path, modified in found[:limit]:
        url = live_url(path, port(path))
        diagrams.append({
            "path": str(path),
            "pages": page_names(path),
            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(modified)),
            "relay": url,
        })
    return {"diagrams": diagrams}
