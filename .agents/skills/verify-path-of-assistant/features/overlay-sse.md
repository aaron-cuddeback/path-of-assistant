# Overlay SSE Stream

## Sub-features
- Connect to the authenticated live overlay server-sent events stream and receive the initial `connected` payload.
- Reject unauthenticated SSE connections with HTTP `401`.

## How to get to it (user POV)
- Open `/overlay` in a browser or WebView2 overlay window; the frontend connects to `/api/overlay/events` using fetch-based SSE with the `X-POA-Token` header.

## Driving it with scripts/drive.py
- Run `drive.py drive overlay-sse --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, first SSE frame has `type == "connected"`, written to `<dir>/overlay-sse.json`.
- Negative unauthenticated rejection (`401`) is checked by `drive.py drive auth-boundaries`.

## Gotchas
- `/api/overlay/events` requires a valid `X-POA-Token` header and returns HTTP `401` without it.
- Do not use browser `EventSource` because it cannot send custom headers (`scripts/fitness_checks.py` rule `F05_frontend_sse_and_fonts` forbids `new EventSource(`).
