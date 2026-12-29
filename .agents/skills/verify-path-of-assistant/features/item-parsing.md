# Item Parsing

## Sub-features
- Parse copied PoE 2 item text into structured stats and weapon DPS (`POST /api/parse-item`, `raw_text` length `1..20000`).

## How to get to it (user POV)
- Paste item text directly (`Ctrl+V`) into the chat composer textarea, open the Item Paste modal (which also calls `compareOverlayItem` when a single item is parsed), or send `POST /api/parse-item` with JSON `{"raw_text": "..."}` and a valid `X-POA-Token` header.

## Driving it with scripts/drive.py
- Run `drive.py launch` first to create `<state>`, then `drive.py drive item-parsing --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, `physical_dps == 150.0` for the Dualstring Bow fixture, written to `<dir>/item-parsing.json`.

## Gotchas
- The request field is `raw_text` (`min_length=1`, `max_length=20000`), not `text` (sending `text` returns HTTP `422`).
- `POST /api/parse-item` requires `X-POA-Token` (only `/api/health` is exempt).
