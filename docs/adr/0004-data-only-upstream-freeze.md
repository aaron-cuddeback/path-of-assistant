# ADR 0004. Code freeze with manual data-only upstream sync

## Status

Accepted.

## Context

The fork stays hardened against untrusted upstream agent instructions, unhashed dependencies, and unsafe subprocess defaults while still needing fresh Path of Exile 2 passive tree and item tables as game patches ship.

## Decision

Keep application code permanently frozen against upstream feature merges off tag `upstream-base` (`551689a79529ea6f193cada33da764d6b91d0e82`). Place all hardening modules under `backend/app/security/` and `backend/app/ai/`, leave `backend/data/*.json` untouched in hardening PRs, and import new game data manually through `scripts/sync_game_data.py` or the `workflow_dispatch`-only `sync-game-data.yml` workflow.

## Consequences

Upstream app-code changes can never enter the fork automatically. Every data refresh validates JSON syntax, rejects symlinks and non-data paths, runs CI checks (where `dist/REFERENCE.md` is generated as the CI build artifact `reference-inventory` rather than committing `docs/REFERENCE.md` to git, and `scripts/gen_reference.py --check` validates data JSON syntax and forbids committing `docs/REFERENCE.md`), and opens a pull request for manual review.
