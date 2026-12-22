# ADR 0002. Gemini-only MCP chat with zero shell runners

## Status

Accepted.

## Context

Nine upstream CLI subprocess runners inherited full `os.environ`, and seven passed explicit auto-approve bypass flags or `OPENCODE_PERMISSION`. Prompt injection in copied PoE 2 items or wiki pages could execute arbitrary shell commands.

## Decision

Delete all nine CLI runners and unused `anthropic>=0.49.0`. Call Google Gemini 3.x models directly over HTTPS with the existing `httpx` client using `x-goog-api-key`, and restrict tool execution strictly to the 17 PoE 2 tools in `backend/mcp_server.py` under `env_scrub.py`.

## Consequences

Zero shell auto-approval flags or raw `os.environ` spreads remain in application code. The `gemini-2.5-flash` model returned HTTP `404` during live probing, so only verified Gemini 3.x models are allowlisted. Keychain storage for `gemini_api_key` is deferred to Issue #3.
