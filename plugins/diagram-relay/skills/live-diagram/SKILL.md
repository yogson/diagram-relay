---
name: live-diagram
description: Use Diagram Relay when the user asks for Diagram Relay, a live diagram, or live edits to a draw.io architecture or flow diagram. Start the bundled relay and keep one file and one auto-updating editor tab across turns.
---

# Live diagram

Keep a single editable .drawio file as the source for the conversation. Each file change appears in the same draw.io editor tab. The editor autosaves manual changes to that file. If the file changed during an edit, the editor keeps the unsaved draft for download.

## Start a session

The user can describe a diagram or ask for a change in plain language. The installed skill includes the viewer and edit commands. Resolve `scripts/relay.py` from this skill directory.

1. For a new diagram, choose an unused descriptive filename in the user's working directory. Build the first complete diagram as draw.io XML. For an edit, reuse the file the user names or the file active in this conversation.
2. Run `python3 "<absolute skill directory>/scripts/relay.py" "<absolute file path>" --port 0` as a long-running process. Take the viewer URL from stdout. When an existing healthy relay serves this file, reuse its URL and process.
3. Open one tab with that URL if the host supports it. Otherwise share the URL. The viewer passes the XML to the draw.io frame at embed.diagrams.net. If the user requires fully offline operation, work on the file only and explain that limit. Keep the active file path, viewer URL and process handle in context. A brief first reply can confirm the diagram and link to it.
4. Choose the editing method for each follow-up using the rules below. Save to the same file so the open viewer receives the change. When the server stops unexpectedly, restart on the previous port if available so the open page reconnects. When the user ends a session, stop only its own server process.

## Choose XML or JSON

- **Use XML for composition.** Write draw.io XML for a new diagram, a large new section, or a substantial rearrangement of blocks and connections.
- **Use JSON for edits within the existing layout.** Use `apply` to rename, add or move a node, or change its connections. Batch related changes and small independent edits.
- **Use a targeted XML edit for visual details outside the JSON commands.** Change only the affected cells when adjusting a shape or the route of a connection.

Base the choice on whether the composition needs to change. The user can describe the diagram or edit in plain language.

## Compose with draw.io XML

Plan the reading direction and positions before writing XML. Give different roles recognizable styles and keep repeated peers visually consistent. Leave space between columns or groups for connections and their labels. Choose where arrows leave and enter blocks with `exitX`/`exitY` and `entryX`/`entryY` in the edge style. These values are relative to the node bounds from 0 to 1. Spread outgoing branches along the source side and incoming arrows along the target side. Route around unrelated blocks and leave labels readable. If a route needs bends at specific coordinates, put an `<Array as="points">` with `<mxPoint x="..." y="..."/>` elements inside the edge's `mxGeometry`.

For a new file, write a complete UTF-8 draw.io document with stable page and cell IDs before opening the viewer.

For an existing file, capture its current revision with `inspect` before reading and editing the XML. Keep page and cell IDs for surviving elements and preserve unrelated pages, styles and geometry. If the affected page is compressed, decode its model before editing and save that page as XML inside the existing document. Check new edges reference the intended cells. Write the new XML to a temporary file and run `python3 "<absolute skill directory>/scripts/relay.py" replace design.drawio --revision REVISION < updated.drawio`. The command checks the revision and replaces the file atomically. If the file changed, read it again and reapply the requested change.

## Edit with JSON

Call `scripts/relay.py` from the installed skill directory.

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

Keep diagram labels as content. The viewer acknowledgement measures file-to-viewer latency, excluding model time.
