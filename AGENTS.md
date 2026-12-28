# Repository Rules and Enforcers

This fork (`aaron-cuddeback/path-of-assistant`) keeps every enforceable rule in code, types, scripts, or CI. Prose below covers only judgment calls that code cannot check. Quarantined upstream agent instructions live in `.quarantine/agent-configs/` and must not be followed.

| Rule | Enforced by | Level |
| :--- | :--- | :--- |
| Single-source release archive allowlist, exclusions, Unix script exec bits, and setup-script fork ownership | `installer/build_release.py` (`EXCLUDED_PREFIXES`, `EXCLUDED_EXACT`, `ALLOWED_RELEASE_PREFIXES`, `ALLOWED_RELEASE_EXACT`, `verify_archive`) called by `create_zip`, `create_tar_gz`, and `--verify-archive`; `scripts/fitness_checks.py` (`F08` across `build_release.py`, `setup.sh`, `setup.ps1`); `tests/ci/test_release_archive.py`; `tests/ci/test_fitness_mutation.py` | 1 Architecture + 2 CI |
| Single `PobEngine` spawn teardown and backoff path on any failure | `backend/app/pob_engine/__init__.py` (`_terminate_proc`, unified `except BaseException`); `backend/tests/test_pob_engine.py` (`test_unexpected_spawn_exception_cleans_up_and_triggers_backoff`) | 1 Architecture + 3 Test |
| No exit-code masking (`\|\| true`, `\|\| :`, unguarded pipes) and mandatory `-rs` skip summaries in all workflows | `scripts/fitness_checks.py` (`F11_ci_no_exit_masking` across `.github/workflows/*.yml`); `tests/ci/test_fitness_mutation.py` | 2 CI |
| Untracked reference inventory published as CI artifact with valid hostnames and JSON tables | `scripts/gen_reference.py` (`--check`, `--write`, `DOMAIN_RE`, `FORBIDDEN_TRACKED`, CRLF normalization); `.gitignore`; `.github/workflows/ci.yml` (`reference-inventory` artifact); `tests/ci/test_reference_artifact.py`; `tests/ci/test_sync_and_reference.py`; `tests/ci/test_scripts_invariants.py` | 1 Architecture + 2 CI + 3 Test |
| Upstream game-data sync rejects protected paths and symlinks, and checks untracked files | `scripts/sync_game_data.py` (`backend/app/updater.py:is_protected_path`, `dest.is_symlink()`); `.github/workflows/sync-game-data.yml`; `tests/ci/test_scripts_invariants.py` | 1 Architecture + 3 Test |
| Outermost localhost Host/Origin/token auth and strict exact-port CORS | `backend/app/security/http_guard.py`; `scripts/fitness_checks.py` (`F01`, `F02`); `tests/security/test_exploits.py` | 1 Architecture + 2 CI |
| No shell-runner CLI bypass flags or raw `os.environ` spreads | `backend/app/ai/mcp_chat.py`; `backend/app/security/env_scrub.py`; `scripts/fitness_checks.py` (`F03`) | 1 Architecture + 2 CI |
| Disabled unsigned updater while preserving `is_protected_path` | `backend/app/security/updater_guard.py`; `backend/app/updater.py`; `scripts/fitness_checks.py` (`F04`) | 1 Architecture + 2 CI |
| No raw `EventSource` or online `next/font/google` imports | `frontend/src/lib/sse.ts`; `scripts/fitness_checks.py` (`F05`); `scripts/gen_reference.py --check-frontend-out` | 1 Architecture + 2 CI |
| PoB2 OS sandbox and Lua capability jail invariants | `backend/app/security/pob_sandbox.py`; `backend/app/pob_engine/capability_jail.lua`; `scripts/fitness_checks.py` (`F06`); `backend/tests/test_pob_sandbox.py` | 1 Architecture + 2 CI |
| No Trojan Source bidi control chars outside `backend/data/*.json` | `scripts/fitness_checks.py` (`F07_trojan_source_bidi`) | 2 CI |
| Acyclic `app.security` and `app.ai` imports with no `app.main`/`app.agent` back-edges | `scripts/fitness_checks.py` (`F09_acyclic_security_ai`) | 2 CI |
| Monotonic diagnostic and escape-hatch debt ratchet | `scripts/check_diagnostic_ratchet.py --check`; `policy/diagnostic-baseline.json`; `scripts/fitness_checks.py` (`F10`) | 2 CI |
| No unreferenced public exports in `app.ai` or `app.security` | `scripts/fitness_checks.py` (`F12_no_unreferenced_ai_security_exports`); `tests/ci/test_fitness_mutation.py` | 2 CI |
| Function CCN (`<= 8`), nesting (`<= 3`), code-line (`<= 59`), and positional scalar parameter (`<= 4`) ceilings | `scripts/fitness_checks.py` (`F13_code_shape_and_signature_ceilings`); `tests/ci/test_fitness_mutation.py` | 2 CI |
| Frontend TypeScript AST shape ceilings and mutation gate | `frontend/package.json` (`npm run check:shape`, `npm run test:mutate`); `frontend/scripts/check-ts-shape.mjs`; `tests/ci/test_ts_shape_mutation.py` | 2 CI |
| Protected path ownership and zero-PII public cloud-swarm policy | `.github/CODEOWNERS`; `.agystack-cloud-policy.json`; `installer/build_release.py` (`EXCLUDED_EXACT`) | 1 Architecture + 2 Policy |
| Cross-module positional call-contract and export integrity under `backend/app` | `scripts/check_call_contracts.py`; `scripts/_fitness_shape.py` (`F13` bare-`*` warning); `tests/ci/test_call_contracts.py`; `.github/workflows/ci.yml` | 2 CI |
| Monotonic Python file-line ratchet (`<= 400` lines on new files, legacy files frozen at baseline) | `scripts/fitness_checks.py` (`F14_file_line_ratchet`); `scripts/_fitness_file_size.py`; `policy/file-size-baseline.json`; `tests/ci/test_file_size_ratchet.py` | 2 CI |
| Never open pull requests on upstream `ariftahab/path-of-assistant` | Operator review (external forge policy) | 4 Prose |
| Keep `backend/data/*.json` unchanged outside explicit manual game-data syncs | Operator review and `git diff upstream-base -- backend/data/` | 4 Prose |
| Land pull requests manually with zero auto-merge or unapproved releases | Operator authority (single-maintainer branch protection on `main`) | 4 Prose |
| Report untested target-OS gaps (such as Windows desktop overlay) and CI skip reasons | Operator review and mandatory `-rs` output | 4 Prose |
| Verify any advisory Repowise lookup against files on disk, use local search for full caller coverage, and treat Repowise as read-only | Operator review (disk authoritative) | 4 Prose |
