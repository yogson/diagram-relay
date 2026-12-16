# Edit a draw.io file from the command line

The same `relay.py` command opens a live viewer, reads a page summary, and edits the original file. The plugin for Codex and Claude Code uses these commands for natural-language edits.

## Start the relay

```sh
python3 relay.py start design.drawio
```

`start` runs the relay for the file as a process of its own and returns once it answers, with `{"url": "http://127.0.0.1:PORT/", "pid": PID}`. The relay stops by itself 30 minutes after the last tab closes, or after `--idle-timeout MINUTES`; `relay.py stop FILE` stops it earlier. A file that is not there yet is created as an empty diagram, and the answer carries `"created": true`. When a relay already serves the file, the answer is its URL with `"attached": true`. On failure the answer is `{"error", "message"}` with exit code 2: `cannot_create`, `not_a_file`, or `failed` with what the relay printed. The relay's output goes to `~/.diagram-relay/logs/`. `python3 relay.py design.drawio` runs the same relay in the foreground instead and prints the URL as its first line.

## Read the graph

```sh
python3 relay.py inspect examples/service.drawio --match w2
```

Use `--match` to find labels or IDs and include their incident connections. Omit it for the full page. Use `--page PAGE_ID` to choose a page by ID. Add `--geometry` for bounds and parent IDs or `--style` for draw.io styles. The response includes the current `revision` and `page` fields.

Add `--summary` instead to outline every page at once: each page lists its nodes as `label [id]` from top to bottom, then left to right, with group members nested under their group, and counts its edges. Add `--geometry` to end each entry with `@x,y widthxheight` in page coordinates, which shows columns and clusters on a board of notes. Nodes count as one row when each starts above the middle of the row's first node, so hand-placed notes stay in row order. Each page shows up to 60 nodes; add `--page PAGE_ID` to outline that page alone and in full. `links` lists the connections as `from -> to: label` by node ID, with the same limit; a sequence diagram is one node, and `sequences` lists its participants and its rows as steps (see `add_sequence`). Use it to pick up a diagram you have not seen yet.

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

Without `revision` the batch applies to the file as it is now, and fails as a whole if a named cell is gone. Add `"revision"` from inspect or the last apply to reject the batch when the file changed at all. A batch with `remove` and `"cascade": true`, or with `remove_page`, needs `revision` and otherwise fails with `revision_required`. A successful response lists the changes and the new revision. A `warnings` array lists what the batch made worse: pairs of nodes that now overlap, and connections that now run through a node or whose label lies on one (see "Check the layout"). Problems the page already had are not repeated; `problems` counts all problems on the pages the batch touched, old and new. When a batch adds none but some are left, `remaining` names up to five of them, so a fix that did not work shows. When the file's relay was started before and ended without Ctrl+C, the response adds `"relay": "stopped"`. A failed batch returns exit status 2 and a JSON error on stdout. An operation error includes its zero-based index in the batch. The file changes only after the whole batch succeeds.

| Operation | Required fields | Optional fields |
| --- | --- | --- |
| `add_node` | `id`, `label` | `kind` or `like`, `technology`, `description`, `placement`, `parent`, `color` |
| `add_table` | `id`, `title`, `rows` | `placement`, `parent`, `color` |
| `set_rows` | `id`, `rows` | `title` |
| `add_group` | `id`, `label`, `children` | `color` |
| `set_kind` | `id`, `kind` | |
| `set_color` | `id` | `color`, `fill`, `stroke`, `text` |
| `connect` | `from`, `to` | `id`, `label`, `technology`, `dashed`, `relation`, `from_side`, `to_side`, `points` |
| `set_edge` | `id` | `from`, `to`, `label`, `dashed`, `relation`, `from_side`, `to_side`, `points` |
| `set_label` | `id`, `label` | |
| `layout` | | `direction`, `group`, `reset` |
| `move_node` | `id`, `placement` | |
| `remove` | `id` | `cascade` |
| `add_sequence` | `id`, `participants`, `messages` | `title`, `placement` |
| `edit_sequence` | `id` | `participants`, `messages`, `after`, `before` |
| `add_page` | `id` | `name` |
| `rename_page` | `id`, `name` | |
| `remove_page` | `id` | |

`page` in the request names the page for cell operations. It may be a page created by `add_page` earlier in the batch. A batch with only page operations can omit it. A cell operation may also carry its own `page`, which wins over the request's.

`add_sequence` lays out a UML sequence diagram inside a frame. Each participant has `id`, `label` and an optional node `kind`. Each message is `{"from", "to", "label", "reply"}`, `{"divider": "text"}`, `{"note": "text"}` or a fragment `{"fragment", "label", "messages", "else"}`. A fragment (`alt`, `opt`, `loop`, `par`, `break`, `critical`) draws a UML combined fragment box with the guard `[label]` around its messages. `else` is a list of `{"label", "messages"}` sections for `alt` and `par`, separated by dashed lines. Fragments nest up to 3 deep. The other sections of an `alt` without a `label` show `[else]`; the branches of a `par` need none. A note with `"over"`, one participant ID or a list of them, is a note box on those lifelines; without it the note is a line of text across the frame. Arrows are attached to the lifelines, so they follow when a lifeline moves in the editor. Neighbouring lifelines stand 180 px apart, and further where a label between them needs the room, so one long label widens only the lifelines it spans. Remove the frame with `"cascade": true` to remove the whole sequence.

A sequence is changed in place. The relay reads the frame back from its cells, the lifelines from left to right and the rows from top to bottom, so the order the user set in the editor counts; then it lays the frame out again. The rows that were there keep their cells and their styling.

- `edit_sequence` adds to the sequence with ID `id`. `messages` are rows in the format of `add_sequence`; they go to the end, or `after` or `before` the row with that ID: a message, a note, a divider or a fragment. The ID of the line that opens an `else` section also works: `after` it puts the rows first in that section, `before` it last in the section above. `participants` adds lifelines, each with `id`, `label`, optional `kind` and optional `after` or `before` naming the participant it stands next to; without those it goes to the right end. The result lists the IDs of the new cells as `added`.
- In the `messages` of `edit_sequence`, `{"move": "ID"}` stands for a row that is there and `{"move": ["FIRST", "LAST"]}` for the rows of one section from the first through the last. They leave their place and go where the `move` row stands, with their cells; a fragment moves with what is in it. A new fragment whose `messages` are `move` rows wraps those rows: without `after` or `before` it goes where the first of them was. A `move` row at the top of `messages` needs `after` or `before`.
- The row `{"else": "label", "messages": [...]}` opens a new section of an `alt` or `par`. Placed `after` the fragment, it becomes the last section. Placed after or before a row inside a section, it ends that section there, and the rows that followed go into the new one after its `messages`. Rows after it in the same request go into the new section.
- `remove` on a row removes it and moves the rows below up. A section left empty goes with its last row, and a fragment with its last section. Removing a fragment keeps the rows in it; with `cascade` they go too. Removing a participant needs `cascade` when it has messages and also removes the notes over it alone.
- `set_label` renames a message, a participant, a guard or the frame, and `set_edge` changes the ends of a message with `from` and `to`, or makes it a reply with `dashed`. Participants may be named without the frame's prefix. The frame is laid out again, so a longer label gets room.

`inspect --summary` shows a sequence as one node and lists it under `sequences` with its `participants` and `steps`, one line per row with its ID in brackets: `client -> auth: POST /login [login.msg-1]`, `auth --> client: tokens [login.msg-4]` for a reply, `alt [password ok] [login.frag-1]`, `else [wrong password] [login.frag-1-else-1]` and `end` around indented rows, `== Later == [login.divider-7]` and `note over auth: text [login.note-8]`.

Node kinds are `client`, `service`, `database`, `cache`, `queue`, and `group`, and for the notations architects draw: C4 `person`, `system`, `external`, `container` and `component`; flowchart `process`, `decision` and `terminator`; state machine `state`, `initial` and `final`; and `note`, `text` and `title`. With `technology` or `description`, or with a C4 kind, a node's label has up to three lines: the name in bold, what it is in brackets (`[Container: Kotlin]`, or the technology alone for other kinds) and the description in a smaller font. `technology` on `connect` adds `[protocol]` under the label.

`add_table` draws a name over a list of rows, for an entity with its columns or a class with attributes and methods; a row `"---"` draws a line. `set_rows` replaces the rows, and the name with `title`, and the box takes the height they need. `relation` on `connect` and `set_edge` sets the line ends: crow's-foot `one-to-one`, `one-to-many`, `zero-or-one-to-many` and `many-to-many`; UML `inherits`, `implements`, `dependency`, `composition`, `aggregation` and `association`; `arrow` restores the default arrow. A relation sets the whole line, so give `dashed` with it when a relation that is not dashed should be. A group is a labelled container: nodes inside it move with it and use coordinates relative to it. `add_group` wraps existing sibling nodes in a new group at their top-left corner. `add_node` with `parent`, or with a placement next to a grouped node, adds a node to a group. `set_kind` changes a node's shape and colours and keeps its label, links and position; kind `group` turns it into a group. A group grows to fit its nodes and pushes aside the nodes beyond its right and bottom edges that it would come closer to than 32 px, and those in turn; nodes with room to spare stay. `set_color` takes a named `color` (`blue`, `green`, `red`, `orange`, `yellow`, `purple`, `pink`, `gray`), or `fill` and `stroke` as `#RRGGBB` or `none`, and an optional `text` colour. `from_side` and `to_side` on `connect` fix where an arrow leaves and enters (`top`, `bottom`, `left`, `right`), and `points` lists bend points as `{"x", "y"}` in page coordinates. `set_edge` changes an existing connection in place: its ends, label, `dashed`, sides and bend points; give at least one. There `"auto"` releases a side and an empty `points` removes the bend points. `add_node` with `like` copies the style and size of an existing node, so a new peer matches a page that has its own look. A response lists nodes that an operation moved aside to make room as `pushed`.

`layout` arranges the nodes of a page in layers along its connections, to the `right` (default) or `down`. A node that feeds others comes before them, a cycle keeps the order the nodes have now, and each connection is shortened where the graph allows, so a queue sits next to the workers it feeds. Connections leave and enter on the sides that face the next layer, spread along the side; one that skips a layer gets bend points through a lane beside the nodes there. The gap between two layers fits the widest label. Groups are arranged first, from the inside out, and resized to their content; members without connections among them are stacked in the order they have, four to a column. A box drawn around other nodes moves with them as one unit. Parts that no connection joins are stacked in the order they have. Nodes without connections stay where they are and only shift by what the arranged part grew or shrank. `"group": "ID"` arranges that group alone. A second `layout` of an unchanged page changes nothing.

`layout` keeps what the user arranged in the editor. Nodes added, moved or resized there, and connections added, reconnected or given other sides or bend points there, since the agent's last write are the user's; a page drawn in the editor is the user's as a whole. On a page with any of them, `layout` (with or without `group`) changes nothing and returns `"arranged": "nothing"` with the user's cells as `kept`. These cells stay the user's across later batches, on every page, until a `layout` with `"reset": true` arranges the whole page again; `reset` does not take `group`. A whole file or page written with `replace`, `restore`, `add_page` or after `remove_page` starts over: none of it is the user's, and an ID the agent removes and reuses names the agent's cell. The relay tells the editor's saves from the agent's by what the agent last wrote, kept in `~/.diagram-relay/history/`; without that record nothing is kept.

New nodes go on a drawing layer unless they join a group. Use `{"x": 400, "y": 120}` for exact coordinates or `{"below": "worker"}` for the nearest free slot below an anchor. Other directions are `above`, `left`, and `right`. `{"between": ["a", "b"]}` puts the node in the middle between two others; it does not make room, so a narrow gap shows up as an overlap warning. Existing nodes keep their positions. Explicit coordinates can overlap existing shapes. Edge routing uses draw.io's normal routing.

Labels are plain text. When one replaces an HTML label, each line keeps the inline formatting that wrapped the whole line in its place, such as a bold title over a plain description; a line with mixed formatting, and lines beyond the old ones, come out plain. New cells are written after their parent and its other members, the order draw.io itself keeps, so the editor's next save does not reorder the file. A removal with connected edges or child cells requires removing those cells explicitly or specifying `"cascade": true`. Inspect the affected cells first if you need to keep some of them.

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
