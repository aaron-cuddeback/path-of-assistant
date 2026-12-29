# Passive Skill Tree

## Sub-features
- Load PoE 2 v1.0 passive skill tree drawable layout (`4,500` main-tree nodes and non-empty `edges` with `version == "1_0"`).

## How to get to it (user POV)
- On `/`, `buildStageOpen` defaults to `false`, so click `Open Passive Tree` (or open `Build panel` / `Show build` first) to reveal the `Passive Tree` tab and canvas.
- Direct queries to `GET /api/passive-tree/layout` require a valid `X-POA-Token` header.

## Driving it with scripts/drive.py
- Run `drive.py launch` first, then `drive.py doctor` (verifies `/api/health` reports `5443` total nodes and unauthenticated `/api/passive-tree/layout` returns `401`), then `drive.py drive passive-tree --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, `version == "1_0"`, `node_count == 4500`, and `edge_count > 0`, written to `<dir>/passive-tree.json`.

## Gotchas
- `backend/data/tree.json` holds `5,443` total nodes, all with `x`/`y` coordinates (`missing_xy = 0`); `_is_drawable_passive_node` in `backend/app/_main_catalog.py` filters to `4,500` drawable nodes by excluding `434` `isOnlyImage` and `509` `ascendancyName` nodes. `/api/health` reports all `5,443`. Never mutate `tree.json` during tests.
