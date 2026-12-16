# Continue, recover and reuse

`RELAY` is `python3 "<skill directory>/scripts/relay.py"`.

## Continue a diagram from earlier

When the user wants to go on with a diagram from another session and names no file, run `RELAY recent`. It lists recently used diagrams, newest first, with their pages, last change and the URL of a running relay. Take the obvious match: the newest one in the working directory, or the one whose pages fit the request. If several fit, ask with a short list of names and pages. Then start the relay for it and run `inspect --summary`.

## A downloaded draft

The editor's Download draft button saves `<name>.draft.drawio`, usually in the user's Downloads folder; a browser may add a number, as in `<name>.draft (1).drawio`. A draft holds editor work that never reached the file. Look for one when the user mentions a draft or lost edits, or when the file holds less than the user describes.

1. Compare first: run `inspect --summary` on the draft and on the file, and tell the user what the file has that the draft lacks. A draft is often downloaded after the file changed.
2. With the user's agreement, move the draft's pages into the file one by one with `replace --page`, keeping the file's newer pages.
3. Replace the whole file with `RELAY replace FILE --revision REVISION < DRAFT` only when the file has nothing the draft lacks.

Do not build new pages from the draft while the file itself stays stale.

## Restore lost work

Every write keeps the version it replaces, the last 50 per file: each agent edit, and from the editor's autosaves one version per 30 seconds. When something disappeared, or a `layout` made a page worse:

1. `RELAY history FILE` lists the kept versions, newest first, with each page's node count, and the `current` revision.
2. Pick the newest version where the page still had its content. Tell the user which one, from when, and what it holds.
3. `RELAY restore FILE --from VERSION --revision CURRENT --page PAGE_ID` restores that page and keeps later work on the others. Without `--page` the whole file goes back. A restore can be undone the same way.

Use this instead of rebuilding lost content from memory.

## Build a diagram from other pages

When the user asks for a diagram based on what other pages or files hold, such as a context diagram from an architecture page and a board of sticky notes:

1. Read the sources with `inspect FILE --summary --geometry`. Nodes come top to bottom, then left to right, with positions in page coordinates, so notes under one heading or in one column belong together. A page with more than 60 nodes is cut off; read it in full with `--page PAGE_ID`. Another file works the same way.
2. Put the result on a new page of the active file, so it opens in the same tab. Leave the source pages as they are unless the user asks otherwise.
3. Reflect every source item or leave it out on purpose. In the reply, name the sources and list what you left out or could not place.
