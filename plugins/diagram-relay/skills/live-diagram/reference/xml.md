# Write and edit draw.io XML

Write XML for what the operations cannot draw: a shape or notation outside the node kinds, or a visual detail of one cell. Everything else goes through `apply`. `RELAY` is `python3 "<skill directory>/scripts/relay.py"`.

## Compose a page

Plan the reading direction and the positions before you write. Give different roles recognizable styles and keep repeated peers consistent. Leave space between columns or groups for connections and their labels.

- Choose where an arrow leaves and enters with `exitX`/`exitY` and `entryX`/`entryY` in the edge style, from 0 to 1 relative to the node. Spread outgoing branches along the source side and incoming arrows along the target side.
- Route around unrelated blocks. For bends at fixed coordinates put `<Array as="points">` with `<mxPoint x="..." y="..."/>` inside the edge's `mxGeometry`.
- Give pages and cells stable IDs. A group's members follow the group in the file.

## Add or rebuild one page

Pass the page's `<mxGraphModel>` on stdin:

```sh
RELAY replace design.drawio --revision REVISION --page PAGE_ID --name "Page name" < page.xml
```

`REVISION` comes from `inspect` or the last write. The other pages stay as they are, and the editor switches to the page. The response lists layout problems as `warnings`; fix them as SKILL.md says. Never rewrite the whole file to change one page.

## Change an existing page

Capture the revision with `inspect` before you read the XML. Keep the IDs of surviving cells and leave unrelated pages, styles and geometry alone. If the page is compressed, decode its model and save it as XML. Check that new edges name the cells you mean. If the write fails with `conflict`, read the file again and reapply the change.

For one visual detail, change only the affected cells. Most details have an operation: sides, bend points, dashes and line ends are `set_edge`; colours are `set_color`; a peer with the same look is `add_node` with `like`.

## A whole file

`RELAY replace design.drawio --revision REVISION < updated.drawio` replaces the complete document. Use it only when the user gives you a complete file, such as a draft to restore. A file you wrote yourself, past the relay, has not been checked: run `RELAY check FILE`.
