# How Hardened Path of Assistant Works

This document explains how the hardened fork protects your computer while keeping Path of Exile 2 item comparisons, passive-tree lookups, overlay updates, and Windows packaging working.

For the auto-generated file, table, hook, and domain inventory, download the `reference-inventory` CI build artifact or generate it locally with `python scripts/gen_reference.py --write`.

## Four trust boundaries

The original desktop app accepts untrusted input from four directions.

1. Any web page open in your browser can try to talk to a local HTTP server through DNS rebinding or cross-port requests.
2. Copied game text, wiki pages, and build guides can carry instructions aimed at an AI chat model.
3. An unsigned remote updater can download and run unverified zip files or install packages at launch.
4. A Path of Building 2 build XML or Lua file executes inside LuaJIT, which normally grants full filesystem, process, network, and C library access.

## Hardening seams

The fork isolates security policy in dedicated modules under `backend/app/security/` and `backend/app/ai/`. That layout keeps upstream `backend/data/*.json` files completely untouched so game-data refreshes stay merge-clean.

### 1. Localhost authentication and offline assets

`backend/app/security/http_guard.py` mounts `LocalhostSecurityMiddleware` outside FastAPI's `CORSMiddleware`. Every request must present a valid loopback `Host` header for the exact server port, and every API call other than `GET /api/health` requires the `X-POA-Token` secret written with `0600` permissions to `backend/data/server_token`.

The frontend uses `fetch`-based Server-Sent Events (`frontend/src/lib/sse.ts`) instead of raw browser `EventSource` so it can send `X-POA-Token` in headers without falling back to cross-port cookies. Fonts are vendored as local `.woff2` files under `frontend/src/app/fonts/` so offline builds never reach out to Google Fonts.

### 2. Disabled unsigned updater

`backend/app/security/updater_guard.py` replaces remote zip downloading and automatic `pip install` execution with HTTP `410` responses. It keeps `is_protected_path` intact for release packaging and expands protection to cover `server_token`, `.quarantine/`, `.agents/`, and `.claude/`.

### 3. Shell-free Gemini chat with scrubbed environments

`backend/app/ai/mcp_chat.py` replaces all nine CLI subprocess runners with direct HTTPS calls to Google Gemini 3.x models over the existing `httpx` client. The API key travels in the `x-goog-api-key` header and never enters a URL query string.

The chat loop exposes only the 17 Path of Exile 2 tools from `backend/mcp_server.py`. `backend/app/security/env_scrub.py` strips unrelated environment variables before spawning the local tool server, so no shell runner or auto-approval flag remains anywhere in application code.

### 4. Path of Building 2 OS, filesystem, and Lua containment

The Path of Building 2 helper (`backend/app/pob_engine/worker.py`) now runs inside layered boundaries.

- On Linux, `backend/app/security/pob_sandbox.py` launches the worker inside `unshare --user --mount --net --map-root-user` with `PR_SET_NO_NEW_PRIVS`, CPU/file/FD limits, and a two-variable `{PATH, LANG}` environment. Inside that private mount namespace, `apply_linux_fs_isolation()` masks your home directory with an empty `tmpfs` and bind-mounts only the required PoB2, LuaJIT, `pob_engine`, and Python directories read-only, plus the throwaway scratch user directory read-write.
- If a Linux desktop blocks unprivileged user namespaces, the worker refuses to boot and `PobEngine` falls back to built-in weapon damage math rather than running unsandboxed.
- On Windows, the worker spawns suspended (`CREATE_SUSPENDED`), gets assigned to a Job Object capped at 1 active process, 1 GiB memory, 300 seconds user CPU time, and kill-on-close, and only then resumes its threads.
- Direct invocation of `worker.py` outside the sandbox fails closed on Linux, Windows, and macOS via `verify_worker_sandbox_enforced()`.
- After PoB2 finishes loading `xml` during boot, `backend/app/pob_engine/capability_jail.lua` clears `package.path`, `package.cpath`, and `package.searchpath`, installs `_jailed_lua_loader` on `package.loaders[2]`, blocks `ffi`, `debug`, `os.execute`, `io.popen`, file writes, parent traversal, symlinks outside PoB2, and LuaJIT bytecode (`0x1b`), and removes standard `io` stream handles.
- `backend/app/pob_engine/headless.lua` sets `disableDevAutoSave = true` and `abortSave = true` before mode switches so `poa_equip` reloads cleanly without touching disk.

## Continuous checks and manual data updates

`scripts/fitness_checks.py` verifies architectural invariants in under 2 seconds on both Linux and Windows CI. `scripts/gen_reference.py --write --output dist/REFERENCE.md --check --check-frontend-out` generates the `reference-inventory` CI build artifact, validates `backend/data/*.json` syntax, forbids committing `docs/REFERENCE.md`, and fails CI if built frontend chunks regain online font or raw `EventSource` references. `scripts/check_diagnostic_ratchet.py` prevents new Python suppressions, `Any` escapes, or TypeScript unsafe casts.

Application code is frozen against upstream feature changes. To pull newer Path of Exile 2 patch data, run `scripts/sync_game_data.py` locally or trigger the manual `sync-game-data.yml` workflow button in GitHub Actions. That workflow copies strictly validated `backend/data/*.json` files and opens a pull request on this fork for manual review.

## Deferred items and known limits

Three follow-up tracks live in GitHub Issues on `aaron-cuddeback/path-of-assistant`.

- Issue #1 tracks manual Windows desktop verification (WebView2 overlay, Win32 hooks, and installing `PathOfAssistant-Setup.exe`).
- Issue #2 tracks hardening `installer/setup.sh`, `installer/setup.ps1`, `installer/install-linux.sh`, and `installer/install-macos.sh`.
- Issue #3 tracks moving `gemini_api_key` out of plain text, rotating stale `server_token` files after crashes, tightening Windows NTFS ACLs, and removing the harmless legacy `navigator.sendBeacon` call in `frontend/src/lib/settings.ts`.

On this Linux build host, live requests to `poe2wiki.net` receive HTTP `403` Cloudflare HTML, so wiki tests run against saved fixtures.
