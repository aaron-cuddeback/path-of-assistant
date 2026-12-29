---
name: verify-path-of-assistant
description: Drive the hardened Path of Assistant FastAPI server, auth boundaries (401/403/410), static web UI (/ and /overlay), SSE stream (/api/overlay/events), passive tree and item parser APIs, and stdio MCP server (backend/mcp_server.py) to capture verifiable runtime evidence. Use whenever verifying Path of Assistant behavior after changes.
---

# Verify Path of Assistant

This skill drives the real Path of Assistant runtime with isolated temp state, a minimal scrubbed environment, and proof artifacts preserved across teardown.

## Launch

Run from the repository root using the Python environment that has `backend/requirements.lock.txt` installed:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py launch \
  --python <venv-python> \
  --state-file /tmp/poa-verify/state.json \
  --evidence-dir /tmp/poa-verify/evidence
```

Readiness means `GET /api/health` returns HTTP `200` with `status == "ok"` and the per-launch `POA_TOKEN_FILE` exists and is non-empty. Two instances can run side by side because `launch` picks an ephemeral free port on `127.0.0.1` and creates an isolated `TMPDIR` and token file.

To exercise `web-ui`, build the offline static export first:

```bash
npm --prefix frontend ci --ignore-scripts --no-audit --no-fund
NEXT_PUBLIC_API_URL="" npm --prefix frontend run build
```

## Doctor

Run before driving any feature or when anything looks off:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py doctor \
  --state-file /tmp/poa-verify/state.json
```

Verifies the recorded PID is alive, the per-launch token file exists, POSIX permissions equal `0o600` (`token_mode_ok`, always `true` on Windows), `/api/health` reports `status == "ok"` with `5443` passive tree nodes, unauthenticated `GET /api/passive-tree/layout` returns HTTP `401`, and static `/` returns HTML when `frontend/out/index.html` exists. Recipes run cleanly from isolated git worktrees.

## Drive

Run one mapped feature from [features/README.md](features/README.md), or run all six with `all`:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py drive all \
  --state-file /tmp/poa-verify/state.json \
  --evidence-dir /tmp/poa-verify/evidence
```

Supported targets are `auth-boundaries`, `passive-tree`, `item-parsing`, `overlay-sse`, `mcp-tools`, `web-ui`, and `all`.

For interactive browser UI verification of `/` and `/overlay`, open `${url}/#token=${token}` (and `${url}/overlay#token=${token}`) using the `url` field and the token from `token_file` in `state.json`; `consumeLaunchTokenFromHash()` stores it in `sessionStorage` and strips the URL fragment (there is no UI prompt or Settings input for the launch token). Stable selectors are listed in [features/web-ui.md](features/web-ui.md).

## Evidence

Every `drive` command saves raw captures into `--evidence-dir/<feature>.json` (and `all.json` when running `all`).

- Exercise the real HTTP, raw socket, SSE, or stdio JSON-RPC entrypoint instead of importing internal helpers.
- Always run `auth-boundaries` after security, middleware, route, or launcher changes to assert all 9 probes: HTTP `401` (missing or invalid `X-POA-Token` on API and SSE), HTTP `403` (evil `Host`, cross-origin `Origin`, and wrong-port loopback `Origin`), and HTTP `410` (disabled `POST /api/update`, `POST /api/update/restart`, and `POST /api/update/on-close`).
- `drive.py` fails closed if `token_file` is missing or empty, and never silently degrades to unauthenticated requests.
- Verify side effects (files written, status codes, payload fields, exit codes) alongside response bodies.

## Cleanup

Stop only the PID recorded in `--state-file`. Never kill by process name:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py cleanup \
  --state-file /tmp/poa-verify/state.json
```

Cleanup removes the state file and isolated temp directory created by `launch`, never `--evidence-dir`. Confirm proof artifacts still exist in `--evidence-dir` after cleanup.

## Helpers

- [scripts/drive.py](scripts/drive.py) is executable and implements `launch`, `doctor`, `drive`, and `cleanup`.
- Feature map index lives at [features/README.md](features/README.md).
- Keep `.agents/` excluded from release bundles via `installer/build_release.py` (`EXCLUDED_PREFIXES`).

Use `/maintain-verification-skill` to keep the feature map honest as routes, auth, or selectors change.
