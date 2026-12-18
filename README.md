# Diagram Relay

Talk through a system design while everyone watches the same diagram. Your coding agent changes a local `.drawio` file. Diagram Relay sends each revision to the open draw.io editor in your browser.

[Example diagram](examples/service.drawio) · [MIT license](LICENSE)

## Try it in a minute

Use Python 3.10+ and a browser with internet access for the embedded draw.io editor. The Python service uses the standard library only.

```sh
git clone https://github.com/yogson/diagram-relay.git
cd diagram-relay
python3 relay.py examples/service.drawio --open
```

With the tab open, change the text `Воркер 2` to `Worker B` in the example file and save. Or ask your agent to make the change. The new label appears in the same tab. The example uses Russian labels and covers a load balancer, authentication, three workers, PostgreSQL and Redis.

Move shapes, edit labels or add connections in the draw.io editor to autosave them to the local file. If the file changes before autosave can write your edit, the editor marks the unsaved draft. If the relay stops responding, the tab says so and keeps the draft. Start the relay again with the same command; when it comes back on the same port, the tab saves the draft by itself. If the command prints `Attached`, the running relay is broken: stop it with `python3 relay.py stop path/to/design.drawio` first. Download it before reloading the file to recover the latest version on disk.

To present your own document, run `python3 relay.py path/to/design.drawio --open`. Omit `--open` to print the link only. `python3 relay.py start path/to/design.drawio` starts the relay as a process of its own, prints the link as JSON and returns; it also creates the file as an empty diagram when it is not there yet. Agents start the relay this way. A new file gets a free port. Later starts reuse the port the file had before, so a tab you kept open reconnects by itself. If a relay for the file is already running, for example from another agent session, the command prints its link and exits. Use `--port 0` for a fresh free port, or supply a specific port. The relay stops by itself 30 minutes after the last tab closes; an open tab keeps it running. Change the timeout with `--idle-timeout MINUTES`, where `0` never stops, or stop it with Ctrl+C. `python3 relay.py running` lists running relays, and `python3 relay.py stop --all` stops them.

To continue a diagram in a new agent session, ask the agent to continue it. `python3 relay.py recent` lists recently used diagrams, with their pages and the link of a running relay. The list lives in `~/.diagram-relay/`; set `DIAGRAM_RELAY_HOME` to move it.

## Use with Codex

The optional [Codex plugin](plugins/diagram-relay) bundles the live-diagram skill and the same server. The skill is one short file for every session, with a `reference/` folder beside it that the agent reads only when its case comes up: writing draw.io XML, continuing or recovering a diagram, and trouble with the relay or the tab. It teaches Codex to keep editing a single file across turns. Codex interprets the request, so the relay itself needs no model credentials.

Install the plugin with one line in a terminal.

```sh
codex plugin marketplace add yogson/diagram-relay && codex plugin add diagram-relay@diagram-relay-local
```

Open a new local Codex chat and describe the diagram:

> Use Diagram Relay to draw a load balancer, three workers, PostgreSQL and Redis. Show it live.

In the same chat, say “Add a queue below the second worker.” The skill guides Codex to build and edit diagrams with JSON commands, arrange them with `layout`, and write draw.io XML only for what the commands cannot draw. Both update the same open tab. See the [Codex plugin guide](https://developers.openai.com/codex/plugins/build).

## Use with Claude Code

The same plugin works in Claude Code. Install it from a Claude Code chat:

```text
/plugin install diagram-relay --marketplace yogson/diagram-relay
```

On Claude Code versions before 2.1.275, add the marketplace first:

```text
/plugin marketplace add yogson/diagram-relay
/plugin install diagram-relay@diagram-relay
```

Start a new session and ask for a live diagram, as in the Codex example above. Claude Code runs the relay in the background and keeps editing the same file across turns.

## Edit with compact commands

For small edits, the plugin can read a compact graph summary and send a batch of operations to the local file. You can use the [same JSON commands](CLI.md) from the terminal.

`{"op": "layout"}` arranges a page in layers along its connections and routes the arrows around the nodes, so a diagram of boxes and arrows needs no coordinates. Node kinds cover C4, flowcharts and state machines, `add_table` draws entities and classes, and `relation` on a connection draws crow's-foot and UML line ends. `add_sequence` draws a UML sequence diagram, and `edit_sequence`, `remove` and `set_label` change it step by step: the rows that were there stay as they are, the frame is laid out again.

The agent does not see the picture, so every edit is checked: arrows that run through a node, labels that lie on one and overlapping nodes come back as warnings, and `python3 relay.py check FILE` lists them for the whole file. With the tab open, `python3 relay.py snapshot FILE` saves a PNG of a page, so the agent can look at what it drew.

## What happens on save

1. While the tab is connected, Python checks file metadata every 75 ms and reads the file on change. It checks XML structure and waits for recovery if an editor temporarily removes or truncates the file.
2. The browser receives a complete snapshot over a local Server-Sent Events stream. The first snapshot loads the diagram. Later snapshots use the [draw.io merge action](https://www.drawio.com/docs/reference/embed-mode/). Stable page and cell IDs help preserve the view. If several revisions arrive during a merge, only the newest pending revision is sent next. When a revision adds or changes a page other than the open one, the editor switches to that page and fits it, unless you have unsaved edits. Autosaves that change only the view, such as switching pages or scrolling, do not rewrite the file. Nor does a file written by hand that spells out what draw.io leaves out, such as `x="0"`. Where draw.io's own form of a file does differ, the tab saves that form once; this save gives way to a newer file, so only an edit you made yourself can end in "File changed on disk".
3. Before each write, the version it replaces is kept in `~/.diagram-relay/history/`, the last 50 per file. `python3 relay.py history FILE` lists them and `relay.py restore` brings back a whole version or one page, for example after an accidental delete in the editor.
4. The header measures elapsed time from the file modification timestamp to draw.io's acknowledgement. It excludes speech recognition and model generation. It is an estimate, since clock precision, focus and browser scheduling vary.

## Data flow and limits

The server binds to IPv4 loopback and serves one chosen file. Other processes on that machine can read the local stream. The page loads code from `https://embed.diagrams.net` and exchanges diagram XML with that frame using `postMessage`. The relay accepts autosave requests from its own page and checks the file revision before writing. A page picture is exported by the draw.io frame in the tab and saved by the relay on this machine.

Use UTF-8 draw.io XML up to 16 MiB. The service checks the outer document structure. The embedded viewer handles compressed page payloads. The edit commands can read compressed pages and save the changed page as plain XML. Keep stable IDs, and use **Fit** after expanding a diagram beyond its original bounds. If the hosted viewer fails to load, check connectivity and choose **Retry**.

## Development

```sh
python3 -m unittest discover -s tests -v
```

The command-line wrapper and the plugin share the [same implementation](plugins/diagram-relay/skills/live-diagram/scripts). This is an independent project using draw.io's embed protocol.
