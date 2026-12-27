# Web UI

## Sub-features
- Serve the offline static Next.js export at `/` and `/overlay`.
- Confirm rendered HTML contains zero online Google Fonts URLs (`fonts.googleapis.com`) and zero raw `new EventSource(` calls.
- Drive interactive modals and toolbar controls with `browser_subagent` using stable ARIA and placeholder selectors.

## How to get to it (user POV)
- Build the static export in `frontend/` and launch the FastAPI server; open `/` for the main assistant or `/overlay` for the in-game overlay panel.

## Driving it with scripts/drive.py and browser_subagent
- Run `drive.py drive web-ui --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200` on `/` and `/overlay`, `<html` present, zero `fonts.googleapis.com`, zero `new EventSource(`, saved to `<dir>/web-ui.json`.
- For interactive browser verification with `browser_subagent`, open `url` from `state.json` and use these verified selectors from `frontend/src/components/`:
  - Settings button: `button[aria-label="Settings"]`
  - Toolbar container: `[role="toolbar"]`
  - Gemini API key input: `input[aria-label="Gemini API key"]`
  - Item paste textarea: `textarea[placeholder*="Item Class: Bows"]`
  - Modal close button: `button[aria-label="Close"]`

## Gotchas
- `web-ui` fails with build instructions if `frontend/out/index.html` or `frontend/out/overlay/index.html` is missing (or `overlay.html` in flat static exports). Build offline with `npm ci --ignore-scripts --no-audit --no-fund && NEXT_PUBLIC_API_URL="" npm run build` inside `frontend/`.
- In remote sessions, `frontend/` static exports must stay offline-safe (`next/font/local`, checked by `scripts/gen_reference.py --check-frontend-out`).
