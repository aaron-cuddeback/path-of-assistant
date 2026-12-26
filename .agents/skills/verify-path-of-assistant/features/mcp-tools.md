# Stdio MCP Tools

## Sub-features
- Initialize JSON-RPC session over stdio, list all 18 tools, and call `poe2_tree_search`.

## How to get to it (user POV)
- Launch `backend/mcp_server.py` from an MCP client using stdio transport.

## Driving it with scripts/drive.py
- Run `drive.py drive mcp-tools --state-file <state> --evidence-dir <dir>`.
- Expected result: `tool_count == 18` and `search_is_error == false`, written to `<dir>/mcp-tools.json`.

## Gotchas
- `poe2_parse_items` requires `raw_text`, not `items`. Live `poe2wiki.net` calls may return HTTP `403` from datacenter IPs.
