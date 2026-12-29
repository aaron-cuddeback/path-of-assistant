# Path of Building 2 Worker Lifecycle (Verified TLC Model)

Status: **Verified TLC Model** (all 7 rules hold across every reachable state in the stated scope).

- Spec: `formal/PobEngineLifecycle.tla`
- Config: `formal/PobEngineLifecycle.cfg`
- View: `formal/view.mjs`
- Sync commit: `0618f087cc8e5f5cdc61f3e770c60f0c066c0baa`
- Bounds: `spawn_count` in `0..2`, one `PobEngine` instance managing one worker subprocess
- State space: 43 distinct states and 126 steps (chart draws 7 states and 19 arrows; 54 steps stay inside one chart state; 0 steps hidden by `formal/view.mjs`)
- TLC pin: `tla2tools.jar` v1.7.4 (SHA-256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`)
- Rerun check: run `TLA2TOOLS=<path-to-tla2tools.jar> JAVA="$(command -v java)" python scripts/verify_pob_tla_traces.py` and refresh this chart via `/statechart` into a fresh output directory.

```mermaid
---
title: "Path of Building 2 worker lifecycle"
---
stateDiagram-v2
  state "Legend" as legend {
    lg0: idle
    lg1: starting
    lg2: active
    lg3: recovery
    lg4: paused
  }
  class lg0 blue
  class lg1 yellow
  class lg2 teal
  class lg3 orange
  class lg4 pink
  s0: Stopped
  s1: Paused after failure
  s2: Starting sandboxed worker
  s3: Running
  s4: Retrying once
  s5: Swapping equipped item
  s6: Crashed while idle
  [*] --> s0
  s0 --> s1: sandbox or startup fails, pause
  s0 --> s2: start sandboxed worker
  s1 --> s0: pause expires
  s2 --> s0: interrupt stops boot and cleans up
  s2 --> s1: boot fails, clean up and pause
  s2 --> s3: worker reports ready
  s3 --> s4: crash mid-request, clean up and retry
  s3 --> s5: begin item equip
  s4 --> s1: retry start fails, pause
  s4 --> s2: retry sandboxed worker start
  s5 --> s4: crash mid-request, clean up and retry
  s5 --> s3: equip finishes and reloads build
  s3 --> s0: shut down cleanly
  s3 --> s6: worker exits while idle
  s6 --> s1: sandbox or startup fails, pause
  s6 --> s0: clean stale temp dir and handle or shut down cleanly
  s6 --> s2: clean stale resources and restart
  s3 --> s1: crash on retry, clean up and pause
  s5 --> s1: crash on retry, clean up and pause
  class s0 blue
  class s1 pink
  class s2 yellow
  class s3 teal
  class s4 orange
  class s5 teal
  class s6 orange
```

## Verdict summary

TLC reached 43 states and 126 steps. The chart draws 7 states and 19 arrows.
The chart does not draw 54 steps that stay in one chart state.

Rules that hold: `TypeOK`, `NeverRunsUnsandboxed`, `NoLeakedTempDirOrJobHandle`, `NoSpawnWhileBackedOff`, `LoadedBuildAlwaysConsistent`, `NoDead`, `NoDeadlock`.

## Verified rules

| Rule | What it prevents |
| --- | --- |
| `TypeOK` | Any of the 10 tracked lifecycle fields leaving its declared set of valid values. |
| `NeverRunsUnsandboxed` | A live PoB2 worker running without sandbox wrapping, exposing local files or the network to untrusted build XML or Lua. |
| `NoLeakedTempDirOrJobHandle` | A stopped or failed worker leaving behind a live subprocess, a `poa_pob2_*` temp directory, or an open Windows Job Object handle. |
| `NoSpawnWhileBackedOff` | Repeated worker crashes starting a new spawn loop while the engine is paused after failure or spawning more than twice in one operation. |
| `LoadedBuildAlwaysConsistent` | An idle running worker answering item comparisons with a half-swapped build hash after an equip call. |
| `NoDead` | A dead subprocess still marked as booting, running, or sandbox-wrapped. |
| `NoDeadlock` | The lifecycle reaching a state with no legal recovery, backoff expiration, or shutdown transition. |

## What the model leaves out

- Internal Lua sandboxing inside `backend/app/pob_engine/capability_jail.lua`.
- Path of Building 2 item and DPS math.
- Linux kernel AppArmor and unprivileged user namespace policy enforcement.
- Multi-worker or multi-instance concurrency across separate `PobEngine` objects.
- POSIX `SIGINT` live trace recording on native Windows (skipped on `win32`).
