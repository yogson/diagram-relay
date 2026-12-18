---
name: live-diagram
description: Use Diagram Relay when the user asks for Diagram Relay, a live diagram, live edits to a draw.io architecture or flow diagram, or to continue, reopen or extend a diagram from an earlier session. Start the bundled relay and keep one file and one auto-updating editor tab across turns.
---

# Live diagram

Keep one editable .drawio file as the source for the conversation. Each change to the file appears in the same draw.io editor tab, and the editor autosaves the user's own edits to that file.

`RELAY` below stands for `python3 "<directory of this SKILL.md>/scripts/relay.py"`, with the absolute path. Write it out in each command; a shell variable holding both words does not run. This file is the whole workflow. The `reference/` folder beside it holds details for particular cases; read a file there only when its case comes up:

| Read | When |
| --- | --- |
| `reference/xml.md` | Before you write or edit draw.io XML |
| `reference/continue.md` | The user continues a diagram from earlier, has a downloaded draft, lost something, or wants a diagram built from other pages |
| `reference/relay.md` | The tab shows an error, or the user asks to stop, list or keep relays |

## Start a session

1. **Pick the file.** For an edit, use the file the user names or the one active in this conversation. For a new diagram, choose an unused descriptive name in the user's working directory and write this empty document to it: `<mxfile><diagram id="main" name="Page-1"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel></diagram></mxfile>`
2. **Start the relay.** Run `RELAY "<absolute file path>"` as a long-running background process, without `--port`. The first line of its output is the viewer URL; read it as soon as it is there, without `sleep`. If the second line starts with `Attached`, a relay already serves this file and the command has exited: use that URL.
3. **Open the editor once.** Open one tab with the URL if the host supports it, otherwise share the URL. Mention it once, not in every reply.
4. **Get oriented in an existing file.** Run `RELAY inspect FILE --summary` once: every page with its nodes as `label [id]`, nested in their groups, and its connections as `from -> to: label`. Add `--geometry` when positions matter. Use `inspect --page ID` or `--match TEXT` for the part you edit.

The relay stops by itself 30 minutes after the last tab closes. Before you share the URL again later, run the start command again: it attaches or restarts on the same port, and an open tab reconnects. When an edit result contains `"relay": "stopped"`, do the same. Edits work on the file without a relay.

## Draw and edit

Send one JSON batch on stdin:

```sh
RELAY apply design.drawio <<'EOF'
{"page": "main", "operations": [
  {"op": "add_node", "id": "api", "kind": "service", "label": "API"},
  {"op": "add_node", "id": "db", "kind": "database", "label": "Orders DB"},
  {"op": "connect", "from": "api", "to": "db", "label": "SQL"},
  {"op": "layout"}
]}
EOF
```

- **Build a new page from operations and end that batch with `layout`.** Add the nodes without `placement`, connect them, then `layout` gives every node a position and every arrow a route. This covers architecture, C4, deployment, flow, state, ER and class diagrams. Do not send coordinates for every node, and do not write XML for these.
- **Use `add_sequence` for sequence diagrams** (see "Notations"). Never write sequence XML by hand.
- **Add to a page that exists with `placement`, not `layout`.** Put a new node next to the one it belongs with (`below`, `right`, `between`) and connect it; leave the rest of the page as it is.
- **Edit in place.** Rename, recolour, add, move, connect and remove with operations, also on a page someone else drew. Batch related changes, so the viewer receives one update. Keep IDs stable.
- **Write XML only for what the operations cannot draw**, and then one page with `replace --page`, never the whole file. Read `reference/xml.md` first.
- After the first write, change the file only through `apply` and `replace`. They never overwrite what the user did in the editor. Do not write the file directly.

`page` names the page for the batch; an operation may carry its own `page`, such as one that `add_page` created earlier in the batch. Add `"revision"` from `inspect` or the last `apply` when the change depends on the exact state you read; `remove` with `cascade` and `remove_page` require it. A failed batch changes nothing and names the failing operation by its zero-based index. On `conflict`, inspect again and reapply; tell the user only that the file changed meanwhile. On `busy`, retry.

| Operation | Fields |
| --- | --- |
| `add_node` | `id`, `label`; optional `kind` or `like`, `technology`, `description`, `placement`, `parent`, `color` |
| `add_table` | `id`, `title`, `rows`; optional `placement`, `parent`, `color`. An entity with columns, or a class |
| `set_rows` | `id`, `rows`; optional `title`. Replaces the rows of a table |
| `add_group` | `id`, `label`, `children`; optional `color`. Wraps existing sibling nodes; they move with it |
| `connect` | `from`, `to`; optional `id`, `label`, `technology`, `dashed`, `relation`, `from_side`, `to_side`, `points` |
| `set_edge` | `id` and any of `from`, `to`, `label`, `dashed`, `relation`, `from_side`, `to_side`, `points`. Changes a connection in place; do not remove and re-create it |
| `set_label` | `id`, `label`. Plain text; each line keeps the formatting the line in its place had. One line renames: a `[type]` or `[protocol]` line and the description stay |
| `set_kind` | `id`, `kind`. Changes shape and colours, keeps label, links and position; `group` turns a node into a group |
| `set_color` | `id` and `color`, or `fill` and `stroke` as `#RRGGBB` or `none`; optional `text`. Nodes and connections |
| `move_node` | `id`, `placement`. A group moves with its nodes |
| `remove` | `id`; `cascade: true` also removes its connections and nested nodes |
| `layout` | optional `direction` (`right`, `down`), `group` |
| `add_sequence` | `id`, `participants`, `messages`; optional `title`, `placement` |
| `edit_sequence` | `id` and `messages`, `participants` or both; optional `after` or `before`. Adds to a sequence |
| `add_page`, `rename_page`, `remove_page` | `id`; `name` |

- **Kinds:** `client`, `service`, `database`, `cache`, `queue`, `group`; C4 `person`, `system`, `external`, `container`, `component`; flow `process`, `decision`, `terminator`; state `state`, `initial`, `final`; `note`, `text`, `title`. `like` names an existing node whose look and size the new one takes: use it for a peer on a page with its own styles.
- **`technology` and `description`** add a `[technology]` line and a smaller line under the name. On `connect`, `technology` adds `[protocol]` under the label.
- **Colours:** blue, green, red, orange, yellow, purple, pink, gray.
- **Sides** are `top`, `bottom`, `left`, `right`; in `set_edge`, `"auto"` releases one. **`points`** are bend points in page coordinates, `[{"x": 400, "y": 120}]`; `[]` removes them.
- **Placement** is `{"x": 400, "y": 120}`, one of `above`, `below`, `left`, `right` with a node ID, or `{"between": ["a", "b"]}`. The relative ones centre on the anchor and avoid overlap. A node placed next to a grouped node joins that group; `parent` names the group directly. Inside a group, `x` and `y` are relative to it. A group that grows pushes the nodes it would crowd aside and lists them as `pushed`.

## Notations

**C4.** Use the C4 kinds with `technology` and `description`; the node shows its name, `[Container: Kotlin]` and the description. Put `technology` on `connect` for the protocol. A system boundary is `add_group` around its containers. Add a `title` node, and a `note` as the legend when the user asks for one.

**Flow and state.** A flowchart is `terminator`, `process` and `decision` nodes with the branches labelled on the arrows; a state machine is `initial`, `state` and `final` (give `initial` and `final` the label `""`) with the trigger on each arrow. `"direction": "down"` suits both.

**ER and UML class.** `add_table` draws a name over rows: `{"op": "add_table", "id": "users", "title": "users", "rows": ["PK id bigint", "email varchar(255)"]}`. For a class, list attributes, then `"---"` for a line, then methods; put `«interface»` or `«abstract»` in the title. Change the rows later with `set_rows`. `relation` on `connect` or `set_edge` draws the line ends:

- crow's foot, from the "one" side to the "many" side: `one-to-many`, `zero-or-one-to-many`, `one-to-one`, `many-to-many`;
- UML: `inherits` and `implements` from the subclass to its parent, `composition` and `aggregation` from the whole to the part, `dependency` from the one that depends, `association` for a plain line; `arrow` restores the default.

**Sequence.** `add_sequence` draws a UML sequence diagram in a frame with ID `id`:

```json
{"op": "add_sequence", "id": "login", "title": "Login",
 "participants": [{"id": "client", "label": "Client", "kind": "client"}, {"id": "auth", "label": "Auth Service"}],
 "messages": [{"from": "client", "to": "auth", "label": "POST /auth/login"},
              {"from": "auth", "to": "auth", "label": "verify password"},
              {"fragment": "alt", "label": "password ok",
               "messages": [{"from": "auth", "to": "client", "label": "tokens", "reply": true}],
               "else": [{"label": "wrong password",
                         "messages": [{"from": "auth", "to": "client", "label": "401", "reply": true}]}]},
              {"divider": "Later"}, {"note": "Tokens last 5 minutes", "over": "auth"}]}
```

Messages run top to bottom; `reply: true` draws a dashed return arrow, and a message to the same participant a loop. `divider` is a titled band. `note` with `over`, one participant or a list, is a note box on those lifelines; without `over` it is a line of text. A fragment stands in place of a message and boxes its own `messages`: `alt`, `opt`, `loop`, `par`, `break` or `critical`, with `label` as the guard. `else` holds the further sections of an `alt` and the further branches of a `par`, each with its own `label`. Fragments nest up to 3 deep. Use them for conditions, error branches and repeats, not dividers. Put several sequences on one page with `"placement": {"below": "previous-frame-id"}`.

**Change a sequence in place; never remove and rebuild it or its steps.** `inspect --summary` lists the steps from top to bottom with their IDs: `auth --> client: tokens [login.msg-4]`, where `-->` is a reply. Name a step by that ID; a participant also goes by its short name, `auth`.

- **Add:** `{"op": "edit_sequence", "id": "login", "after": "login.msg-4", "messages": [...]}` puts rows, written as above, `after` or `before` a step, or at the end. `"participants": [{"id": "cache", "label": "Cache", "after": "auth"}]` adds a lifeline.
- **Wrap or move:** among those `messages`, `{"move": "login.msg-2"}` stands for a step that is there, and `{"move": ["login.msg-2", "login.msg-5"]}` for the steps from the first through the last. A fragment with `move` rows in its `messages` wraps them where they stand.
- **Add a branch:** the row `{"else": "locked out", "messages": [...]}`, placed `after` an `alt` or `par`, adds a section to it.
- **Remove:** `remove` a step, a participant (`cascade` takes its messages) or a fragment (its rows stay; `cascade` takes them too).
- **Change:** `set_label` renames a step, a participant, a guard or the title; `set_edge` sets `from`, `to` or `dashed` (a reply) of a message.

## Arrange a page

`{"op": "layout"}` arranges the page in layers along the connections, left to right, or top to bottom with `"direction": "down"`. It arranges groups from the inside out, routes each arrow around the nodes and leaves room for labels. Nodes without connections, such as a title or a note, keep their place. `"group": "ID"` arranges one group only.

- Put it last in the batch that builds a new page, and use it when the user asks to tidy up or rearrange. Do not run it on every request: an addition to a page that exists goes in with `placement`.
- On a page the user arranged in the editor (moved nodes, reconnected or reshaped arrows), it changes nothing: the reply says `"arranged": "nothing"` and lists the user's cells as `kept`. Place additions there with `placement`. When the user asks to tidy up or rearrange that page, pass `"reset": true`: it arranges the whole page, the user's changes included.
- Once per batch is enough. Running it again on the same page, or in the other direction, does not clear what the first run left; fix those arrows with `set_edge`.
- It replaces the other positions that were there. On a page the user arranged by hand, or one written as XML, ask first. If `problems` grew, bring the page back with `RELAY restore` (see `reference/continue.md`).

## Check the layout

You do not see the picture, so the relay estimates each arrow's route and reports what a reader would trip over:

- `{"edge": "e1", "from": "a", "to": "c", "crosses": ["b"]}`: the arrow runs through node `b`.
- `{"edge": "e1", ..., "label_covers": ["b"]}`: its label lies on node `b`; the gap is narrower than the text.
- `{"overlap": ["a", "b"]}`: two nodes overlap.

`apply` returns the ones a batch added as `warnings` and counts all of them on the touched pages as `problems`; `remaining` names what a fix did not clear. `replace` returns the problems of what it wrote. `RELAY check FILE [--page ID]` lists them for a file.

- For `crosses`, give the arrow a free path with `set_edge` (sides or bend points), or move the node. For `label_covers`, widen the gap or shorten the label. For several at once on a page of yours, run `layout`.
- Spend at most two fix batches on one request. Then stop, keep the better state and tell the user which arrows are still in the way. Do not undo the user's layout to make room for your additions.
- The check does not see arrows that cross each other. When the user sees a problem it missed, or says a reported one is fine, trust the user.

`RELAY snapshot FILE --page ID` saves a PNG of the page and prints its `path`; read that image to see the result. Look after you build or rearrange a page, and when the user says something looks wrong. It needs an open tab: on `no_viewer` or `not_running` go on without it, and do not ask the user to open a tab only for this.

Keep diagram labels as content.
