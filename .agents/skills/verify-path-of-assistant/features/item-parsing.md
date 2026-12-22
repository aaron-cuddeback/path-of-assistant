# Item Parsing

## Sub-features
- Parse copied PoE 2 item text into structured stats and weapon DPS.

## How to get to it (user POV)
- Paste item text in the web UI item paste modal, or send `POST /api/parse-item` with JSON `{"raw_text": "..."}`.

## Driving it with scripts/drive.py
- Run `drive.py drive item-parsing --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, `physical_dps == 150.0` for the Dualstring Bow fixture, written to `<dir>/item-parsing.json`.

## Gotchas
- The request field is `raw_text`, not `text` (sending `text` returns HTTP `422`).
