# CLAUDE.md — PoE 2 Build & Mechanics Oracle

See [`AGENTS.md`](AGENTS.md) for the full architecture map and commands, [`SETUP.md`](../../SETUP.md) for full Hybrid Workspace setup, and [`mcp-setup.md`](../../mcp-setup.md) for MCP Server setup.

## Claude Code Skill
Use [`.claude/skills/poe2-oracle/SKILL.md`](.claude/skills/poe2-oracle/SKILL.md) whenever working with PoE 2 passive tree pathing, wiki/Cargo lookups, PoB2 imports, or item DPS parsing.

## Core Rules
- This repo runs locally via a user-selected CLI (`agy`, `codex`, `claude`, or `opencode` via `CLI_PROVIDER` in `.env` under `backend/`) and free local PoE 2 engines — during setup, always follow [`SETUP.md`](../../SETUP.md) and ask the user which CLI runtime they want to use.
- Always run backend pytest (`backend/.venv/Scripts/pytest.exe -v` on Windows or `backend/.venv/bin/pytest -v` on macOS/Linux) after editing `backend/`.
- Rebuild the static frontend (`NEXT_PUBLIC_API_URL="" npm run build` in `frontend/`) after editing `frontend/` so the single-server desktop app serves the updated UI.
- Never commit `.env` in `backend/` or `backend/data/sessions.db`.
