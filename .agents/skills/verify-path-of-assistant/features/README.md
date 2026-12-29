# Feature Map

This directory maps verified user-facing surfaces for Path of Assistant.

- [auth-boundaries.md](auth-boundaries.md) enforces loopback `Host`/`Origin` (including exact port), `X-POA-Token` auth (`401`/`403`), and disabled updater routes (`410`).
- [passive-tree.md](passive-tree.md) loads the passive skill tree layout endpoint (`GET /api/passive-tree/layout`).
- [item-parsing.md](item-parsing.md) parses Ctrl+C item text (`POST /api/parse-item`).
- [overlay-sse.md](overlay-sse.md) streams authenticated overlay events (`GET /api/overlay/events`).
- [mcp-tools.md](mcp-tools.md) runs the standalone stdio MCP server (`backend/mcp_server.py`, 18 tools).
- [web-ui.md](web-ui.md) serves the offline static web UI routes (`/` and `/overlay`) and lists verified selectors.

Unmapped routes (`GET/PUT /api/settings`, `/api/sessions`, `/api/chat`, `/api/build-guide`, `/api/squire`, `/api/pob/*`) are covered by backend/frontend unit and integration tests plus interactive browser UI checks rather than `drive.py`.
