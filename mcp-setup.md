# PoE 2 Oracle — MCP Server Setup Guide

> **Instructions for AI Coding Agents (Antigravity / Claude Code / OpenAI Codex / Cursor / OpenCode):**
> Use this guide when the user wants to install **Path of Assistant (PoE 2 Oracle)** as a **Model Context Protocol (MCP) server** instead of (or alongside) the full FastAPI + Next.js web application.
> - **IMPORTANT — INFORM THE USER UPFRONT:** Before proceeding with MCP-only setup, explicitly tell the user **which features are disabled in MCP mode** (see Section 1 below) so they can decide between **Full Hybrid Workspace (`SETUP.md`)**, **MCP Server only (`mcp-setup.md`)**, or **both**.
> - MCP mode requires **only Python 3.11+** (no Node.js, no frontend build, no API keys, and no `.env` file in `backend/` required).

---

## 1. What Works vs. What Is Disabled in MCP Mode

MCP mode exposes all deterministic PoE 2 calculation, passive tree, wiki, and build-import engines directly to your AI client over `stdio` — **without** running FastAPI or the Next.js web UI.

### ✅ Available in MCP Mode (18 Tools)
| Tool Name | Capability |
| --- | --- |
| `poe2_tree_search` | Offline search across all PoE 2 v1.0 Passive Skill Tree nodes (by name, stat, type, class, or ascendancy). |
| `poe2_tree_path` | Exact BFS shortest passive tree path, passive point cost, and summed route stats from any class/node to target nodes. |
| `poe2_tree_nearby` | Find notable/keystone passives within N hops of an anchor node, with optional stat filtering. |
| `poe2_wiki_search` | Live `poe2wiki.net` MediaWiki search for mechanics, items, skills, and bosses. |
| `poe2_wiki_page` | Fetch full text & metadata of an exact `poe2wiki.net` page. |
| `poe2_query_items` | Structured `poe2wiki.net` Cargo item database queries (name, class, rarity, stat). |
| `poe2_query_skills` | Structured `poe2wiki.net` Cargo skill gem queries (name, weapon restriction, stat). |
| `poe2_parse_items` | Deterministic `Ctrl+C` PoE 2 item parser (exact pDPS, eDPS, Total DPS, crit, defences, resistances). |
| `poe2_import_pob` | Import Path of Building 2 share codes, `pobb.in`, or `pastebin.com` links (authoritative `<PlayerStat>` DPS/Life/ES/Spirit/EHP/resistances, `<Config>`, items, skills, passives). |
| `poe2_list_local_pob_builds` | List saved local Path of Building 2 (`.xml`) builds on your PC. |
| `poe2_import_local_pob` | Read and parse your latest (or selected) local PoB2 `.xml` build file. |
| `poe2_parse_mobalytics` | Parse a `mobalytics.gg/poe-2/builds/...` guide directly over HTTP (zero API keys). When Mobalytics blocks automated requests the tool says so and suggests a PoB2 import instead; it does not work around the block. |
| `poe2_trade_search_link` | Build a ready-to-open `pathofexile.com/trade2` search URL with filters applied (category, unique/base, pDPS/defences, level cap, price cap, mod filters resolved to official trade stat IDs; `min_`/`max_` for pDPS, eDPS, DPS, APS, crit, armour, evasion, energy shield, spirit, block and rune sockets; mod `type` explicit, implicit, pseudo, rune, enchant, fractured, desecrated, crafted, sanctum or skill). A mod is never guessed: text that could mean several trade stats is left out of the link, named in `unresolved`, and `stat_candidates` lists the stats it could be, so the client asks again with the exact text. With `build` and `slot` it makes a PoB2-weighted search: your installed PoB2 weighs each mod by how much it improves that build. |
| `poe2_trade_price` | **Opt-in, off by default** (see "Optional: live trade price check" below). Live price check for the same filters: the cheapest listing + the median asking price among the ~20 cheapest listings, with a reliability note. Near GGG's trade rate limit it sends nothing and returns "try again in N seconds/minutes". |
| `poe2_search_gems` | Every skill and support gem with its exact effect, and only the supports that fit a given skill. Needs Path of Building 2 installed on the same PC. |
| `poe2_pob_build_section` | Raw PoB2 XML of a build you imported, part by part (items, skills, tree, Config, notes). |
| `poe2_passive_respec` | Which passives to take next, or to refund and replace, for no DPS/EHP loss, more DPS or more EHP. Every change is calculated by your installed Path of Building 2; it is the best result found, not a proven optimum. |
| `poe2_equip_compared` | Puts the item of the last overlay comparison into your session build after you say you equipped it. Needs the Path of Assistant app running. The only tool that changes anything, and only the app's own copy of the build. |

A tool that fails returns its reason as a result (`error`: `invalid_input`, `upstream_blocked`, `upstream_http_error`, `network_error` or `tool_failed`, plus a `message`) instead of a bare "Error executing tool".

### ❌ Disabled / Unavailable in MCP Mode
Because standard MCP is text/JSON tool-based, the browser-based visual workspace features from the full app are **not** available in MCP-only mode:
- **Interactive Passive Tree Canvas:** No zoom/pan visual map of the tree or highlighted allocated paths.
- **Equipment Paperdoll:** No visual gear grid with `poe2wiki.net` item artwork or hover tooltips.
- **3-Column Skills & Support Gems Grid:** No visual gem link display.
- **Visual Mobalytics Build Inspector:** No interactive variant switcher panel (raw parsed data only).
- **Drag-to-Chat:** Cannot drag items, gems, or passive nodes straight into chat.
- **Item Paste & Build Memory Modals:** No dedicated side-by-side item comparison modal or Build Memory editor UI (paste `Ctrl+C` items directly into your AI chat instead).
- **Build Environments & SQLite Session Sidebar:** No visual multi-build workspace switcher (chat history is managed by your MCP host client).
- **1-Click Local PoB2 Refresh Button & Custom Mode Toggles (`auto`/`fast`/`deep`):** Ask your AI client to call `poe2_import_local_pob` to refresh, and use your host client's own model selector.

> **Want both?** You can run the full web app (`SETUP.md`) when playing PoE 2 on a second monitor **and** register this MCP server in your AI client at the same time — they share the exact same `backend/.venv` and never conflict.

---

## 2. Prerequisites & Backend Venv Setup

Only **Python 3.11+** is required.

### Windows (PowerShell)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### macOS / Linux (Bash/Zsh)
```bash
cd backend
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt
```

All 18 tools are registered with **zero API keys and no `.env` file**. `poe2_trade_price` answers `price_check_disabled` until you opt in, `poe2_search_gems` and `poe2_passive_respec` need Path of Building 2 installed, and `poe2_equip_compared` needs the Path of Assistant app running.

### Optional: live trade price check

`poe2_trade_price` runs your trade search and reads the cheapest listings through the trade site's undocumented API (`api/trade2`). That use is not approved by Grinding Gear Games and is at your own risk, so it is off by default. While it is off the tool sends nothing and returns `error: price_check_disabled` with a message that says the same; `poe2_trade_search_link` is not affected.

To turn it on, do one of these and restart the MCP server:
- switch on **Live price check** in the app's **Settings** dialog (saved; the MCP server reads the same saved choice), or
- add the line `TRADE_PRICE_CHECK_ENABLED=true` to `.env` in `backend/` (copying from `backend/.env.example` or creating the file if you have none), or
- pass it in your client's server entry: `"env": { "TRADE_PRICE_CHECK_ENABLED": "true" }` next to `"command"` and `"args"` (Claude Code: `claude mcp add --env TRADE_PRICE_CHECK_ENABLED=true poe2-oracle -- ...`).

When it is on, every result has a `disclosure` field with this notice. The tool uses at most half of each of GGG's rate-limit rules and at most 4 new checks per minute, and refuses instead of going further.

---

## 3. Register the MCP Server in Your AI Client

Replace `<REPO_PATH>` below with the **absolute path** to your cloned repository (for example `C:/dev/poe2-rag` on Windows or `/Users/you/poe2-rag` on macOS/Linux).

### Antigravity / Claude Desktop / Cursor (JSON `mcpServers` config)

**Windows:**
```json
{
  "mcpServers": {
    "poe2-oracle": {
      "command": "<REPO_PATH>/backend/.venv/Scripts/python.exe",
      "args": ["<REPO_PATH>/backend/mcp_server.py"]
    }
  }
}
```

**macOS / Linux:**
```json
{
  "mcpServers": {
    "poe2-oracle": {
      "command": "<REPO_PATH>/backend/.venv/bin/python",
      "args": ["<REPO_PATH>/backend/mcp_server.py"]
    }
  }
}
```

Where to put the JSON config:
- **Antigravity:** MCP Servers config (`mcp_config.json`) in Antigravity settings.
- **Claude Desktop:** `claude_desktop_config.json` (`%APPDATA%\Claude\claude_desktop_config.json` on Windows, `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS).
- **Cursor:** `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global).

### Claude Code CLI
```bash
# Windows
claude mcp add poe2-oracle -- "<REPO_PATH>/backend/.venv/Scripts/python.exe" "<REPO_PATH>/backend/mcp_server.py"

# macOS / Linux
claude mcp add poe2-oracle -- "<REPO_PATH>/backend/.venv/bin/python" "<REPO_PATH>/backend/mcp_server.py"
```

### OpenAI Codex CLI
```bash
# Windows
codex mcp add poe2-oracle -- "<REPO_PATH>/backend/.venv/Scripts/python.exe" "<REPO_PATH>/backend/mcp_server.py"

# macOS / Linux
codex mcp add poe2-oracle -- "<REPO_PATH>/backend/.venv/bin/python" "<REPO_PATH>/backend/mcp_server.py"
```

---

## 4. Verify the Installation

Run the MCP test suite from `backend/`:

```powershell
# Windows
cd backend
.\.venv\Scripts\pytest.exe tests/test_mcp_server.py -v
```

```bash
# macOS / Linux
cd backend
./.venv/bin/pytest tests/test_mcp_server.py -v
```

Once registered and restarted, test it in your AI client by asking:
- *"Use `poe2_tree_path` to find the shortest path from Witch to Chaos Inoculation."*
- *"Use `poe2_list_local_pob_builds` to check my saved Path of Building 2 builds."*
