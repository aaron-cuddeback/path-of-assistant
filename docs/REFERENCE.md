# Path of Assistant Reference

Generated deterministically by `scripts/gen_reference.py`. Do not edit by hand.
Run `python scripts/gen_reference.py --check` to detect drift.

## Tracked file counts

Total tracked files `364`.

| Area | Files |
| --- | ---: |
| `(root)` | 21 |
| `.agents` | 10 |
| `.github` | 11 |
| `.quarantine` | 4 |
| `assets` | 6 |
| `backend` | 166 |
| `docs` | 26 |
| `formal` | 4 |
| `frontend` | 78 |
| `installer` | 6 |
| `policy` | 2 |
| `scripts` | 7 |
| `tests` | 23 |

## Game data tables (`backend/data/*.json`)

| File | Bytes | Shape | SHA-256 (16 hex) |
| --- | ---: | --- | --- |
| `backend/data/class_text.json` | 9815 | 9 keys | `0e9f302da4b1155d` |
| `backend/data/gem_text.json` | 11101162 | 9 keys | `0d6947f576f26ccd` |
| `backend/data/item_text_french.json` | 2371968 | 8 keys | `ccc0fd7d9936fd78` |
| `backend/data/item_text_german.json` | 2307728 | 8 keys | `0929225ba6ba2070` |
| `backend/data/item_text_japanese.json` | 2489223 | 8 keys | `192b09d5176a34af` |
| `backend/data/item_text_korean.json` | 2139902 | 8 keys | `4d299bf31736d457` |
| `backend/data/item_text_portuguese.json` | 2239820 | 8 keys | `9afe88cb567c8d0e` |
| `backend/data/item_text_russian.json` | 3099936 | 8 keys | `3e09299524c38bf0` |
| `backend/data/item_text_spanish.json` | 2345829 | 8 keys | `04e30875a2efbcd2` |
| `backend/data/item_text_traditional_chinese.json` | 1910603 | 8 keys | `a48fc5f2892b793f` |
| `backend/data/item_text_turkish.json` | 1612861 | 8 keys | `a257d38d534a6766` |
| `backend/data/name_text.json` | 2188548 | 9 keys | `ada92547044ede12` |
| `backend/data/passive_text.json` | 2964892 | 9 keys | `fcd5ac9b1d672b40` |
| `backend/data/tree.json` | 2479383 | 3 keys (5443 nodes) | `8b8bd0ee7308ed28` |
| `backend/data/weapon_bases.json` | 60286 | 412 keys | `00538a7cd4560ef0` |

## Frontend static export inventory

- Config files `frontend/next.config.ts`
- App routes `frontend/src/app/overlay/page.tsx, frontend/src/app/page.tsx`
- Vendored fonts `frontend/src/app/fonts/cinzel-latin-ext.woff2, frontend/src/app/fonts/cinzel-latin.woff2, frontend/src/app/fonts/jetbrains-mono-cyrillic-ext.woff2, frontend/src/app/fonts/jetbrains-mono-cyrillic.woff2, frontend/src/app/fonts/jetbrains-mono-greek.woff2, frontend/src/app/fonts/jetbrains-mono-latin-ext.woff2, frontend/src/app/fonts/jetbrains-mono-latin.woff2, frontend/src/app/fonts/jetbrains-mono-vietnamese.woff2, frontend/src/app/fonts/plus-jakarta-sans-cyrillic-ext.woff2, frontend/src/app/fonts/plus-jakarta-sans-latin-ext.woff2, frontend/src/app/fonts/plus-jakarta-sans-latin.woff2, frontend/src/app/fonts/plus-jakarta-sans-vietnamese.woff2`

## Native library and OS isolation hooks

| File | Hooks |
| --- | --- |
| `backend/app/_main_overlay.py` | win32_api |
| `backend/app/_overlay_helpers.py` | ctypes, win32_api |
| `backend/app/_pob_xml_local.py` | ctypes |
| `backend/app/item_compare.py` | luajit |
| `backend/app/pob_engine/__init__.py` | luajit |
| `backend/app/pob_engine/worker.py` | ctypes, win32_api, luajit |
| `backend/app/security/pob_sandbox.py` | ctypes, win32_api, linux_sandbox |
| `backend/overlay_app.py` | ctypes, win32_api |

## Outbound domains in application code

| Domain | Category | Sample references |
| --- | --- | --- |
| `buymeacoffee.com` | link-or-metadata | `frontend/src/lib/settings.ts:113` |
| `generativelanguage.googleapis.com` | active-api | `backend/app/ai/mcp_chat.py:28` |
| `github.com` | link-or-metadata | `backend/app/tools/trade.py:61`, `frontend/src/lib/settings.ts:112` |
| `mobalytics.gg` | link-or-metadata | `backend/app/mobalytics_parser.py:129`, `frontend/src/components/MobalyticsPanel.tsx:117`, `frontend/src/lib/messages.ts:742` |
| `pastebin.com` | link-or-metadata | `backend/app/_pob_xml_local.py:59` |
| `pobb.in` | link-or-metadata | `backend/app/_pob_xml_local.py:56` |
| `poe2wiki.net` | active-api | `backend/app/pob_parser.py:59`, `backend/app/tools/wiki.py:18` |
| `www.pathofexile.com` | link-or-metadata | `backend/app/build_guide.py:4`, `backend/app/tools/_trade_query.py:26`, `backend/app/tools/trade.py:52`, `frontend/src/lib/api.ts:1061` |
| `www.poe2wiki.net` | active-api | `backend/app/_agent_turn.py:50`, `backend/app/pob_parser.py:57`, `backend/app/tools/wiki.py:15`, `backend/app/tools/wiki.py:16` |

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
