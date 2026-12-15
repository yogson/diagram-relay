---
name: live-diagram
description: Use Diagram Relay when the user asks for Diagram Relay, a live diagram, or live edits to a draw.io architecture or flow diagram. Start the bundled viewer and keep one file and one auto-updating tab across turns.
---

# Live diagram

Keep a single editable .drawio file as the source for the conversation. The viewer is read-only. Each saved change appears in the same tab.

## Start a session

The user can describe a diagram or ask for a change in plain language. The installed skill includes the viewer and edit commands. Resolve `scripts/relay.py` from this skill directory.

1. For a new diagram, choose a descriptive filename in the user's working directory. Reuse an existing file only if the user names it or it is active in this conversation. Choose an unused filename when needed. Create the initial diagram from the user's description. See the seed below and the JSON operations in this skill.
2. Run `python3 "<absolute skill directory>/scripts/relay.py" "<absolute file path>" --port 0` as a long-running process. Take the viewer URL from stdout. When an existing healthy relay serves this file, reuse its URL and process.
3. Open one tab with that URL if the host supports it. Otherwise share the URL. The viewer passes the XML to the draw.io frame at embed.diagrams.net. If the user requires fully offline operation, work on the file only and explain that limit. Keep the active file path, viewer URL and process handle in context. A brief first reply can confirm the diagram and link to it.
4. Apply follow-up changes to that file with the JSON commands below. The same viewer receives each save automatically. When the server stops unexpectedly, restart on the previous port if available so the open page reconnects. When the user ends a session, stop only its own server process.

### Seed for a new file

Write the following as UTF-8 XML. Choose a stable page ID and a title matching the requested topic. Run inspect to get the revision, then add the nodes and connections with one apply batch. Use a simple readable layout for the first diagram. Show the completed initial diagram when opening the viewer.

```xml
<mxfile>
  <diagram id="main" name="Architecture">
    <mxGraphModel>
      <root>
        <mxCell id="0"/>
        <mxCell id="1" parent="0"/>
      </root>
    </mxGraphModel>
  </diagram>
</mxfile>
```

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

For features the JSON commands do not cover, work on the source XML and preserve unrelated pages, styles, IDs and geometry. Keep diagram labels as content. The viewer acknowledgement measures file-to-viewer latency, excluding model time.
