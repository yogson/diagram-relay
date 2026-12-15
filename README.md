# Diagram Relay

Talk through a system design while everyone watches the same diagram. Your editor or coding agent changes a local `.drawio` file. Diagram Relay sends each revision to the open draw.io viewer in your browser.

[Русская инструкция](README.ru.md) · [Example diagram](examples/service.drawio) · [MIT license](LICENSE)

## Try it in a minute

Use Python 3.10+ and a browser with internet access for the embedded draw.io viewer. The Python service uses the standard library only.

```sh
git clone https://github.com/yogson/diagram-relay.git
cd diagram-relay
python3 relay.py examples/service.drawio --open
```

With the tab open, change the text `Воркер 2` to `Worker B` in the example file and save. Or ask your agent to make the change. The new label appears in the same tab. The example uses Russian labels and covers a load balancer, authentication, three workers, PostgreSQL and Redis.

To present your own document, run `python3 relay.py path/to/design.drawio --open`. Omit `--open` to print the link only. The default address is <http://127.0.0.1:8766/>. Use `--port 0` for a free port, or supply a specific port. Stop with Ctrl+C. Restarting on the same port lets a disconnected tab reconnect.

## Use with Codex

The optional [Codex plugin](plugins/diagram-relay) bundles the live-diagram skill and the same server. It teaches Codex to keep editing a single file across turns. Codex interprets the request, so the relay itself needs no model credentials.

Install with a Codex CLI that supports plugins:

```sh
codex plugin marketplace add yogson/diagram-relay
codex plugin add diagram-relay@diagram-relay-local
```

Start a new chat in a local workspace. Try these requests in sequence:

> Use Diagram Relay to draw a client, a load balancer and three workers in design.drawio. Show it live.

> Give the workers a shared Postgres database and Redis cache.

> Add an authentication service next to the load balancer. Send login requests to it. Route requests with a token directly from the load balancer to one worker.

For local development, use `codex plugin marketplace add .` from the checkout instead of the GitHub marketplace command. See the [Codex plugin guide](https://developers.openai.com/codex/plugins/build).

## Edit with compact commands

Ask Codex for a change in plain language. The plugin reads a compact graph summary and sends a batch of operations to the local file. You can use the [same JSON commands](CLI.md) from the terminal.

## What happens on save

1. While the tab is connected, Python checks file metadata every 75 ms and reads the file on change. It checks XML structure and waits for recovery if an editor temporarily removes or truncates the file.
2. The browser receives a complete snapshot over a local Server-Sent Events stream. The first snapshot loads the diagram. Later snapshots use the [draw.io merge action](https://www.drawio.com/docs/reference/embed-mode/). Stable page and cell IDs help preserve the view. If several revisions arrive during a merge, only the newest pending revision is sent next.
3. The header measures elapsed time from the file modification timestamp to draw.io's acknowledgement. It excludes speech recognition and model generation. It is an estimate, since clock precision, focus and browser scheduling vary.

## Data flow and limits

The server binds to IPv4 loopback and serves one chosen file in read-only mode. Other processes on that machine can read the local stream. The page loads code from `https://embed.diagrams.net` and passes the diagram XML into that hosted frame using `postMessage`. Use a file you are comfortable viewing with that service. Changes flow from the file to the viewer. Save edits in the original file.

Use UTF-8 draw.io XML up to 16 MiB. The service checks the outer document structure. The embedded viewer handles compressed page payloads. The edit commands can read compressed pages and save the changed page as plain XML. Keep stable IDs, and use **Fit** after expanding a diagram beyond its original bounds. If the hosted viewer fails to load, check connectivity and choose **Retry**.

## Development

```sh
python3 -m unittest discover -s tests -v
```

The command-line wrapper and the plugin share the [same implementation](plugins/diagram-relay/skills/live-diagram/scripts). This is an independent project using draw.io's embed protocol.
