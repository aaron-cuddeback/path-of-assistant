---
name: verify-path-of-assistant
description: Drive the live Path of Assistant FastAPI server, static web routes (/ and /overlay), SSE stream (/api/overlay/events), passive tree and item parser APIs, and stdio MCP server (backend/mcp_server.py) to capture verifiable runtime evidence. Use whenever verifying Path of Assistant behavior after changes.
---

# Verify Path of Assistant

This skill drives the real Path of Assistant runtime with isolated temp state and preserves proof artifacts across teardown.

## Launch

Run from the repository root using the Python environment that has `backend/requirements.txt` installed:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py launch \
  --python <venv-python> \
  --state-file /tmp/poa-verify/state.json \
  --evidence-dir /tmp/poa-verify/evidence
```

Readiness means `GET /api/health` returns HTTP `200` with `status == "ok"` and `passive_tree.nodes == 5422`. Two instances can run side by side because `launch` picks an ephemeral free port on `127.0.0.1` and creates an isolated `TMPDIR`.

## Doctor

Run before driving any feature or when anything looks off:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py doctor \
  --state-file /tmp/poa-verify/state.json
```

Verifies the recorded PID is alive, `/api/health` reports `status == "ok"` with `5422` passive tree nodes, and static `/` returns HTML when `frontend/out/index.html` exists.

## Drive

Run any mapped feature from `features/`:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py drive passive-tree \
  --state-file /tmp/poa-verify/state.json \
  --evidence-dir /tmp/poa-verify/evidence
```

Supported targets are `passive-tree`, `item-parsing`, `overlay-sse`, and `mcp-tools`. For browser UI verification of `/` and `/overlay`, navigate `browser_subagent` to the `url` field written in `state.json`.

## Evidence

Every `drive` command saves raw JSON or SSE captures into `--evidence-dir/<feature>.json`. Exercise the real HTTP, SSE, or stdio JSON-RPC entrypoint instead of importing internal helpers. Verify side effects (files written, status codes, payload fields) alongside response bodies.

## Cleanup

Stop only the PID recorded in `--state-file`. Never kill by process name:

```bash
python3 .agents/skills/verify-path-of-assistant/scripts/drive.py cleanup \
  --state-file /tmp/poa-verify/state.json
```

Cleanup removes the state file and isolated temp directory created by `launch`, never `--evidence-dir`.

## Helpers

- [scripts/drive.py](scripts/drive.py) is executable and implements `launch`, `doctor`, `drive`, and `cleanup`.
- Feature map index lives at [features/README.md](features/README.md).
- Keep `.agents/` excluded from release bundles via `installer/build_release.py` (`EXCLUDED_PREFIXES`).

Use `/maintain-verification-skill` to keep the feature map honest as routes or auth change.
