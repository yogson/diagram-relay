# Edit a draw.io file from the command line

The same `relay.py` command opens a live viewer, reads a page summary, and edits the original file. The plugin for Codex and Claude Code uses these commands for natural-language edits.

## Read the graph

```sh
python3 relay.py inspect examples/service.drawio --match w2
```

Use `--match` to find labels or IDs and include their incident connections. Omit it for the full page. Use `--page PAGE_ID` to choose a page by ID. Add `--geometry` for bounds and parent IDs or `--style` for draw.io styles. The response includes the current `revision` and `page` fields.

Add `--summary` instead to outline every page at once: each page lists its nodes as `label [id]` from top to bottom, then left to right, with group members nested under their group, and counts its edges. Add `--geometry` to end each entry with `@x,y widthxheight` in page coordinates, which shows columns and clusters on a board of notes. Nodes count as one row when each starts above the middle of the row's first node, so hand-placed notes stay in row order. Each page shows up to 60 nodes; add `--page PAGE_ID` to outline that page alone and in full. Use it to pick up a diagram you have not seen yet.

Labels keep their line breaks. In HTML labels, paragraphs and list items become separate lines, and list items start with `- `. `--match` ignores line breaks.

## Check the layout

```sh
python3 relay.py check examples/service.drawio
python3 relay.py check examples/service.drawio --page service-architecture
```

Lists what a reader would trip over on each page, for an agent that edits the file without seeing it. The response has `clean` and, per page, `problems`:

- `{"edge": "e1", "from": "a", "to": "c", "crosses": ["b"]}`: the connection runs through node `b`.
- `{"edge": "e1", "from": "a", "to": "c", "label_covers": ["b"]}`: its label lies on node `b`.
- `{"overlap": ["a", "b"]}`: two nodes overlap. A box that fully contains another, such as a panel behind nodes, does not count.

Each page lists up to 20 problems; `more` counts the rest. The command estimates the route of each connection from the node boxes, its `exitX`/`exitY` and `entryX`/`entryY` sides and its bend points: straight lines for plain connections, and for orthogonal ones a bend in the gap between nodes in a row or column, or one corner between nodes placed diagonally. It does not render the page, so treat a finding as a place to look. Groups and other boxes that hold nodes are not obstacles, and sequence diagrams made by `add_sequence` are skipped.

`apply` reports the problems a batch added in `warnings`, and `replace` those of the page or file it wrote. `inspect --summary` adds a `problems` count to each page that has any.

## Take a picture of a page

```sh
python3 relay.py snapshot examples/service.drawio --page service-architecture --out page.png
```

Saves a PNG of the page as the editor draws it, for an agent to look at, and prints `path`, `page` and `bytes` as JSON. Without `--page` it is the page the tab shows; without `--out` the file goes to `diagram-relay-snapshots` in the temporary folder. The relay passes the request to an open editor tab, which waits until it shows the latest file, exports the page and hands the picture back; the tab stays on the page it shows. A failure returns exit status 2 and a JSON error: `not_running` when no relay serves the file, `no_viewer` when no tab is open, `unknown_page`, or `timeout` when the tab does not answer within 20 seconds, for example while it loads.

## Find a recent diagram

```sh
python3 relay.py recent
```

Lists up to 10 recently used diagrams that still exist, newest first, with their page names, last change and the link of a relay that serves them (`null` when none runs). Add `--all` for the whole list of 50.

## Running relays

A relay stops by itself once no editor tab has been open for 30 minutes, counting from start when no tab ever connects. Set `--idle-timeout MINUTES` when starting it to change that, or `0` to keep it until Ctrl+C. An idle stop prints `Stopped: no tab was open …`; run the same command to bring it back on the same port. Running the start command against a live relay also restarts its idle timer, so the URL it prints stays valid for a tab to open.

```sh
python3 relay.py running
```

Lists relays that answer for their file, with `path`, `url`, `pid` and `viewers`, the number of open tabs. It checks each file's remembered port and, on macOS and Linux, every port a `relay.py` process listens on (found with `lsof`), so a second relay for the same file started with `--port 0` shows up too. Without `lsof` only remembered ports are checked. Relays that use another `DIAGRAM_RELAY_HOME` are left out.

## Stop a relay

```sh
python3 relay.py stop design.drawio
python3 relay.py stop --all
```

Stops the relay that serves this file, for example one that is alive but fails to save. It checks that the relay on the file's remembered port serves this very file and stops that process. Relays from before 0.8.1 do not report their process ID; the command then looks for a `relay.py` process listening on the port with `lsof`, and otherwise asks you to stop it by hand. `--all` stops every relay that `running` lists. The response is JSON with `stopped`, and `status` (`not_running`, `manual` or `still_running`) when nothing was stopped.

## Apply one batch

Copy the page from that response into a file called `patch.json`.

```json
{
  "page": "service-architecture",
  "operations": [
    {"op": "add_node", "id": "jobs", "kind": "queue", "label": "Job queue", "placement": {"below": "w2"}},
    {"op": "connect", "from": "w2", "to": "jobs", "label": "Jobs"}
  ]
}
```

```sh
python3 relay.py apply examples/service.drawio < patch.json
```

Without `revision` the batch applies to the file as it is now, and fails as a whole if a named cell is gone. Add `"revision"` from inspect or the last apply to reject the batch when the file changed at all. A batch with `remove` and `"cascade": true`, or with `remove_page`, needs `revision` and otherwise fails with `revision_required`. A successful response lists the changes and the new revision. A `warnings` array lists what the batch made worse: pairs of nodes that now overlap, and connections that now run through a node or whose label lies on one (see "Check the layout"). Problems the page already had are not repeated; `problems` counts all problems on the pages the batch touched, old and new. When the file's relay was started before and ended without Ctrl+C, the response adds `"relay": "stopped"`. A failed batch returns exit status 2 and a JSON error on stdout. An operation error includes its zero-based index in the batch. The file changes only after the whole batch succeeds.

| Operation | Required fields | Optional fields |
| --- | --- | --- |
| `add_node` | `id`, `label` | `kind`, `placement`, `parent`, `color` |
| `add_group` | `id`, `label`, `children` | `color` |
| `set_kind` | `id`, `kind` | |
| `set_color` | `id` | `color`, `fill`, `stroke`, `text` |
| `connect` | `from`, `to` | `id`, `label`, `dashed`, `from_side`, `to_side` |
| `set_label` | `id`, `label` | |
| `move_node` | `id`, `placement` | |
| `remove` | `id` | `cascade` |
| `add_sequence` | `id`, `participants`, `messages` | `title`, `placement` |
| `add_page` | `id` | `name` |
| `rename_page` | `id`, `name` | |
| `remove_page` | `id` | |

`page` in the request names the page for cell operations. It may be a page created by `add_page` earlier in the batch. A batch with only page operations can omit it. A cell operation may also carry its own `page`, which wins over the request's.

`add_sequence` lays out a UML sequence diagram inside a frame. Each participant has `id`, `label` and an optional node `kind`. Each message is `{"from", "to", "label", "reply"}`, `{"divider": "text"}`, `{"note": "text"}` or a fragment `{"fragment", "label", "messages", "else"}`. A fragment (`alt`, `opt`, `loop`, `par`, `break`, `critical`) draws a UML combined fragment box with the guard `[label]` around its messages. `else` is a list of `{"label", "messages"}` sections for `alt` and `par`, separated by dashed lines. Fragments nest up to 3 deep. Arrows are attached to the lifelines, so they follow when a lifeline moves in the editor. Remove the frame with `"cascade": true` to remove the whole sequence.

Node kinds are `client`, `service`, `database`, `cache`, `queue`, and `group`. A group is a labelled container: nodes inside it move with it and use coordinates relative to it. `add_group` wraps existing sibling nodes in a new group at their top-left corner. `add_node` with `parent`, or with a placement next to a grouped node, adds a node to a group. `set_kind` changes a node's shape and colours and keeps its label, links and position; kind `group` turns it into a group. A group grows to fit its nodes and pushes the nodes beyond its right and bottom edges aside. `set_color` takes a named `color` (`blue`, `green`, `red`, `orange`, `yellow`, `purple`, `pink`, `gray`), or `fill` and `stroke` as `#RRGGBB` or `none`, and an optional `text` colour. `from_side` and `to_side` on `connect` fix where an arrow leaves and enters (`top`, `bottom`, `left`, `right`).

New nodes go on a drawing layer unless they join a group. Use `{"x": 400, "y": 120}` for exact coordinates or `{"below": "worker"}` for the nearest free slot below an anchor. Other directions are `above`, `left`, and `right`. Existing nodes keep their positions. Explicit coordinates can overlap existing shapes. Edge routing uses draw.io's normal routing.

Labels are plain text. When one replaces an HTML label, its markup is reset. A removal with connected edges or child cells requires removing those cells explicitly or specifying `"cascade": true`. Inspect the affected cells first if you need to keep some of them.

CLI writes and browser autosave share a per-file lock. A `conflict` means the file changed since the requested revision. Inspect again before retrying. Other applications can write without taking the lock. Read and rename work on grouped and wrapped nodes. Relative placement and moving work on drawing layers and inside groups.

Compressed pages are supported. Editing one writes that page as XML and preserves the other page contents. The existing viewer keeps watching the same file.

## Restore an earlier version

Every write keeps the version it replaces, the last 50 per file, in `~/.diagram-relay/history/`. That covers `apply`, `replace` and `restore`; editor autosaves keep at most one version per 30 seconds, the state before each burst of drawing, so editing does not push out the version before an accident.

```sh
python3 relay.py history examples/service.drawio
python3 relay.py restore examples/service.drawio --from "$version" --revision "$current" --page flow
```

`history` lists kept versions, newest first, with their pages and node counts, and the `current` revision; add `--all` for all of them. `restore` writes a kept version back against the current revision, like `replace`. `--from` takes a revision or at least its first 8 characters. With `--page` only that page is restored and the other pages stay as they are.

## Replace the diagram XML

Copy the revision from `inspect` before editing the XML. Pass the complete updated document on stdin.

```sh
python3 relay.py replace examples/service.drawio --revision "$revision" < updated.drawio
```

The command checks the revision and writes the document atomically. It returns the resulting revision as JSON, with the layout problems of what it wrote as `warnings` (up to 20, and `more_warnings` for the rest).

To replace or add one page, pass that page's `<mxGraphModel>` and name the page. The other pages are kept.

```sh
python3 relay.py replace examples/service.drawio --revision "$revision" --page login --name "Login" < login.xml
```
