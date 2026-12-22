# Overlay SSE Stream

## Sub-features
- Connect to live overlay server-sent events stream and receive initial `connected` payload.

## How to get to it (user POV)
- Open `/overlay` in a browser or WebView2 overlay window; the client opens `/api/overlay/events`.

## Driving it with scripts/drive.py
- Run `drive.py drive overlay-sse --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200`, first SSE frame has `type == "connected"`, written to `<dir>/overlay-sse.json`.

## Gotchas
- Before Stage 5 auth hardening, `/api/overlay/events` accepts unauthenticated requests. After Stage 5, pass `X-POA-Token`.
