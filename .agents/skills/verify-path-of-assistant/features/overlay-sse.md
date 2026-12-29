# Overlay SSE Stream

## Sub-features
- Connect to the authenticated live overlay server-sent events stream and receive the initial `connected` payload.
- Reject unauthenticated SSE connections with HTTP `401`.

## How to get to it (user POV)
- Open `/overlay#token=<token>` in a browser (or the native WebView2 overlay window, which injects `#token=`); the frontend connects to `/api/overlay/events` using fetch-based SSE with the `X-POA-Token` header. Opening bare `/overlay` without a token stored in `sessionStorage` receives HTTP `401` and stops SSE retries.
- The main `/` workspace (`_ChatInterfaceHooks.ts`) and `ItemEquipPanel` also subscribe to `/api/overlay/events` via `connectOverlayEvents`.

## Driving it with scripts/drive.py
- Run `drive.py launch` first, then `drive.py drive overlay-sse --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, first SSE frame has `type == "connected"`, written to `<dir>/overlay-sse.json`. On unexpected HTTP errors, `drive.py` captures `ok: false` and the HTTP status in `<dir>/overlay-sse.json`.
- Negative unauthenticated rejection (`401`) is checked by `drive.py drive auth-boundaries`.

## Gotchas
- `/api/overlay/events` requires a valid `X-POA-Token` header and returns HTTP `401` without it.
- Do not use browser `EventSource` because it cannot send custom headers (`scripts/fitness_checks.py` rule `F05_frontend_sse_and_fonts` forbids `new EventSource(`, `next/font/google`, and `sendBeacon(` across `frontend/src/`).
