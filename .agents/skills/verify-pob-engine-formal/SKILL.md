---
name: verify-pob-engine-formal
description: Formally verify the Path of Building 2 worker lifecycle (PobEngine and pob_sandbox) with TLC model checking and live recorded trace validation. Use whenever editing backend/app/pob_engine/__init__.py, backend/app/security/pob_sandbox.py, formal/PobEngineLifecycle.tla, or scripts/verify_pob_tla_traces.py.
---

# Verify PobEngine Formal Lifecycle

This skill checks the Path of Building 2 worker lifecycle model and validates real execution traces against it so crash loops, unsandboxed spawns, resource leaks, and stale build hashes cannot slip through unit tests.

## Why this target and tool

`PobEngine` manages a long-lived isolated LuaJIT child process across startup, crash recovery, retry, `equip_item` reloads, `SIGINT` interruption, backoff pauses, and shutdown. Those interleavings fail in ways unit tests rarely reach. TLA+ with TLC checks all 43 distinct reachable states and 126 transitions, then replays 7 live recorded execution traces (including real child processes on POSIX) plus 1 negative leaked-resource trace.

## Coverage map

### Modeled Python files and symbols

`backend/app/pob_engine/__init__.py`:
- `installed_pob2_stamp`
- `_build_worker_args`
- `_worker_python_executable`
- `_spawn_worker`
- `_decode_worker_json`
- `PobEngine._prepare_for_start`
- `PobEngine._boot_worker`
- `PobEngine._ensure_started`
- `PobEngine._terminate_proc`
- `PobEngine._cleanup_user_dir`
- `PobEngine._cleanup_resources`
- `PobEngine._kill`
- `PobEngine._back_off`
- `PobEngine._record_boot_failure`
- `PobEngine.available`
- `PobEngine.paused_for_s`
- `PobEngine.unavailable_reason`
- `PobEngine.warm_up`
- `PobEngine._ensure_build_loaded`
- `PobEngine._accept_item_result`
- `PobEngine._execute_item_attempt`
- `PobEngine._handle_item_op_error`
- `PobEngine._run_item_op_locked`
- `PobEngine._run_item_op`
- `PobEngine.compare_item`
- `PobEngine.audit_items`
- `PobEngine.skill_details`
- `PobEngine.try_supports`
- `PobEngine.support_conditions`
- `PobEngine.rune_slots`
- `PobEngine.try_runes`
- `PobEngine.all_gems`
- `PobEngine.item_mods`
- `PobEngine.try_mods`
- `PobEngine.trade_weights`
- `PobEngine.tree_state`
- `PobEngine.try_tree`
- `PobEngine.apply_tree`
- `PobEngine.equip_item`
- `PobEngine.pick_damage_skill`
- `PobEngine.dps_without_barrage`
- `PobEngine.shutdown`

`backend/app/security/pob_sandbox.py`:
- `PobSandboxUnavailableError`
- `build_linux_fs_args`
- `apply_linux_fs_isolation`
- `verify_worker_sandbox_enforced`
- `sandbox_spawn_spec`
- `attach_windows_job_object`
- `close_windows_job_object`

### Formal artifacts

- `formal/PobEngineLifecycle.tla`
- `formal/PobEngineLifecycle.cfg`
- `formal/view.mjs`
- `formal/statechart.md`
- `scripts/verify_pob_tla_traces.py`
- `tests/ci/test_tla_trace_validation.py`

### Verified properties and harms

| Invariant | Plain-English promise and harm prevented |
| --- | --- |
| `TypeOK` | All 10 state variables stay within their declared lifecycle domains, preventing undefined transitions. |
| `NeverRunsUnsandboxed` | A live worker never runs without sandbox wrapping, preventing untrusted PoB2 XML or Lua from escaping file or network isolation. |
| `NoLeakedTempDirOrJobHandle` | Stopped or boot-failed workers hold zero live processes, zero `poa_pob2_*` temp dirs, and zero open Windows Job Object handles, preventing orphaned resources on disk or in the OS. |
| `NoSpawnWhileBackedOff` | A paused engine never spawns a worker and never exceeds 2 spawns per operation, preventing crash loops on every Ctrl+C. |
| `LoadedBuildAlwaysConsistent` | An idle running worker never serves comparisons against a half-swapped build hash after `equip_item`, `pick_damage_skill`, or `apply_tree`, preventing silent wrong DPS numbers. |
| `NoDead` | A dead process is never tracked as booting, running, or sandbox-wrapped, preventing stale liveness state. |
| `NoDeadlock` | Every reachable lifecycle state has a valid recovery, pause-expiry, or shutdown transition, preventing permanent engine hangs. |

### Bounds, assumptions, and exclusions

- Bounds: `spawn_count` in `0..2`, one worker process per `PobEngine`, 43 distinct states and 126 steps.
- Assumptions: `threading.Lock` serializes `_run_item_op_locked` and `shutdown`; OS sandbox primitives (`unshare` mount/net namespaces on Linux, Job Object on Windows) enforce isolation once invoked.
- Exclusions: `backend/app/pob_engine/capability_jail.lua` Lua internals, PoB2 DPS calculation math, Linux kernel AppArmor/userns policy, and multi-instance concurrency across separate `PobEngine` objects. The `real_sigint_boot` trace is skipped on native Windows (`win32`).

## Sync commit

- `sync-commit: 0618f087cc8e5f5cdc61f3e770c60f0c066c0baa`

Check whether covered code changed since the last verified commit:

```bash
git diff 0618f087cc8e5f5cdc61f3e770c60f0c066c0baa..HEAD -- backend/app/pob_engine/__init__.py backend/app/security/pob_sandbox.py formal/ scripts/verify_pob_tla_traces.py
```

Advance `sync-commit` only after rerunning the verifier and confirming the model still describes the code at the new commit.

## How to run

Use pinned `tla2tools.jar` v1.7.4 (SHA-256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`):

```bash
TLA2TOOLS=<path-to-tla2tools.jar> JAVA="$(command -v java)" python scripts/verify_pob_tla_traces.py
```

Run the accompanying CI test suite:

```bash
TLA2TOOLS=<path-to-tla2tools.jar> JAVA="$(command -v java)" python -m pytest -v -rs tests/ci/test_tla_trace_validation.py
```

Expected passing lines include `INVARIANTS_WRITABLE_OK`, `TLC_MODEL_OK states=128 distinct=43`, `NEGATIVE_TRACE_REJECTED=True`, and exit code `0`.

## Reading TLA+ runs

Run `/statechart` against `formal/PobEngineLifecycle.tla` with its config and view to extract shortest counterexample paths on failures or regenerate `formal/statechart.md` on passes. Read the numbered path in code terms before editing anything.

## Triage: code bug vs modeling error

1. Reproduce the failing trace or invariant violation using `scripts/verify_pob_tla_traces.py` and `/statechart`.
2. Check whether the code violated a promise in the table above (for example, leaving `_job_handle` or `_user_dir` populated on failure, spawning without `sandbox_spawn_spec`, or skipping backoff). That is a **code bug**: report the counterexample in code terms and fix the code, never the invariant.
3. If the code intentionally changed a valid transition and still honors every promise, that is **model drift**: update `formal/PobEngineLifecycle.tla`, `formal/view.mjs`, and `scripts/verify_pob_tla_traces.py` together, prove a negative trace still fails, regenerate `formal/statechart.md` via `/statechart`, and update `sync-commit`.
4. Never weaken an invariant or silence a write-dead check (`find_write_dead_invariant_vars`) to force a pass.

Use `/maintain-formal-verification-skill` after refactors or merges touching covered files to detect drift.
