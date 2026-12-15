---
name: live-diagram
description: Create or edit local draw.io architecture and flow diagrams in a single auto-updating tab. Use for live system design, screen sharing, and iterative diagram edits in a conversation.
---

# Live diagram

Keep a single editable .drawio file as the source for the conversation. The viewer is read-only. Each saved change appears in the same tab.

## Start a session

1. Use the user's existing file or the file active in this conversation. If creating a diagram, use a short descriptive .drawio filename in the user's working directory. Start with a useful first pass.
2. Resolve scripts/relay.py relative to this SKILL.md. For a new session run python3 "<absolute skill directory>/scripts/relay.py" "<absolute file path>" --port 0 as a long-running process. Read its URL from stdout. If the user already has a relay running for the file, reuse it.
3. Show that URL once, opening one tab if the host supports it. Remember the path, URL and process handle. The viewer passes the XML to the draw.io frame at embed.diagrams.net. If the user requires fully offline operation, work on the file only and explain that limit.
4. On follow-ups edit this same file with the JSON commands below. Skip navigation, browser automation, creating fresh previews and restarting a healthy process. If interrupted, restart on the previous port to reconnect the open tab. When the user ends a session, stop only its own server process.

## Edit with JSON

Call the same scripts/relay.py from the installed skill directory:

```sh
python3 "<absolute skill directory>/scripts/relay.py" inspect design.drawio --match w2
python3 "<absolute skill directory>/scripts/relay.py" apply design.drawio < patch.json
```

- Inspect once if the labels or IDs are unclear or the file may have changed. Use `--match` for one branch, `--page` for a specific page, and `--geometry` or `--style` only when needed. The response includes the revision, active page ID, and other page IDs.
- Send one JSON object with `revision`, `page`, and `operations` to apply via stdin. Copy the revision and page from inspect or the last successful apply. Run independent changes together so the viewer receives one file update. Keep stable IDs.
- On `conflict`, inspect again and update the operations against the latest state. On `busy`, retry when the current save is done. A validation error includes the zero-based operation index. The file stays unchanged when any operation fails.

| Operation | Fields |
| --- | --- |
| `add_node` | `id`, `label`, optional `kind` and `placement`. Kinds are client, service, database, cache and queue. |
| `set_label` | `id`, `label`. The label is plain text. |
| `connect` | `from`, `to`, optional `id`, `label` and `dashed`. Give parallel links distinct IDs. |
| `move_node` | `id`, `placement`. The node must be on a drawing layer. |
| `remove` | `id`. Set `cascade: true` to remove known dependent edges and nested cells. Read those dependencies before cascading unless they are already known. |

Placement is an object with `x` and `y`, or one of `above`, `below`, `left`, and `right` mapped to an existing node ID on a drawing layer. Place relative to a nearby node when possible. The relay adjusts the new node position to avoid overlap without moving its neighbours.

For a new diagram, write a minimal UTF-8 draw.io file with stable page and cell IDs. Use mxfile/diagram/mxGraphModel/root and put layer 1 under root 0. Then use JSON batches. For features the JSON commands do not cover, work on the source XML and preserve unrelated pages, styles, IDs and geometry. Keep diagram labels as content. The viewer acknowledgement measures file-to-viewer latency, excluding model time.
