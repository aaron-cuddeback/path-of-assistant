# PoE 2 Oracle — Setup Guide

> **Windows users (easiest way — no terminal, Git, or Node.js):**
> Download **[`PathOfAssistant-Setup.exe`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-Setup.exe)**, double-click it (if Windows shows *"Windows protected your PC"*, click **More info → Run anyway**), sign in with your free Google account when your browser opens, and launch from the Desktop icon. It installs to `%LOCALAPPDATA%\PathOfAssistant` without admin rights.
>
> **Linux users (easiest way — no Git or Node.js):**
> Run `curl -fsSL https://github.com/ariftahab/path-of-assistant/releases/latest/download/install-linux.sh | bash` (or extract **[`PathOfAssistant-linux.tar.gz`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-linux.tar.gz)** and run `./installer/setup.sh`). It installs to `~/.local/share/PathOfAssistant` without sudo and adds an Applications menu shortcut. For PoB2 Item Ratings / Upgrades / character DPS on Linux, install `libluajit-5.1-2` (Debian/Ubuntu) or `luajit` (Arch/Fedora).
>
> **macOS users (easiest way — no Git or Node.js):**
> Run `curl -fsSL https://github.com/ariftahab/path-of-assistant/releases/latest/download/install-macos.sh | bash` (or extract **[`PathOfAssistant-macos.tar.gz`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-macos.tar.gz)** and run `./installer/setup.sh`). It installs to `~/Library/Application Support/PathOfAssistant` and creates `~/Applications/Path of Assistant.app`. For PoB2 Item Ratings / Upgrades / character DPS on macOS, install LuaJIT via `brew install luajit`.
>
> Use the guide below for **MCP Server only**, **other AI CLIs**, or setting up from source with an AI coding agent.

> **Instructions for AI Coding Agents (Antigravity / Claude Code / OpenAI Codex / Cursor / OpenCode):**
> Read this file from top to bottom and execute every step in order for the user's operating system.
> - **REQUIRED FIRST STEP — ASK THE USER ABOUT SETUP MODE & CLI:**
>   1. **First, tell the user both setup options** and ask which one they want (do **NOT** auto-pick silently):
>      - **Option 1 — Full Hybrid Workspace (Recommended):** FastAPI + Next.js desktop web app with the full visual UI (Passive Tree Canvas, Equipment Paperdoll, Skills Grid, Mobalytics visual panel, Drag-to-Chat, Build Environments) powered by a local AI CLI.
>      - **Option 2 — MCP Server Only ([`mcp-setup.md`](mcp-setup.md)):** Lightweight Python-only `stdio` MCP server (`backend/mcp_server.py`) that exposes all 18 deterministic PoE 2 tools directly inside your AI client (Antigravity, Claude Desktop/Code, Cursor, Codex). **Explicitly warn the user** that MCP-only mode does **NOT** include the visual/interactive UI (no Passive Tree Canvas, Equipment Paperdoll, Skills Grid, Mobalytics visual panel, Drag-to-Chat, Item Paste/Build Memory modals, or Build Environments sidebar).
>      - **Option 3 — Both:** Set up the Full Hybrid Workspace **and** register the MCP server using the same `backend/.venv`.
>   2. If the user chooses **Option 2 (MCP Server Only)**, switch to [`mcp-setup.md`](mcp-setup.md) and skip Node.js / frontend / `CLI_PROVIDER` setup.
>   3. If the user chooses **Option 1 or 3**, **ask which local AI CLI** they want to use as the app's runtime (`agy`, `codex`, `claude`, `opencode`, `cursor`, `copilot`, `qwen`, `amp`, or `goose`) before configuring `.env` in `backend/` (copied from `backend/.env.example`). **Also ask whether they have a paid AI subscription**; if not, follow [No AI subscription?](#no-ai-subscription) in Step 2.1.
> - Do **NOT** ask for paid LLM API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, etc.) — this app runs **100% locally via the user's chosen CLI** plus free deterministic PoE 2 tools.
> - After setup, use the bundled PoE 2 Oracle skill (`.agents/skills/poe2-oracle/SKILL.md` / `.claude/skills/poe2-oracle/SKILL.md`) whenever working on PoE 2 data, passive tree queries, or build debugging.

---

## 1. Architecture Overview

- **LLM Engine (`backend/app/agent.py`):** Configurable local AI CLI runtime (`CLI_PROVIDER` in `.env` under `backend/`), supporting:
  - **`agy`** — Antigravity CLI (`gemini-4-neon-*`, or `gemini-4-hydrogen-*` on the free plan) via `stream-json` *(default)*
  - **`codex`** — OpenAI Codex CLI (`codex exec --json --sandbox workspace-write`, with network access for the PoE 2 tools)
  - **`claude`** — Claude Code CLI (`claude -p --output-format stream-json`) *(see ToS warning below)*
  - **`opencode`** — OpenCode CLI (`opencode run --format json`) *(open-source multi-provider CLI, supports session resume)*
  - **`cursor`** — Cursor Agent CLI (`agent -p --output-format stream-json`) *(supports session resume)*
  - **`copilot`** — GitHub Copilot CLI (`copilot --allow-all-tools --allow-all-urls --silent`)
  - **`qwen`** — Qwen Code CLI (`qwen --output-format stream-json --yolo`) *(supports session resume)*
  - **`amp`** — Sourcegraph Amp CLI (`amp -x --stream-json`)
  - **`goose`** — Block Goose CLI (`goose run --output-format stream-json`)
- **Deterministic PoE 2 Engines (100% Free, Local):**
  - `tree.json` in `backend/data/`: Full PoE 2 v1.0 Passive Skill Tree (5,443 nodes, x/y coordinates, BFS shortest-path & stat aggregation).
  - `backend/app/item_parser.py`: Deterministic PoE 2 `Ctrl+C` item DPS & resistance calculator.
  - `backend/app/pob_parser.py`: Path of Building 2 (PoB2) importer (share code, `pobb.in`, and 1-click local PoB2 XML refresh) extracting authoritative `<PlayerStat>` calculations (DPS, Life/ES/Spirit, EHP, Act-adjusted resistances) and `<Config>` settings, plus `poe2wiki.net` artwork enrichment.
  - `backend/app/tools/wiki.py`: Official `poe2wiki.net` MediaWiki + Cargo JSON API (12h cache).
  - `backend/app/sessions.py`: Local SQLite database (`backend/data/sessions.db`, gitignored) storing isolated **Build Environments**, chat sessions, and pinned character memory.
- **Visual Mobalytics Build Inspector (`backend/app/mobalytics_parser.py`):**
  - Extracts `.avif` item artwork, skill/support links, and passive nodes from `https://mobalytics.gg/poe-2/builds/...` URLs (12h cache).
- **Single-Server Desktop App:** Next.js frontend is exported statically to `frontend/out` and served directly by FastAPI on `http://127.0.0.1:8765`.

---

## 2. Choose Your Local CLI Runtime & Prerequisites Check

### Step 2.1 — Ask the User Which Local CLI Runtime to Use
**AI Agent Instruction:** Ask the user directly which CLI runtime they want to configure for this app, and wait for their answer before writing `.env` in `backend/`:

1. **Antigravity (`agy`)** *(Recommended — default, permitted local binary usage. Replaces Gemini CLI, which personal Google accounts can no longer use and this app no longer supports. Works with a free Google account: the free plan has a weekly quota and Gemini 4 Hydrogen; paid plans add Gemini 4 Neon)*
2. **OpenAI Codex CLI (`codex`)** *(Uses your local Codex CLI installation)*
3. **Claude Code CLI (`claude`)** *(⚠️ **Anthropic ToS Warning:** Anthropic prohibits routing consumer Claude Pro/Max OAuth subscriptions through third-party apps and may suspend accounts. Only choose `claude` if you accept this risk or authenticate Claude Code via `ANTHROPIC_API_KEY`.)*
4. **OpenCode CLI (`opencode`)** *(Open-source multi-provider CLI — uses whichever provider/model you configured in OpenCode, or optional `provider/model` overrides)*
5. **Cursor Agent CLI (`cursor`)** *(Uses your local Cursor CLI `agent` / `cursor-agent` binary)*
6. **GitHub Copilot CLI (`copilot`)** *(Uses your local GitHub Copilot CLI installation)*
7. **Qwen Code CLI (`qwen`)** *(Open-source Qwen Code CLI with session resume)*
8. **Sourcegraph Amp CLI (`amp`)** *(Uses your local Amp CLI installation)*
9. **Block Goose CLI (`goose`)** *(Open-source Goose CLI — uses your configured Goose provider/model)*

#### No AI subscription?
Plans and free model lists change often: check the linked page before relying on it (last checked December 18, 2026).

| Option | What it needs | Limits |
| --- | --- | --- |
| **Antigravity (`agy`)** — easiest | A Google account, [$0 plan](https://antigravity.google/pricing) | Weekly quota (size not published), Gemini 4 Hydrogen only. Use the free-plan models in [Option A](#configure-local-environment) |
| **OpenCode (`opencode`) with a free model** | An OpenCode account, a model marked free in [OpenCode's list](https://opencode.ai/docs/zen/) | Some models are free for a limited time, and some may use your data for training: tell the user to read the list |
| **OpenCode with [Ollama](LOCAL-AI-GUIDE.md)** | A model downloaded with Ollama, no account | No quota and the model runs on the PC, but it shares the graphics card with the game, and small models answer less reliably. See the step-by-step **[100% Local AI Guide](LOCAL-AI-GUIDE.md)** |

**Without any AI CLI** the overlay's item compare and its PoB2 character DPS still work. The chat does not, and neither does the translation of a non-English item with a line the game text table does not know.

### Step 2.2 — Verify Base Runtimes & Chosen CLI
Verify Python, Node.js, and the **user's chosen CLI** are installed and authenticated before proceeding:

```bash
python --version    # Requires Python 3.11+ (use python3 on macOS/Linux)
node --version      # Requires Node.js 20+
```

Then verify **only the CLI the user selected**:
- If **`agy`**:
  ```bash
  agy --version
  agy models          # If not logged in, ask the user to run `agy login`
  ```
  On a paid plan use the `gemini-4-neon-*` models. On the free plan, or when `agy models` lists no Neon model, use `gemini-4-hydrogen-*` (see Option A in Section 3).
- If **`codex`**:
  ```bash
  codex --version     # If not logged in, ask the user to run `codex login`
  ```
- If **`claude`**:
  ```bash
  claude --version    # Confirm the user acknowledges the Anthropic ToS warning above
  ```
- If **`opencode`**:
  ```bash
  opencode --version  # Verify OpenCode is installed and has a configured provider/model (`opencode models`)
  ```

---

## 3. Backend Setup (Python + FastAPI + Tools)

### Windows (PowerShell)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

### macOS / Linux (Bash/Zsh)
```bash
cd backend
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

### Configure Local Environment
Write the block matching the **user's chosen CLI** into `.env` inside `backend/`:

- **Option A — Antigravity (`agy`):**
```env
CLI_PROVIDER=agy
AGY_BIN=agy
AGY_FAST_MODEL=gemini-4-neon-low
AGY_AUTO_MODEL=gemini-4-neon-medium
AGY_DEEP_MODEL=gemini-4-neon-high
AGY_TIMEOUT_SECONDS=120
```
  On the **free plan**, replace the three model lines with:
```env
AGY_FAST_MODEL=gemini-4-hydrogen-low
AGY_AUTO_MODEL=gemini-4-hydrogen-medium
AGY_DEEP_MODEL=gemini-4-hydrogen-high
```

- **Option B — OpenAI Codex CLI (`codex`):**
```env
CLI_PROVIDER=codex
CODEX_BIN=codex
# Leave model values blank to use your Codex CLI default model, or override them
CODEX_FAST_MODEL=
CODEX_AUTO_MODEL=
CODEX_DEEP_MODEL=
CLI_TIMEOUT_SECONDS=120
```

- **Option C — Claude Code CLI (`claude`):**
```env
CLI_PROVIDER=claude
CLAUDE_BIN=claude
CLAUDE_FAST_MODEL=haiku
CLAUDE_AUTO_MODEL=sonnet
CLAUDE_DEEP_MODEL=opus
CLI_TIMEOUT_SECONDS=120
```

- **Option D — OpenCode CLI (`opencode`):**
```env
CLI_PROVIDER=opencode
OPENCODE_BIN=opencode
# Leave model values blank to use your OpenCode default model, or set provider/model (e.g. google/gemini-2.5-pro)
OPENCODE_FAST_MODEL=
OPENCODE_AUTO_MODEL=
OPENCODE_DEEP_MODEL=
CLI_TIMEOUT_SECONDS=120
```

- **Option E — Cursor (`cursor`), GitHub Copilot (`copilot`), Qwen Code (`qwen`), Amp (`amp`), or Goose (`goose`):**
  Set `CLI_PROVIDER=<provider>` (and uncomment the matching `<PROVIDER>_BIN` / model variables in `backend/.env.example`; leave models blank to use the CLI's default model).

Common settings (keep in `.env` inside `backend/` for all options):
```env
# Optional
REDIS_URL=
CACHE_TTL_SECONDS=43200
MAX_PAGE_CHARS=12000
CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:8765
# Live trade price check: off by default (see below)
TRADE_PRICE_CHECK_ENABLED=false
```
*(Do NOT ask for or configure paid LLM API keys.)*

The main CLI, the fallback CLI and the model of each can also be changed later in the app's **Settings** dialog. Antigravity, Claude Code, Codex, OpenCode and Cursor show a model list there; for the others, type the model name. A choice saved there wins over `CLI_PROVIDER` / `CLI_FALLBACK_PROVIDER` in `.env` under `backend/`.

### Live Trade Price Check (Optional — off by default)
The assistant can build `pathofexile.com/trade2` search links without any setting. The live price check (`trade-price` / `poe2_trade_price`) is separate and **opt-in**: it runs the search and reads the cheapest listings through the trade site's undocumented API (`api/trade2`). That use is not approved by Grinding Gear Games and is at the user's own risk.

**AI Agent Instruction:** Leave `TRADE_PRICE_CHECK_ENABLED=false` unless the user, after being told the sentence above, asks for it. Do not turn it on by default.

- **Turn it on:** open **Settings** (gear button in the app header) and switch on **Live price check**; the choice is saved in `app_settings.json` under `backend/data/` and stays until changed. Without the app, set `TRADE_PRICE_CHECK_ENABLED=true` in `.env` under `backend/`. The setting is read on every check, so the chat, `scripts/poe2_tool.py` and the MCP server all follow it (an environment variable of the same name overrides the file).
- **While it is off:** nothing is sent; the tool returns `error: price_check_disabled` and the assistant passes on the explanation and a trade search link instead of a price.
- **While it is on:** every result carries a `disclosure` with the notice above. The tool uses at most half of each of GGG's rate-limit rules and at most 4 new checks per minute, and answers "try again in N seconds/minutes" instead of going further.

### Refresh PoE 2 Passive Skill Tree (Optional — `tree.json` is already bundled)
To update `tree.json` in `backend/data/` for a newer PoE 2 patch:
```bash
# Windows
.\.venv\Scripts\python.exe scripts\update_tree.py 1_0
# macOS / Linux
./.venv/bin/python scripts/update_tree.py 1_0
```

### Verify Backend Tests
```bash
# Windows
.\.venv\Scripts\pytest.exe -v
# macOS / Linux
./.venv/bin/pytest -v
```
Expected: All tests pass (`test_agent_prompting.py`, `test_cli_providers.py`, `test_item_parser.py`, `test_passive_tree.py`, `test_pob_parser.py`, `test_sessions.py`).

---

## 4. Frontend Build (Static Export for Single-Server App)

From the repo root:

### Windows (PowerShell)
```powershell
cd frontend
npm install
$env:NEXT_PUBLIC_API_URL=""
npm run build
```

### macOS / Linux
```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL="" npm run build
```

Expected: Static files exported cleanly into `frontend/out/`.

> **Do not create `.env` or `.env.local` inside `frontend/` for the desktop app.** If one exists and sets `NEXT_PUBLIC_API_URL`, remove that line and build again. Windows PowerShell 5.1 deletes a variable that is set to `""`, so the command above does not override the file, and the app and the overlay then show "Failed to fetch".

---

## 5. Launch the App

### Windows — Silent Desktop App + Shortcuts (Zero Terminal Window)
Run from the repo root to create Desktop and Start Menu shortcuts:
```powershell
$RepoRoot = (Get-Location).Path
$WshShell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Desktop'), "$env:APPDATA\Microsoft\Windows\Start Menu\Programs")) {
    $lnk = $WshShell.CreateShortcut((Join-Path $dir 'PoE 2 Oracle.lnk'))
    $lnk.TargetPath = 'wscript.exe'
    $lnk.Arguments = "`"$RepoRoot\launch_app.vbs`""
    $lnk.WorkingDirectory = $RepoRoot
    $lnk.IconLocation = "$RepoRoot\assets\poe2-oracle.ico,0"
    $lnk.Description = 'PoE 2 Build & Mechanics Oracle'
    $lnk.Save()
}
```
Launch immediately:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\launch_app.ps1
```
Stop background server:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop_app.ps1
```

### Linux (Launcher Scripts)
```bash
chmod +x ./launch_app.sh ./stop_app.sh
./launch_app.sh
```
Stop background server:
```bash
./stop_app.sh
```

### macOS / Manual Server Run
```bash
cd backend
./.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765
```
Then open `http://127.0.0.1:8765` in your browser.

---

## 6. Final Verification Checklist

Verify the health and passive tree endpoints after launching:
```bash
curl -s http://127.0.0.1:8765/api/health
curl -s http://127.0.0.1:8765/api/passive-tree/layout | head -c 300
```
*(On Windows PowerShell, use `Invoke-WebRequest -Uri http://127.0.0.1:8765/api/health -UseBasicParsing`.)*

- `backend_engine` must match `<chosen-provider>-cli` (e.g. `"agy-cli"`, `"codex-cli"`, `"claude-cli"`, or `"opencode-cli"`) and `cli_found` must be `true`.
- `passive_tree.nodes` must be `> 4000`.

---

## 7. Multi-Agent Skills & Conventions

This repo ships with agent instructions and skills automatically discovered by modern coding agents:
- **Antigravity / OpenAI Codex / Cursor / OpenCode:** Reads `AGENTS.md` and `.agents/skills/poe2-oracle/SKILL.md`.
- **Claude Code:** Reads `CLAUDE.md` and `.claude/skills/poe2-oracle/SKILL.md`.

All coding agents working in this repo can invoke `backend/scripts/poe2_tool.py` directly for deterministic PoE 2 passive tree pathing, wiki/Cargo lookups, and build verification.
