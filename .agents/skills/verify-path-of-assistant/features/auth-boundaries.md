# Auth Boundaries

## Sub-features
- Rotate a fresh 64-hex-char per-launch token (`backend/data/server_token` or `POA_TOKEN_FILE`) with owner-only permissions (`0o600` on POSIX, current-user DACL on Windows), and remove it on shutdown if unchanged.
- Reject unauthenticated and invalid-token API requests (`GET /api/passive-tree/layout`) with HTTP `401`.
- Reject unauthenticated SSE connections (`GET /api/overlay/events`) with HTTP `401`.
- Reject non-loopback `Host`, cross-origin `Origin`, wrong-port loopback `Origin`, and duplicate `Host`/`Origin` headers on `GET /api/health` with HTTP `403`.
- Confirm disabled in-app updater routes `POST /api/update`, `POST /api/update/restart`, and `POST /api/update/on-close` (called by the browser via `authFetch` with `keepalive: true`, not unauthenticated `sendBeacon`) return HTTP `410` with a valid token (`GET /api/update/status` reports `status: "disabled"`).

## How to get to it (user POV)
- Every browser session, overlay window, and local helper script must present the per-launch `X-POA-Token` from `backend/data/server_token` (or `POA_TOKEN_FILE`) to a matching loopback origin and port.
- Browser pages from external domains, wrong loopback ports, and DNS-rebinding hostnames are blocked before route handlers run.

## Driving it with scripts/drive.py
- Run `drive.py launch` first, then `drive.py doctor` (checks `token_mode_ok` equals `true`, verifying `0o600` on POSIX), then `drive.py drive auth-boundaries --state-file <state> --evidence-dir <dir>`.
- Expected result: all 9 probes pass (`missing_token_api: 401`, `bad_token_api: 401`, `missing_token_sse: 401`, `evil_host_header: 403`, `cross_origin_header: 403`, `wrong_port_origin: 403`, `disabled_updater: 410`, `disabled_updater_restart: 410`, `disabled_updater_on_close: 410`), saved to `<dir>/auth-boundaries.json`.

## Gotchas
- `GET /api/health` is exempt from `X-POA-Token`, but it is still protected by the loopback `Host` and exact-port `Origin` middleware (including duplicate-header rejection).
- Disabled updater `POST` routes enforce `require_auth` before returning HTTP `410` (missing token returns `401`; valid token returns `410`).
- Use a raw HTTP connection when testing spoofed `Host` headers because `urllib` normalizes `Host` in some paths.
