# Passive Skill Tree

## Sub-features
- Load PoE 2 v1.0 passive tree layout with all 5,422 nodes.

## How to get to it (user POV)
- Open the main app at `/` and click the passive tree tab, or query `GET /api/passive-tree/layout`.

## Driving it with scripts/drive.py
- Run `drive.py drive passive-tree --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, `node_count == 4481`, written to `<dir>/passive-tree.json`.

## Gotchas
- Returns layout-positioned nodes (`4481`) from `backend/data/tree.json`, whereas `/api/health` reports total nodes (`5422`); never mutate `tree.json` during tests.
