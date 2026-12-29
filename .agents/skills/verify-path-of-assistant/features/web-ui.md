# Web UI

## Sub-features
- Serve the offline static Next.js export at `/` and `/overlay` (`frontend/out/index.html` and flat `frontend/out/overlay.html`).
- Confirm rendered HTML routes contain zero online Google Fonts URLs (`fonts.googleapis.com`) and zero raw `new EventSource(` calls (full `.js`, `.css`, and `.html` bundle scanning including `fonts.gstatic.com` is performed by `scripts/gen_reference.py --check-frontend-out`).
- Drive interactive modals and toolbar controls with `browser_subagent` using stable ARIA and placeholder selectors.

## How to get to it (user POV)
- Build the static export in `frontend/` and launch the FastAPI server; open `${url}/#token=${token}` for the main assistant or `${url}/overlay#token=${token}` for the in-game overlay panel. `consumeLaunchTokenFromHash()` stores the fragment token in `sessionStorage["poa_server_token"]` and strips `#token=` from the URL.

## Driving it with scripts/drive.py and browser_subagent
- Run `drive.py launch` first, then `drive.py drive web-ui --state-file <state> --evidence-dir <dir>`.
- Expected result: HTTP `200` on `/` and `/overlay`, `<html` present, zero `fonts.googleapis.com`, zero `new EventSource(`, saved to `<dir>/web-ui.json`.
- For interactive browser verification with `browser_subagent`, read `url` and `token_file` from `state.json`, open `${url}/#token=${token}`, and use these verified selectors from `frontend/src/components/`:
  - Settings button: `button[aria-label="Settings"]` (English locale `en`)
  - Toolbar container: `[role="toolbar"]`
  - Gemini API key input: `input[aria-label="Gemini API key"]` (configures `gemini_api_key` via `PUT /api/settings`, not `X-POA-Token`; requires `#token=` bootstrap so `GET /api/settings` returns `200`)
  - Item paste textarea: `textarea[placeholder*="Item Class: Bows"]`
  - Modal close button: `button[aria-label="Close"]` (English locale `en`)

## Gotchas
- `web-ui` fails with build instructions if `frontend/out/index.html` or `frontend/out/overlay.html` (or `overlay/index.html`) is missing. Build offline with `npm ci --ignore-scripts --no-audit --no-fund && NEXT_PUBLIC_API_URL="" npm run build` inside `frontend/`.
- Offline fonts use self-hosted `@font-face` rules in `frontend/src/app/fonts/fonts.css` imported by `frontend/src/app/layout.tsx` (not `next/font/local`). Always run `scripts/gen_reference.py --check-frontend-out` after building `frontend/out/` to scan all `.js`, `.css`, and `.html` assets.
