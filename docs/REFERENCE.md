# Path of Assistant Reference

Generated deterministically by `scripts/gen_reference.py`. Do not edit by hand.
Run `python scripts/gen_reference.py --check` to detect drift.

## Tracked file counts

Total tracked files `277`.

| Area | Files |
| --- | ---: |
| `(root)` | 21 |
| `.agents` | 10 |
| `.github` | 11 |
| `.quarantine` | 4 |
| `assets` | 6 |
| `backend` | 105 |
| `docs` | 26 |
| `formal` | 4 |
| `frontend` | 52 |
| `installer` | 6 |
| `policy` | 2 |
| `scripts` | 7 |
| `tests` | 23 |

## Game data tables (`backend/data/*.json`)

| File | Bytes | Shape | SHA-256 (16 hex) |
| --- | ---: | --- | --- |
| `backend/data/gem_text.json` | 9889046 | 8 keys | `76def58eeb51c2c5` |
| `backend/data/item_text_french.json` | 2371968 | 8 keys | `ccc0fd7d9936fd78` |
| `backend/data/item_text_japanese.json` | 2489223 | 8 keys | `192b09d5176a34af` |
| `backend/data/item_text_portuguese.json` | 2239820 | 8 keys | `9afe88cb567c8d0e` |
| `backend/data/item_text_spanish.json` | 2345829 | 8 keys | `04e30875a2efbcd2` |
| `backend/data/item_text_traditional_chinese.json` | 1910603 | 8 keys | `a48fc5f2892b793f` |
| `backend/data/item_text_turkish.json` | 1612861 | 8 keys | `a257d38d534a6766` |
| `backend/data/passive_text.json` | 1691823 | 8 keys | `66deaf531175f767` |
| `backend/data/tree.json` | 2470407 | 3 keys (5422 nodes) | `546d7951b1b9009a` |
| `backend/data/weapon_bases.json` | 60286 | 412 keys | `00538a7cd4560ef0` |

## Frontend static export inventory

- Config files `frontend/next.config.ts`
- App routes `frontend/src/app/overlay/page.tsx, frontend/src/app/page.tsx`
- Vendored fonts `frontend/src/app/fonts/cinzel.woff2, frontend/src/app/fonts/jetbrains-mono.woff2, frontend/src/app/fonts/plus-jakarta-sans.woff2`

## Native library and OS isolation hooks

| File | Hooks |
| --- | --- |
| `backend/app/item_compare.py` | luajit |
| `backend/app/main.py` | ctypes, win32_api |
| `backend/app/pob_engine/__init__.py` | luajit |
| `backend/app/pob_engine/worker.py` | ctypes, win32_api, luajit |
| `backend/app/pob_parser.py` | ctypes |
| `backend/app/security/pob_sandbox.py` | ctypes, win32_api, linux_sandbox |
| `backend/overlay_app.py` | ctypes, win32_api |

## Outbound domains in application code

| Domain | Category | Sample references |
| --- | --- | --- |
| `buymeacoffee.com` | link-or-metadata | `frontend/src/lib/settings.ts:56` |
| `generativelanguage.googleapis.com` | active-api | `backend/app/ai/mcp_chat.py:28` |
| `github.com` | link-or-metadata | `backend/app/tools/trade.py:52`, `frontend/src/lib/settings.ts:55` |
| `mobalytics.gg` | link-or-metadata | `backend/app/mobalytics_parser.py:55`, `frontend/src/components/MobalyticsPanel.tsx:117` |
| `pastebin.com` | link-or-metadata | `backend/app/pob_parser.py:118` |
| `pobb.in` | link-or-metadata | `backend/app/pob_parser.py:113` |
| `poe2wiki.net` | active-api | `backend/app/pob_parser.py:28`, `backend/app/tools/wiki.py:17` |
| `www.pathofexile.com` | link-or-metadata | `backend/app/build_guide.py:4`, `backend/app/tools/trade.py:43`, `frontend/src/lib/api.ts:935` |
| `www.poe2wiki.net` | active-api | `backend/app/agent.py:1767`, `backend/app/pob_parser.py:26`, `backend/app/tools/wiki.py:14`, `backend/app/tools/wiki.py:15` |

## Release archive exclusions and protected paths

### `EXCLUDED_PREFIXES` (`installer/build_release.py`)

- `.agents/`
- `.claude/`
- `.github/`
- `.hypothesis/`
- `.playwright-mcp/`
- `.quarantine/`
- `.ruff_cache/`
- `backend/tests/`
- `dist/`
- `docs/`
- `drafts/`
- `formal/`
- `frontend/scripts/`
- `frontend/tests/`
- `policy/`
- `promo/`
- `scripts/`
- `tests/`

### Protected updater paths (`backend/app/updater.py`)

- `PROTECTED_DATA_PREFIXES:app_settings.json`
- `PROTECTED_DATA_PREFIXES:server_token`
- `PROTECTED_DATA_PREFIXES:sessions.db`
- `PROTECTED_DATA_PREFIXES:trade_data_cache.json`
- `PROTECTED_DATA_PREFIXES:trade_price_state.`
- `PROTECTED_DATA_PREFIXES:update_pending.txt`
- `PROTECTED_EXACT:.env`
- `PROTECTED_EXACT:backend/.env`
- `PROTECTED_EXACT:backend/data/item_translations.json`
- `PROTECTED_EXACT:backend/data/overlay_positions.json`
- `PROTECTED_EXACT:backend/data/overlay_prefs.json`
- `PROTECTED_EXACT:backend/data/overlay_settings.json`
- `PROTECTED_EXACT:backend/data/server_token`
- `PROTECTED_EXACT:backend/data/sessions.db`
- `PROTECTED_EXACT:frontend/.env`
- `PROTECTED_EXACT:frontend/.env.local`
