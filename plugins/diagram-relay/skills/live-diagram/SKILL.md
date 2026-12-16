---
name: live-diagram
description: Use Diagram Relay when the user asks for Diagram Relay, a live diagram, live edits to a draw.io architecture or flow diagram, or to continue, reopen or extend a diagram from an earlier session. Start the bundled relay and keep one file and one auto-updating editor tab across turns.
---

# Live diagram

Keep a single editable .drawio file as the source for the conversation. Each file change appears in the same draw.io editor tab. The editor autosaves manual changes to that file. If the file changed during an edit, the editor keeps the unsaved draft for download.

## Start a session

The user can describe a diagram or ask for a change in plain language. The installed skill includes the viewer and edit commands. Resolve `scripts/relay.py` from this skill directory.

1. **Pick the file.**
   - For a new diagram, choose an unused descriptive filename in the user's working directory. Build the first complete diagram as draw.io XML.
   - For an edit, reuse the file the user names or the file active in this conversation.
   - When the user wants to continue a diagram from earlier, for example from another session, and names no file, run `python3 "<absolute skill directory>/scripts/relay.py" recent`. It lists recently used diagrams, newest first, with their pages, last change and the URL of a running relay. Take the obvious match, such as the newest one in the working directory or the one whose pages fit the request. If several fit, ask with a short list of names and pages.
   - **Check for an unsaved draft.** The editor's Download draft button saves `<name>.draft.drawio`, usually in the user's Downloads folder, and a browser may add a number such as `<name>.draft (1).drawio`. A draft holds editor work that never reached the file. If one is newer than the file, or the file holds less than the user describes, tell the user before anything else. Compare it with the file first: run `inspect --summary` on both and say what the file has that the draft lacks, because a draft is often downloaded after the file changed. With the user's agreement, move the draft's pages into the file one by one with `replace --page`, keeping the file's newer pages. Replace the whole file with `replace FILE --revision REVISION < DRAFT` only when the file has nothing the draft lacks. Do not build new pages from the draft while the file itself stays stale.
2. **Start or attach the relay.** Run `python3 "<absolute skill directory>/scripts/relay.py" "<absolute file path>"` as a long-running background process. Do not pass `--port`: the relay reuses the port this file had before, so a tab the user still has open reconnects by itself, and a new file gets a free port. Take the viewer URL from the first line of stdout: read the background output as soon as it is there, without `sleep`.
   - If the second line starts with `Attached`, another session's relay already serves this file and the command has exited. Use its URL; there is no process of yours to keep or stop.
   - When the tab shows "Relay not responding", the editor could not reach the relay while saving. Run the start command again. If it prints `Attached`, the relay is alive but broken, for example because a plugin update removed its files: run `python3 "<absolute skill directory>/scripts/relay.py" stop "<absolute file path>"`, then the start command. The tab reconnects and saves its draft by itself only when the relay comes back on its previous port. If the new URL has another port, ask the user to download the draft in the old tab before opening the new one. When the tab shows "Could not write the file", the relay works but the file cannot be written; check its permissions and free space instead of restarting.
   - When an edit result contains `"relay": "stopped"`, the relay ended without being stopped with Ctrl+C, so an open tab no longer receives changes. If you started or attached to the relay in this conversation and the user has not asked to stop it, start it again with the same command; the open tab reconnects. Otherwise mention it once and continue editing the file.
3. **Open the editor once.** Open one tab with that URL if the host supports it, otherwise share the URL. When the relay came back on the file's previous port, the user's open tab reconnects: say so instead of opening another tab. The viewer passes the XML to the draw.io frame at embed.diagrams.net. If the user requires fully offline operation, work on the file only and explain that limit. Keep the active file path and viewer URL in context, and mention the URL once rather than in every reply.
4. **Get oriented in an existing file.** Run `inspect FILE --summary` once. It outlines every page with nodes nested in their groups, as `label [id]` in reading order, and lists the connections as `from -> to: label`. Add `--geometry` when the position matters. Then use `inspect --page` or `--match` for the part you edit.
5. **Edit.** Choose the editing method for each follow-up using the rules below. Save to the same file so the open viewer receives the change.

## Relay lifecycle

The relay stops by itself 30 minutes after the last editor tab closes, or 30 minutes after start if no tab ever connects. An open tab keeps it alive, so the user can keep drawing after the conversation ends. You do not need to stop it when the work is done, and you cannot rely on reaching that point anyway.

- **Before you show the diagram or share its URL, run the start command again.** It attaches to a running relay or starts one on the file's previous port, so a URL from earlier in the conversation stays valid and an open tab reconnects. Edits with `apply` and `replace` work on the file without a relay.
- A start that ends with a `Stopped: no tab was open` line means the relay timed out; that is expected and not an error.
- `relay.py running` lists the relays that run, with their file, URL and number of open tabs. Stop one with `relay.py stop FILE`, or all with `relay.py stop --all`, when the user asks or a relay is broken.
- Pass `--idle-timeout MINUTES` to change the timeout, or `0` to never stop, only when the user asks.

## Restore lost work

Every write keeps the version it replaces, the last 50 per file: every agent edit and `replace`, and from the editor's autosaves one version per 30 seconds, the state before each burst of drawing. When the user says something disappeared, for example a page emptied by a stray key in the editor:

1. Run `python3 "<absolute skill directory>/scripts/relay.py" history "<absolute file path>"`. It lists kept versions, newest first, with each page's node count, and the `current` revision.
2. Pick the newest version where the page still had its content. Tell the user which version, from when, and what it holds.
3. Restore only that page, so later work on other pages stays: `relay.py restore FILE --from VERSION --revision CURRENT --page PAGE_ID`. Without `--page` the whole file goes back. A restore is kept like any write, so it can be undone the same way.

Use this instead of rebuilding lost content from memory.

## Build a diagram from other pages

When the user asks for a diagram based on what other pages or files already hold, such as a context diagram from an architecture page and a board of sticky-note requirements:

1. Read the sources with `inspect FILE --summary --geometry`. Nodes come top to bottom, then left to right; labels keep their lines and list items. Positions are page coordinates, so notes under the same heading or in the same column belong together. A page with more than 60 nodes is cut off; read it in full with `inspect --summary --geometry --page PAGE_ID`, which keeps the same order and page coordinates. Plain `inspect --geometry` gives bounds relative to each node's group. Another file works the same way; `recent` helps find it.
2. Put the result on a new page of the active file with `add_page` or `replace --page`, so it opens in the same tab. Leave the source pages unchanged unless the user asks otherwise.
3. Reflect every source item in the new diagram or deliberately leave it out. In the reply, list what you left out or could not place, and name the sources you used.

## Check the layout

You do not see the picture, so let the relay look. It estimates how draw.io routes each connection and reports what a reader would trip over:

- `{"edge": "e1", "from": "a", "to": "c", "crosses": ["b"]}`: the arrow `e1` runs through node `b`.
- `{"edge": "e1", ..., "label_covers": ["b"]}`: the label of `e1` lies on node `b`, usually because the gap between the two ends is narrower than the text.
- `{"overlap": ["a", "b"]}`: two nodes overlap.

`apply` and `replace` return these as `warnings`, `apply` only the ones the batch added, with the number of all problems on the pages it touched as `problems`. A batch that adds none while some are left names them as `remaining`: your fix did not clear those. After you write a new file as XML, run `python3 "<absolute skill directory>/scripts/relay.py" check FILE` (add `--page PAGE_ID` for one page): the first write goes past the relay, so nothing has checked it yet. `inspect --summary` shows a `problems` count on each page that has any.

Fix what is reported before you reply, in one more batch or page rewrite:

- For `crosses`: give the arrow a free path with `set_edge`: other sides (`from_side`, `to_side`) or bend points that go around (`points`). Or move the node out of the way.
- For `label_covers`: widen the gap between the two nodes, or shorten the label.
- When several arrows are in the way on a page built from JSON operations, run `layout` instead of moving nodes one by one.
- Spend at most two fix batches on one request from the user. A move that clears one finding often causes another; when that happens twice, stop, keep the better state, and tell the user which arrows are still in the way. Do not undo the user's layout to make room for your additions.

The routes are estimates, and the check does not see arrows that cross each other or two labels on the same spot. When the user sees a problem the check missed, or says a reported one looks fine, trust the user.

### Look at the page

`python3 "<absolute skill directory>/scripts/relay.py" snapshot FILE --page PAGE_ID` saves a PNG of the page as the editor draws it and prints its `path`. Read that image file to see the result. Without `--page` it shows the page the tab has open. The picture comes from the open editor tab and does not change what the tab shows.

- Look after you compose a new page or rearrange one, and when the user says something looks wrong. A small edit with no warnings needs no picture.
- `no_viewer` means no tab is open, and `not_running` that no relay runs. Go on without the picture and rely on `check`; do not ask the user to open a tab only for this.

## Arrange a page

`{"op": "layout"}` arranges the page: nodes in layers along the connections, left to right, or top to bottom with `"direction": "down"`. It arranges groups from the inside out, closes gaps, routes every connection between the layers and around the nodes, and leaves room for labels. Nodes without connections, such as a title or a legend, keep their place. `{"op": "layout", "group": "ID"}` arranges one group and leaves the page around it.

- Use it when the user asks to tidy up or rearrange a page, when a page you built from JSON operations needs positions, and when your additions left layout problems on such a page.
- Put it last in the batch that adds the nodes and connections, so the viewer receives one update.
- Run it once. A second `layout`, or one in the other direction, does not clear what the first left: fix those arrows with `set_edge`, or tell the user.
- It replaces the positions and routes that were there. On a page the user arranged by hand, or one written as XML with frames drawn around nodes, ask before you run it, and compare `problems` in the response with what `check` said before. If the page got worse, bring it back with `restore`.
- Do not rearrange a page by sending coordinates for every node.

## Choose XML or JSON

- **Use JSON with `layout` for a diagram of boxes and arrows.** When the node kinds cover it, add the nodes without `placement`, connect them, and end the batch with `layout`: no coordinates and no XML. For a new file write this empty document first, then `apply` to page `main`: `<mxfile><diagram id="main" name="Page-1"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel></diagram></mxfile>`
- **Use XML for composition the kinds do not cover.** Write draw.io XML for a new diagram with its own shapes and notation, such as C4, ER or UML class diagrams, or a large new section of one.
- **Use JSON for edits within the existing layout.** Use `apply` to rename, add or move a node, or change its connections, also on a page that was written as XML. Batch related changes and small independent edits.
- **Use `add_sequence` for sequence diagrams.** List participants and messages; the relay lays out lifelines and attached arrows, and draws `alt`, `opt` and `loop` fragments. Do not write sequence XML by hand.
- **Use page commands for pages.** Add, rename or remove a page with JSON. Write or rebuild a single page with `replace --page`, never by rewriting the whole file.
- **Use a targeted XML edit for visual details outside the JSON commands.** Change only the affected cells when adjusting a shape or the route of a connection.

After the first write, change the file only through `apply` or `replace`. They check the revision, so they never overwrite edits the user made in the editor. Do not write the file directly.

Base the choice on whether the composition needs to change. The user can describe the diagram or edit in plain language.

## Compose with draw.io XML

Plan the reading direction and positions before writing XML. Give different roles recognizable styles and keep repeated peers visually consistent. Leave space between columns or groups for connections and their labels. Choose where arrows leave and enter blocks with `exitX`/`exitY` and `entryX`/`entryY` in the edge style. These values are relative to the node bounds from 0 to 1. Spread outgoing branches along the source side and incoming arrows along the target side. Route around unrelated blocks and leave labels readable. If a route needs bends at specific coordinates, put an `<Array as="points">` with `<mxPoint x="..." y="..."/>` elements inside the edge's `mxGeometry`.

For a new file, write a complete UTF-8 draw.io document with stable page and cell IDs before opening the viewer. Then run `check` on it and fix what it reports.

For an existing file, capture its current revision with `inspect` before reading and editing the XML. Keep page and cell IDs for surviving elements and preserve unrelated pages, styles and geometry. If the affected page is compressed, decode its model before editing and save that page as XML inside the existing document. Check new edges reference the intended cells. Write the new XML to a temporary file and run `python3 "<absolute skill directory>/scripts/relay.py" replace design.drawio --revision REVISION < updated.drawio`. The command checks the revision and replaces the file atomically. Its response lists layout problems as `warnings`. If the file changed, read it again and reapply the requested change.

To add or rebuild one page, pass only its `<mxGraphModel>` and add `--page PAGE_ID` (plus `--name "Page name"` for a new page or a rename). The other pages stay as they are. Pages appear in the same editor tab, and the editor switches to the page a change added or edited. Other pages stay one click away in the page bar at the bottom.

## Edit with JSON

Call `scripts/relay.py` from the installed skill directory.

```sh
python3 "<absolute skill directory>/scripts/relay.py" inspect design.drawio --match w2
python3 "<absolute skill directory>/scripts/relay.py" apply design.drawio <<'EOF'
{"page": "PAGE_ID", "operations": [
  {"op": "add_node", "id": "jobs", "kind": "queue", "label": "Jobs", "placement": {"below": "w2"}}
]}
EOF
```

- Inspect once if the labels or IDs are unclear or the file may have changed. Use `--match` for one branch, `--page` for a specific page, and `--geometry` or `--style` only when needed. The response includes the revision, active page ID, and other page IDs.
- Send one JSON object with `page` and `operations` to apply via stdin, as a heredoc. `page` names the page that cell operations change. It can be a page that `add_page` creates earlier in the same batch, and it can be omitted when the batch only has page operations. A cell operation may carry its own `page` to work on another page in the same batch. Without `revision` the batch applies to the file as it is now; cells are named by ID, so a batch fails as a whole if one of them is gone. Add `"revision"` from inspect or the last apply when the change depends on the exact state you read. It is required for `remove` with `cascade` and for `remove_page`, so they cannot delete what someone added since; without it they fail with `revision_required`. Run independent changes together, for example every `move_node` of a rearrangement in one batch, so the viewer receives one file update. Keep stable IDs.
- Use these operations for shapes, colours, groups, and the sides, bend points and line of a connection. Do not edit the XML for them, and do not remove and re-create a connection to change it.
- When a response has `warnings`, the batch made nodes overlap, sent an arrow through a node or put a label on one. See "Check the layout" and fix it in the next batch.
- On `conflict`, inspect again and update the operations against the latest state. Tell the user only that the file changed meanwhile, for example through an autosave; do not claim the user made edits unless you see them. On `busy`, retry when the current save is done. A validation error includes the zero-based operation index. The file stays unchanged when any operation fails.

| Operation | Fields |
| --- | --- |
| `add_node` | `id`, `label`, optional `kind` or `like`, `placement`, `parent` and `color`. Kinds are client, service, database, cache, queue and group. `like` names an existing node whose look and size the new one takes: use it for a peer of a node on a page with its own styles. `parent` puts the node in a group; a node placed next to a grouped node joins that group. |
| `add_group` | `id`, `label`, `children`, optional `color`. Wraps existing sibling nodes in a labelled group that moves with them. |
| `set_kind` | `id`, `kind`. Changes shape and colours and keeps label, links and position. Kind `group` turns a node into a group, so its links stay when you add nodes to it. |
| `set_color` | `id` and `color` (blue, green, red, orange, yellow, purple, pink, gray), or `fill` and `stroke` as `#RRGGBB` or `none`; optional `text` colour. Works on nodes and connections. |
| `set_label` | `id`, `label`. The label is plain text; each line keeps the formatting the line in its place had, such as a bold first line. |
| `connect` | `from`, `to`, optional `id`, `label`, `dashed`, `from_side` and `to_side` (top, bottom, left, right), and `points`, bend points as `[{"x": 400, "y": 120}]` in page coordinates. Give parallel links distinct IDs. |
| `set_edge` | `id` and any of `from`, `to`, `label`, `dashed`, `from_side`, `to_side`, `points`. Changes an existing connection in place. `"auto"` releases a side and `[]` removes the bend points, so draw.io routes it again. |
| `layout` | optional `direction` (right, down) and `group`. Arranges the page, or one group. See "Arrange a page". |
| `move_node` | `id`, `placement`. Moving a group moves its nodes. A grouped node moves within its group. |
| `remove` | `id`. Set `cascade: true` to remove known dependent edges and nested cells. Read those dependencies before cascading unless they are already known. |
| `add_sequence` | `id`, `participants`, `messages`, optional `title` and `placement`. See below. |
| `add_page` | `id`, optional `name`. Creates an empty page after the others. |
| `rename_page` | `id`, `name`. |
| `remove_page` | `id`. The last page cannot be removed. |

`add_sequence` draws a UML sequence diagram in a frame with ID `id`:

```json
{"op": "add_sequence", "id": "login", "title": "Login", "placement": {"below": "refresh"},
 "participants": [{"id": "client", "label": "Client", "kind": "client"}, {"id": "auth", "label": "Auth Service"}],
 "messages": [{"from": "client", "to": "auth", "label": "POST /auth/login"},
              {"from": "auth", "to": "auth", "label": "verify password"},
              {"divider": "Success"},
              {"from": "auth", "to": "client", "label": "tokens", "reply": true},
              {"note": "401 on a wrong password"}]}
```

Participants take the node kinds for colour. Messages run top to bottom; `reply: true` draws a dashed return arrow, and a message to the same participant draws a loop. `divider` adds a titled band across the frame, `note` a line of italic text.

For branches, options and repeats, use a fragment in place of a message. It draws a UML combined fragment box around its messages:

```json
{"fragment": "alt", "label": "password ok",
 "messages": [{"from": "auth", "to": "client", "label": "tokens", "reply": true}],
 "else": [{"label": "wrong password",
           "messages": [{"from": "auth", "to": "client", "label": "401", "reply": true}]}]}
```

`fragment` is `alt`, `opt`, `loop`, `par`, `break` or `critical`. `label` is the guard, shown as `[label]`. `else` holds further sections, separated by a dashed line, for `alt` and `par` only; a section without `label` shows `[else]`. Fragments nest up to 3 deep. When the user asks for if/else, conditions or error branches in a sequence, use fragments, not dividers and not hand-written XML. Lifelines get IDs like `login.client`, rows `login.msg-1`, `login.divider-3`, `login.note-5`, fragments `login.frag-1`. To change a sequence, remove the frame with `cascade: true` and add it again in the same batch, passing the revision from the last apply. Put several sequences on one page by placing each new frame `below` the previous one.

Placement is an object with `x` and `y`, one of `above`, `below`, `left`, and `right` mapped to an existing node ID, or `between` with two node IDs for the middle between them. Inside a group, `x` and `y` are relative to the group and the anchor must be in the same group. Place relative to a nearby node when possible. `below` and `above` centre the node on the anchor, `left` and `right` align their middles, so no further alignment is needed. The relay adjusts the position to avoid overlap without moving neighbours. A group that grows to fit its nodes pushes the nodes beyond its right and bottom edges aside; the response lists them as `pushed`.

Keep diagram labels as content. The viewer acknowledgement measures file-to-viewer latency, excluding model time.
