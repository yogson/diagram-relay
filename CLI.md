# Edit a draw.io file from the command line

The same `relay.py` command opens a live viewer, reads a page summary, and edits the original file. The plugin for Codex and Claude Code uses these commands for natural-language edits.

## Read the graph

```sh
python3 relay.py inspect examples/service.drawio --match w2
```

Use `--match` to find labels or IDs and include their incident connections. Omit it for the full page. Use `--page PAGE_ID` to choose a page by ID. Add `--geometry` for bounds and parent IDs or `--style` for draw.io styles. The response includes the current `revision` and `page` fields.

## Apply one batch

Copy the revision and page from that response into a file called `patch.json`.

```json
{
  "revision": "paste-the-revision-from-inspect",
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

A successful response lists the changes and includes a new revision for the next batch. A failed batch returns exit status 2 and a JSON error on stdout. An operation error includes its zero-based index in the batch. The file changes only after the whole batch succeeds.

| Operation | Required fields | Optional fields |
| --- | --- | --- |
| `add_node` | `id`, `label` | `kind`, `placement` |
| `connect` | `from`, `to` | `id`, `label`, `dashed` |
| `set_label` | `id`, `label` | |
| `move_node` | `id`, `placement` | |
| `remove` | `id` | `cascade` |
| `add_sequence` | `id`, `participants`, `messages` | `title`, `placement` |
| `add_page` | `id` | `name` |
| `rename_page` | `id`, `name` | |
| `remove_page` | `id` | |

`page` in the request names the page for cell operations. It may be a page created by `add_page` earlier in the batch. A batch with only page operations can omit it.

`add_sequence` lays out a UML sequence diagram inside a frame. Each participant has `id`, `label` and an optional node `kind`. Each message is `{"from", "to", "label", "reply"}`, `{"divider": "text"}` or `{"note": "text"}`. Arrows are attached to the lifelines, so they follow when a lifeline moves in the editor. Remove the frame with `"cascade": true` to remove the whole sequence.

Node kinds are `client`, `service`, `database`, `cache`, and `queue`. New nodes go on a drawing layer. Use `{"x": 400, "y": 120}` for exact coordinates or `{"below": "worker"}` for the nearest free slot below an anchor. Other directions are `above`, `left`, and `right`. Existing nodes keep their positions. Explicit coordinates can overlap existing shapes. Edge routing uses draw.io's normal routing.

Labels are plain text. When one replaces an HTML label, its markup is reset. A removal with connected edges or child cells requires removing those cells explicitly or specifying `"cascade": true`. Inspect the affected cells first if you need to keep some of them.

CLI writes and browser autosave share a per-file lock. A `conflict` means the file changed since the requested revision. Inspect again before retrying. Other applications can write without taking the lock. Read and rename work on grouped and wrapped nodes. Relative placement and moving currently operate on drawing layers.

Compressed pages are supported. Editing one writes that page as XML and preserves the other page contents. The existing viewer keeps watching the same file.

## Replace the diagram XML

Copy the revision from `inspect` before editing the XML. Pass the complete updated document on stdin.

```sh
python3 relay.py replace examples/service.drawio --revision "$revision" < updated.drawio
```

The command checks the revision and writes the document atomically. It returns the resulting revision as JSON.

To replace or add one page, pass that page's `<mxGraphModel>` and name the page. The other pages are kept.

```sh
python3 relay.py replace examples/service.drawio --revision "$revision" --page login --name "Login" < login.xml
```
