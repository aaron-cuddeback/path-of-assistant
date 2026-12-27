---
name: poe2-oracle
description: Deterministic Path of Exile 2 (PoE 2) passive skill tree pathing, poe2wiki.net MediaWiki/Cargo item & skill lookups, PoB2 character import, and Ctrl+C item DPS parsing using the repo's local CLI tools.
---

# PoE 2 Oracle Skill

Use this skill whenever answering Path of Exile 2 build/mechanics questions, debugging build parsers, or verifying PoE 2 stats inside this repository. Never guess PoE 2 passive node distances, gem/item stats, or weapon DPS mentally — always query the deterministic local tools first.

## 1. Local Deterministic CLI (`backend/scripts/poe2_tool.py`)

Run from the `backend/` directory using the project's virtual environment Python (`.\.venv\Scripts\python.exe` on Windows, `./.venv/bin/python` on macOS/Linux):

### Passive Skill Tree (PoE 2 v1.0 — 5,422 nodes, local `data/tree.json`)
- **Search nodes:**
  ```bash
  python scripts/poe2_tool.py tree-search --query "lightning damage" --type notable --class-origin Ranger --limit 12
  ```
  `--type` accepts: `all`, `keystone`, `notable`, `ascendancy`, `small`.
  Optional: `--ascendancy <Name>`.
- **Exact BFS shortest path, ordered node list & summed stats:**
  ```bash
  # Existing character: start from its allocated node ids (PoB2 node list / `passives.selected_ids`,
  # shown as "Allocated node ids" in the chat's LOADED BUILD CONTEXT)
  python scripts/poe2_tool.py tree-path --allocated "50459,36576,2455" --targets "Arcane Archery" "Catlike Agility"
  # Fresh character: start from the class start
  python scripts/poe2_tool.py tree-path --start Ranger --targets "Arcane Archery" "Catlike Agility"
  ```
  `path` lists the nodes to allocate in order (`id`, `name`, `type`, `stats`). With `--allocated` the cost is
  `new_points` (only nodes not yet allocated; ascendancy and unknown ids are ignored); with `--start` it is
  `total_passive_points`. A route from the class start overstates the cost for a character that already has
  points spent, so use `--allocated` whenever the ids are known.
- **Nearby Keystones & Notables:**
  ```bash
  python scripts/poe2_tool.py tree-nearby --anchor Ranger --max-distance 8 --filter "attack speed"
  # Only what the character has NOT allocated, by new points needed from its tree ("where do my next points go")
  python scripts/poe2_tool.py tree-nearby --allocated "50459,36576,2455" --max-distance 6 --filter "attack speed"
  ```

### Official `poe2wiki.net` MediaWiki & Cargo API (Cached)
- **Wiki search & full page (preserves stat tables):**
  ```bash
  python scripts/poe2_tool.py wiki-search "Lightning Arrow"
  python scripts/poe2_tool.py wiki-page "Lightning Arrow"
  ```
- **Structured Items (Cargo DB):**
  ```bash
  python scripts/poe2_tool.py items --name "Widowhail" --item-class Bow --rarity Unique
  ```
  Optional: `--stat "Spirit"`
- **Structured Skills (Cargo DB):**
  ```bash
  python scripts/poe2_tool.py skills --name "Spark" --weapon Wand --stat "Projectile"
  ```

### Gems and raw build data (from the installed Path of Building 2)
- **Skill and support gems with their exact effects** (the Cargo `skills` command finds no support gems):
  ```bash
  python scripts/poe2_tool.py gems --for-skill "Lightning Arrow" --query "attack speed"
  python scripts/poe2_tool.py gems --name "Rapid Attacks"
  ```
  `--for-skill` lists only the supports PoB2 allows on that skill. Optional: `--type skill|support`, `--limit N` (the rest are named in `more_names`).
- **Raw PoB2 file of a loaded build**, part by part (the id is the "PoB2 build id" in the build context):
  ```bash
  python scripts/poe2_tool.py pob-build --id <build id> --section Items
  ```

### Official `pathofexile.com/trade2` Search Links
- **Build a trade search URL with filters applied** (never hand-write trade URLs or stat IDs; mod text is resolved to official trade stat IDs):
  ```bash
  python scripts/poe2_tool.py trade-link --category "Two-Handed Sword" --rarity rare --min-pdps 450 --stat "+80 to maximum Life" --max-level 45
  python scripts/poe2_tool.py trade-link --name "Greentusk" --corrupted no
  python scripts/poe2_tool.py trade-link --category ring --stat "+40% to Fire Resistance" --stat "pseudo:+60 total maximum Life" --max-price 5 --currency exalted
  python scripts/poe2_tool.py trade-link --category ring --rarity rare --max-level 60 --stat "implicit:+25% to Fire Resistance" --stat "+80 to maximum Life"
  python scripts/poe2_tool.py trade-link --category "Body Armour" --min-armour 300 --max-armour 900 --stat "rune:+12% to Fire Resistance"
  ```
  Returns `url`, `league`, `query`, `resolved_stats`, `translations` (Turkish client text that was translated), `unresolved` (filters that could not be matched and were left out of the search), `stat_candidates` and `warnings`. It only builds the link; it does not fetch listings or prices.
  - **Write `--stat` as the exact mod line** (`"+80 to maximum Life"`, `"30% increased Movement Speed"`, `"+30% to Fire Resistance"`); the number is read where the stat has its `#`. A type prefix picks the mod source: `pseudo:`, `implicit:`, `rune:` (rune / soul core mods; `augment:` is the same), `fractured:`, `crafted:`, `enchant:`, `desecrated:`, `sanctum:`, `skill:`. Pseudo totals are written like the trade site: `"pseudo:+60 total maximum Life"`, `"pseudo:+30% total to Fire Resistance"`, `"pseudo:+75% total Elemental Resistance"`.
  - **A mod is never guessed.** Shorthand is used only when it can mean one stat (`"fire res 30"`, `"movement speed 30%"`, `"life 80"`). Anything that could mean several (`"physical damage"`, `"life"`, `"crit chance"`) is left **out** of the link, named in `unresolved`, and `stat_candidates` lists `{requested, candidates: [{id, text, type}]}`. Run the command again with the exact `text` (or `id`) of the candidate that is meant, or ask the user which one; never hand over a link while `unresolved` is not empty without saying what is missing.
  - `resolved_stats[].same_text_stats`: the trade site lists a few mods under several IDs (`# to Spirit`, `#% increased Spirit`, `#% increased Critical Hit Chance`, `# to all Attributes`); the link then accepts an item with any one of them. Nothing to fix.
  - Numeric filters: `--min-`/`--max-` for `pdps`, `edps`, `dps`, `aps`, `crit`, `armour`, `evasion`, `energy-shield`, `spirit`, `block`, `rune-sockets`; plus `--max-level`, `--min-item-level`, `--max-price` (not negative). `--league` ignores case.
- **Live price check** (same filters; 1 search + up to 2 fetch requests, cached 5 min). **Opt-in, off by default:** it uses the trade site's undocumented API (`api/trade2`), which is not approved by Grinding Gear Games and is used at the user's own risk. It runs only when `TRADE_PRICE_CHECK_ENABLED=true` is set in `.env` under `backend/` (or in the environment of the process, e.g. the MCP client's `env` block); `trade-link` works either way.
  ```bash
  python scripts/poe2_tool.py trade-price --name "Greentusk"
  python scripts/poe2_tool.py trade-price --category ring --rarity rare --stat "pseudo:+60 total maximum Life" --stat "pseudo:+30% total to Fire Resistance"
  ```
  - **Switched off:** it sends nothing and returns `error: price_check_disabled` with a `message` (what the feature does, the undocumented API, not approved by GGG, own risk, how to turn it on). Relay that message, do not retry, do not state or guess a price, and offer the `trade-link` URL instead. Never edit `.env` in `backend/` to turn it on unless the user asks for that.
  - **Switched on:** returns `summary`, `cheapest_price` (the cheapest listing, in its own currency), `price` (median asking price among the ~20 cheapest listings in the most common currency; not a market price), `reliability` (`listings`, `low_confidence` under 5 listings, `partial` when not every listing could be read, `mixed_currency` when under 60% share the main currency), `cheapest` listings, `total`, `url` and `disclosure` (mention it once). Pass on the caveats in `summary` when a reliability flag is true.
  - **Refusals (nothing is sent):** `rate_limited` with a "try again in N seconds/minutes" `message` (the tool uses at most half of each GGG limit and 4 new checks per minute): relay it, do not retry. `unresolved_filters` (`unresolved` list, plus `stat_candidates` for a mod that could mean several stats: retry once with the exact `text` of the candidate that is meant, or ask the user), `fuzzy_filters` (a mod was given as shorthand, not exact stat text; `fuzzy[].matched` is the stat it was read as: retry once with that exact text), `unknown_league` (`valid_leagues`), `no_filters`.
  - **Failures:** `network_error`, `trade_site_blocked` (HTTP 403/503; a 5-minute pause follows), `unexpected_response`, `trade_http_error`, `state_unavailable`, `busy`, `trade_data_unavailable`: relay the `message`, give no price, do not retry in the same turn.
- Pass `--category`, `--name` and `--stat` in **English** PoE 2 terms. Exact lines from the Turkish client (`--category "Yüzük" --stat "Maksimum cana +60"`) are translated with the game's own text table; other languages are not.

## 2. Updating the Passive Tree for Newer PoE 2 Patches

```bash
cd backend
python scripts/update_tree.py 1_0
```

## 3. Rules
- Always query in **English** PoE 2 terminology (even if the user asks in Turkish or another language).
- Never confuse **PoE 1** mechanics with **PoE 2** mechanics.
- Trust deterministic numbers from `poe2_tool.py`, `backend/app/item_parser.py`, and `backend/app/pob_parser.py`.
- Keep official PoE 2 item, skill, ascendancy, and passive node names in English when replying in another language.
