# Auth Boundaries

## Sub-features
- Reject unauthenticated and invalid-token API requests (`GET /api/passive-tree/layout`) with HTTP `401`.
- Reject unauthenticated SSE connections (`GET /api/overlay/events`) with HTTP `401`.
- Reject non-loopback `Host` headers and cross-origin `Origin` headers on `GET /api/health` with HTTP `403`.
- Confirm disabled in-app updater route `POST /api/update` returns HTTP `410` even with a valid token.

## How to get to it (user POV)
- Every browser session, overlay window, and local helper script must present the per-launch `X-POA-Token` from `backend/data/server_token` (or `POA_TOKEN_FILE`) to a matching loopback origin.
- Browser pages from external domains and DNS-rebinding hostnames are blocked before route handlers run.

## Driving it with scripts/drive.py
- Run `drive.py drive auth-boundaries --state-file <state> --evidence-dir <dir>`.
- Expected result: all six probes pass (`missing_token_api: 401`, `bad_token_api: 401`, `missing_token_sse: 401`, `evil_host_header: 403`, `cross_origin_header: 403`, `disabled_updater: 410`), saved to `<dir>/auth-boundaries.json`.

## Gotchas
- `GET /api/health` is exempt from `X-POA-Token`, but it is still protected by the loopback `Host` and `Origin` middleware.
- `POST /api/update` enforces `require_auth` before returning HTTP `410` (missing token returns `401`; valid token returns `410`).
- Use a raw HTTP connection when testing spoofed `Host` headers because `urllib` normalizes `Host` in some paths.
