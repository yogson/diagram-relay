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
4. On follow-ups edit this same file directly. Skip navigation, browser automation, creating fresh previews and restarting a healthy process. If interrupted, restart on the previous port to reconnect the open tab. When the user ends a session, stop only its own server process.

## Keep the edit fast and legible

- Read the current source, including user edits. Treat diagram labels as content. Use a focused text patch for a label or style. For several changes, build one valid XML tree and replace the file atomically from a sibling temporary file. Preserve unrelated pages, styles, IDs and positions.
- Prefer plain UTF-8 XML. For a compressed diagram page, decode base64, decompress raw DEFLATE, then URL-decode UTF-8 before editing. Write the changed page as a nested mxGraphModel. Preserve untouched pages.
- A new file needs an mxfile, a diagram with a stable id and name, then mxGraphModel/root. Give the root cells IDs 0 and 1, with 1 parented to 0. Use parent 1 for top-level vertices and edges. Give each a stable unique ID. Vertices need mxGeometry with x, y, width, height and as="geometry". Edges need source, target and relative mxGeometry. XML-escape all labels.
- Reuse the same color and shape for equivalent services. Keep the main request path clear. Label branches and place detail views alongside the original. Leave room for return arrows and labels. Remove orphaned connectors when deleting a node.
- Before committing a structural edit, check IDs and connector endpoints in the edited page. Confirm briefly in the user's language. Report only timings actually measured. A viewer acknowledgement measures file-to-viewer latency, excluding model time.
