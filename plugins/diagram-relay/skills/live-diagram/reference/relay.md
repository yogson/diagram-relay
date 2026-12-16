# The relay and the tab

`RELAY` is `python3 "<skill directory>/scripts/relay.py"`. The start command is `RELAY start FILE`.

## What the tab says

- **"Relay not responding"**: the editor could not reach the relay while saving. Run the start command again. If it answers `"attached": true`, the relay is alive but broken, for example because a plugin update removed its files: run `RELAY stop FILE`, then the start command. The tab reconnects and saves its draft by itself only when the relay comes back on its previous port. If the new URL has another port, ask the user to download the draft in the old tab before opening the new one.
- **"Could not write the file"**: the relay works but the file cannot be written. Check its permissions and free space; do not restart.
- **"File changed on disk · draft not saved"**: the tab holds edits made against an older version of the file. Ask the user to choose: Download draft keeps those edits as a file (see `reference/continue.md`), Reload file drops them.
- **"Relay stopped"**: run the start command again; the tab reconnects.

A `snapshot` that answers `stale` means the tab is in one of these states.

## Lifecycle

The relay stops by itself 30 minutes after the last editor tab closes, or 30 minutes after start if no tab ever connects. An open tab keeps it alive, so the user can go on drawing after the conversation ends. You do not need to stop it when the work is done.

- The start command reuses the port the file had before, so do not pass `--port`. Another session's relay for the same file is shared: the command answers with its URL and `"attached": true`.
- `RELAY running` lists the relays that run, with file, URL and number of open tabs. `RELAY stop FILE` stops one and `RELAY stop --all` stops all. Do this when the user asks or a relay is broken.
- Pass `--idle-timeout MINUTES` to the start command, or `0` to never stop, only when the user asks.
- A start that answers `"error": "failed"` carries what the relay said in `message`. Where a detached process cannot run, run `RELAY FILE` as a long-running background process instead; the first line of its output is the URL.

## Offline

The viewer passes the XML to the draw.io frame at embed.diagrams.net. If the user needs to work fully offline, edit the file only and explain that limit.
