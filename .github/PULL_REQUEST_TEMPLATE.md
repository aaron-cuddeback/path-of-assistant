## Summary

- What does this PR change and why?

## Related Issue

- Closes #

## Type of Change

- [ ] Bug fix
- [ ] New feature / PoE 2 tool / CLI adapter
- [ ] MCP server update
- [ ] Frontend / Workspace UI
- [ ] Documentation / Website

## Verification

- [ ] Backend tests pass (`pytest -v` inside `backend/`)
- [ ] Static frontend builds cleanly (`NEXT_PUBLIC_API_URL="" npm run build` inside `frontend/`) if UI changed
- [ ] No secrets, local `.env` files, or runtime state committed (keep `backend/.env.example` template-only; never commit `.env`, `server_token`, or `sessions.db`)
- [ ] 100% ToS-safe (does not touch PoE 2 game files, process memory, or automate gameplay)
