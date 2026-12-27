<div align="center">

<img src="assets/poe2-oracle.png" alt="Path of Assistant logo" width="84" />

# Path of Assistant

**The AI chatbot for Path of Exile 2 that knows your build. Import it from Path of Building 2 and ask anything.**
100% ToS-safe · Zero paid LLM API keys · Powered by 9 local AI CLIs + deterministic PoE 2 engines.

<p>
  <a href="https://github.com/ariftahab/path-of-assistant/releases/latest"><img src="https://img.shields.io/github/v/release/ariftahab/path-of-assistant?style=flat-square&color=9a2c2c&labelColor=161113&label=release" alt="Latest release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/ariftahab/path-of-assistant?style=flat-square&color=5c1d23&labelColor=161113" alt="MIT License" /></a>
  <a href="https://buymeacoffee.com/ariftahab"><img src="https://img.shields.io/badge/support-%E2%99%A5-c4272c?style=flat-square&labelColor=161113" alt="Support Path of Assistant" /></a>
</p>

<p>
  <a href="https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-Setup.exe"><img src="https://img.shields.io/badge/Windows-Setup.exe-9a2c2c?style=for-the-badge&logo=windows&logoColor=white&labelColor=161113" alt="Download for Windows" /></a>
  &nbsp;
  <a href="#macos"><img src="https://img.shields.io/badge/macOS-One--Line_Install-5c1d23?style=for-the-badge&logo=apple&logoColor=white&labelColor=161113" alt="Download for macOS" /></a>
  &nbsp;
  <a href="#linux"><img src="https://img.shields.io/badge/Linux-One--Line_Install-5c1d23?style=for-the-badge&logo=linux&logoColor=white&labelColor=161113" alt="Download for Linux" /></a>
</p>

<p>
  <a href="https://pathofassistant.ariftahab.dev/">Website</a>
  &nbsp;·&nbsp;
  <a href="https://pathofassistant.ariftahab.dev/#workspace">Videos</a>
  &nbsp;·&nbsp;
  <a href="https://pathofassistant.ariftahab.dev/dps-calculator/">Weapon DPS Calculator</a>
  &nbsp;·&nbsp;
  <a href="https://pathofassistant.ariftahab.dev/pob2-ai/">How It Uses PoB2</a>
  &nbsp;·&nbsp;
  <a href="mcp-setup.md">MCP Server</a>
  &nbsp;·&nbsp;
  <a href="LOCAL-AI-GUIDE.md">100% Local AI Guide</a>
</p>

<br />

<a href="https://pathofassistant.ariftahab.dev/#workspace">
  <img src="docs/assets/screen-equipment.png" alt="Path of Assistant workspace showing Equipment Paperdoll with rune sockets, 3-card PoB2 summary, and AI build chat" width="920" />
</a>

<sub><em>Equipment Paperdoll with visual rune sockets, live 3-card PoB2 summary (Offence / Defence / Resistances with Act penalties), and grounded AI build chat.</em></sub>

</div>

---

## Quick Install

| Platform | Recommended | Archive | Headless PoB2 Engine |
| :--- | :--- | :--- | :--- |
| **Windows 10/11** | **[⬇ `PathOfAssistant-Setup.exe`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-Setup.exe)** *(1-click)* | [`PathOfAssistant-win.zip`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-win.zip) | Built-in (`lua51.dll`) |
| **macOS** | **[One-line install](#macos)** *(creates `.app`)* | [`PathOfAssistant-macos.tar.gz`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-macos.tar.gz) | Optional: `brew install luajit` |
| **Linux** | **[One-line install](#linux)** *(no `sudo`)* | [`PathOfAssistant-linux.tar.gz`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-linux.tar.gz) | Optional: `libluajit-5.1` |

### Windows

<sub>No terminal, Git, Node.js, admin rights, or paid API keys required.</sub>

1. **Download and double-click [`PathOfAssistant-Setup.exe`](https://github.com/ariftahab/path-of-assistant/releases/latest/download/PathOfAssistant-Setup.exe).**
   *(Unsigned open-source app — if Windows SmartScreen shows **"Windows protected your PC"**, click **More info → Run anyway**.)*
2. **Sign in with your free Google account** when your browser opens (Setup installs Python and the free Antigravity CLI automatically if missing).
3. **Done.** Launches automatically, adds a Desktop shortcut, and updates inside the app (**Settings → Update**).

### macOS

<sub>No Node.js, Git, or <code>sudo</code> required (Python 3.11+). Installs to <code>~/Library/Application Support/PathOfAssistant</code> and creates <code>~/Applications/Path of Assistant.app</code> (Spotlight / Finder / Dock). Safe to re-run — never overwrites <code>backend/.env</code> or <code>backend/data/</code>.</sub>

```bash
curl -fsSL https://github.com/ariftahab/path-of-assistant/releases/latest/download/install-macos.sh | bash
```

<sub>The native <a href="https://github.com/stevep51/PathOfBuilding-PoE2-MacOS">Path of Building (PoE2).app</a> is found in your Applications folder. If item ratings say LuaJIT is missing, run <code>brew install luajit</code> for headless PoB2 Item Ratings, Upgrades &amp; exact character DPS swaps.</sub>

### Linux

<sub>No Node.js, Git, or <code>sudo</code> required (Python 3.11+). Installs to <code>~/.local/share/PathOfAssistant</code> and adds an Applications menu entry. Safe to re-run — never overwrites <code>backend/.env</code> or <code>backend/data/</code>.</sub>

```bash
curl -fsSL https://github.com/ariftahab/path-of-assistant/releases/latest/download/install-linux.sh | bash
```

<details>
<summary>Optional on Linux: enable PoB2 Item Ratings, Upgrades &amp; exact character DPS swaps (<code>libluajit-5.1</code>)</summary>

Path of Assistant can run your installed Path of Building 2 (**Rusty Path of Building**, **Flatpak**, **Wine**, or `POB2_INSTALL_DIR`) headless on Linux using system LuaJIT:

| Distribution | Command |
| :--- | :--- |
| **Debian / Ubuntu / Mint** | `sudo apt install libluajit-5.1-2` |
| **Arch / CachyOS / SteamOS** | `sudo pacman -S luajit` |
| **Fedora / Bazzite** | `sudo dnf install luajit` |

</details>

<details>
<summary>MCP Server only, other local CLIs, or AI coding agent setup</summary>

Open this repository in **Antigravity**, **Claude Code**, **OpenAI Codex**, **Cursor**, or **OpenCode** and tell it:

> *"Read `SETUP.md` and set up the entire project for me."*

Or follow [`SETUP.md`](SETUP.md) manually (Windows, macOS, Linux) or [`mcp-setup.md`](mcp-setup.md) for standalone MCP Server mode.

</details>

---

## See It in Action

<table>
  <tr>
    <td width="50%" align="center">
      <a href="https://pathofassistant.ariftahab.dev/#workspace">
        <img src="docs/assets/videos/gems-runes.jpg" alt="Video: test support gems and runes in your own Path of Building 2" width="100%" />
      </a>
      <br />
      <strong><a href="https://pathofassistant.ariftahab.dev/#workspace">▶ Test Gems &amp; Runes First</a></strong><br />
      <sub>Your own PoB2 tries support gems and runes before you spend them. Watch on the website.</sub>
    </td>
    <td width="50%" align="center">
      <a href="https://pathofassistant.ariftahab.dev/#workspace">
        <img src="docs/assets/videos/passive-points.jpg" alt="Video: where to spend your next 5 passive points" width="100%" />
      </a>
      <br />
      <strong><a href="https://pathofassistant.ariftahab.dev/#workspace">▶ Spend Your Next Passive Points</a></strong><br />
      <sub>PoB2 tries the passives on your build. Here, 5 points add 24% DPS. Watch on the website.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/screen-skills.png" alt="Skills and Support Gems Grid" width="100%" />
      <br />
      <strong>Skills &amp; Support Gems Grid</strong><br />
      <sub>Drag any skill, support gem, item, or passive straight into chat.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/screen-tree.png" alt="Interactive Passive Skill Tree" width="100%" />
      <br />
      <strong>Interactive Passive Tree</strong><br />
      <sub>Pan/zoom canvas with exact BFS shortest-path point cost &amp; summed route stats.</sub>
    </td>
  </tr>
</table>

<p align="center">
  <sub>Need help installing on Windows? <a href="https://pathofassistant.ariftahab.dev/#setup">▶ Watch the 20-second install guide</a>.</sub>
</p>

---

## What's Inside

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>Path of Building 2 Full Sync</strong><br />
      Import via share code, <code>pobb.in</code>, or <strong>1-click local PoB2 XML refresh</strong>. Reads PoB2's authoritative <code>&lt;PlayerStat&gt;</code> &amp; <code>&lt;Config&gt;</code> (DPS, Life, ES, Spirit, EHP, Act resistance penalties &amp; overcap) directly — the AI never guesses your stats.
    </td>
    <td width="50%" valign="top">
      <strong>Item Ratings, Upgrades &amp; Build Guides</strong><br />
      Rate equipped gear with PoB2's own mod tiers and removal audit, click any slot to test which mods boost your build most inside PoB2 (with a ready trade link), and load a <code>.build</code> or Mobalytics <code>.zip</code> guide to track wanted stats &amp; skills.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>Visual Workspace</strong><br />
      Equipment Paperdoll with visual rune sockets &amp; real <code>poe2wiki.net</code> artwork, 3-column Skills Grid, Passive Tree canvas, and isolated SQLite Build Environments with persistent memory.
    </td>
    <td width="50%" valign="top">
      <strong>Deterministic Local PoE 2 Engines</strong><br />
      Exact BFS passive tree pathing, deterministic <code>Ctrl+C</code> pDPS / eDPS / Crit / Resistance &amp; rune parser, live <code>poe2wiki.net</code> MediaWiki + Cargo API (12h cache), and <code>pathofexile.com/trade2</code> search link builder with official stat IDs &amp; Turkish game-text translation.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>9 Local AI CLIs — Zero Paid API Keys</strong><br />
      Works with <code>agy</code> (free Google account), <code>codex</code>, <code>opencode</code> (free or <a href="LOCAL-AI-GUIDE.md">100% local Ollama</a>), <code>cursor</code>, <code>copilot</code>, <code>qwen</code>, <code>amp</code>, <code>goose</code>, and <code>claude</code>. Switch main/fallback CLIs &amp; models anytime in <strong>Settings</strong>.
    </td>
    <td width="50%" valign="top">
      <strong>Standalone MCP Server (18 Tools)</strong><br />
      Run <code>backend/mcp_server.py</code> over <code>stdio</code> inside Antigravity, Claude Desktop/Code, Cursor, or Codex (<a href="mcp-setup.md"><code>mcp-setup.md</code></a>). Visual workspace panels remain exclusive to the full Hybrid Workspace.
    </td>
  </tr>
</table>

<p align="center">
  <a href="https://glama.ai/mcp/servers/ariftahab/path-of-assistant">
    <img src="https://glama.ai/mcp/servers/ariftahab/path-of-assistant/badges/score.svg" alt="Path of Assistant MCP server on Glama" />
  </a>
</p>

<div align="center">

[![M8ven Score](https://m8ven.ai/badge/mcp/ariftahab-path-of-assistant-7t22sn?v=f611a67f6b8e0c6cde93846b180e51fb)](https://m8ven.ai/mcp/ariftahab-path-of-assistant-7t22sn?s=readme)

</div>

> [!NOTE]
> **Trade Price Check (Opt-In, Off by Default):** Building `pathofexile.com/trade2` search links always works with zero configuration. Live price checking (`trade-price` / `poe2_trade_price`) is separate and **disabled by default** because it queries the trade site's undocumented `api/trade2` endpoints, which are **not approved by Grinding Gear Games and are used at your own risk**. Turn it on explicitly in **Settings → Live price check** (or `TRADE_PRICE_CHECK_ENABLED=true` for CLI/MCP). When enabled, every result repeats this notice, stays within half of GGG's rate-limit headers (max 4 new checks/min shared across chat, CLI, and MCP), and refuses vague or unfiltered searches rather than pricing the wrong query.

> [!CAUTION]
> **Claude Code CLI (`claude`) Note:** Anthropic's Consumer Terms of Service prohibit routing consumer Claude Pro/Max OAuth subscriptions through third-party apps. Choose `claude` only if you accept that risk or authenticate via `ANTHROPIC_API_KEY`. For a zero-cost setup without a paid AI subscription, see [No AI subscription?](SETUP.md#no-ai-subscription).

---

## In-Game Overlay (Windows)

A frameless, always-on-top HUD over Path of Exile 2 powered by the same local server — no Alt+Tab.

| Step | Action | Result |
| :---: | :--- | :--- |
| **1** | Click **Overlay** in the app *(or run `launch_overlay.vbs`)* | Mini HUD appears at the top of the screen with your current zone and build DPS. |
| **2** | Press **`Ctrl+C`** on any item in game | **Item Compare** opens with an upgrade / sidegrade / downgrade verdict and exact **character DPS before → after** (plus Life, ES, EHP &amp; uncapped resists) calculated by your installed PoB2. |
| **3** | Click **Ask AI Strategist: Should I Equip This?** | **Quick AI** answers using your real PoB2 stats, resistances, and skills. |
| **4** | Press **`"`** *(left of `1` on TR-Q, `` ` `` on US — rebindable)* | Toggles the drawer cleanly back to the mini HUD. |

<details>
<summary>Overlay details: headless PoB2 calcs, non-English items, "Equipped" local changes, ToS safety &amp; Linux/macOS</summary>

- **Exact PoB2 character DPS:** Runs your installed PoB2 calc engine silently in the background (no window, no auto-updates, nothing written to your PoB2 folder). When PoB2 cannot calculate a result, the card clearly explains why and labels weapon-only DPS as a fallback. Set a custom path via `POB2_INSTALL_DIR` in `.env` under `backend/` (copied from `backend/.env.example`).
- **Any game language:** Turkish, German, Spanish, French, Portuguese, Russian, Traditional Chinese, Japanese and Korean client copies translate instantly offline via the game's own text (`data/item_text_<language>.json`); unknown lines or other languages show weapon DPS right away and update with verified AI-translated PoB2 character DPS a few seconds later (accepted only when every number and weapon base damage matches).
- **"Equipped" keeps your build current:** Click **Equipped** on a comparison card (or tell chat *"I equipped it"* / *"taktım"*) to update the session build via PoB2 without touching your PoB2 save file. Revert anytime with **Undo all** or **Refresh PoB2**.
- **Rebindable key &amp; sticky preferences:** Rebind the drawer toggle in **Build &amp; HUD → Overlay Controls** (captured only while PoE 2 or the overlay is focused). Saves position across monitors, opacity, Auto-Compare, Auto-Hide, and click-through lock. Zone &amp; level come from read-only tailing of `logs/Client.txt`.
- **100% ToS-safe by design:** Never reads game memory, injects DLLs, modifies game files, or sends inputs to the game. Requires Windows 10/11, Edge WebView2 (preinstalled on Windows 11), and PoE 2 in **Windowed Fullscreen** or **Windowed** mode.
- **macOS / Linux:** The overlay UI works in any browser at `http://127.0.0.1:8765/overlay` (manual paste + Quick AI), without the always-on-top native window, global hotkey, or clipboard watcher.

</details>

---

## Architecture

<details>
<summary><strong>Project Structure</strong></summary>

```text
path-of-assistant/
├── backend/
│   ├── overlay_app.py            # Windows in-game overlay (WebView2, drawer hotkey, Ctrl+C watcher)
│   ├── app/
│   │   ├── agent.py              # 9-CLI streaming agent + deterministic PoE 2 precomputation
│   │   ├── main.py               # FastAPI API + static frontend host
│   │   ├── app_settings.py       # Persistent Settings dialog (CLIs, models, price check, window mode)
│   │   ├── updater.py            # In-app updater (git pull --ff-only or release archive with rollback)
│   │   ├── passive_tree.py       # PoE 2 v1.0 Passive Tree BFS & stat engine (5,443 nodes)
│   │   ├── item_parser.py        # Deterministic Ctrl+C PoE 2 item DPS, rune & resistance parser
│   │   ├── item_compare.py       # Overlay & workspace item comparison against equipped PoB2 gear
│   │   ├── rune_advice.py        # PoB2-measured runes, no socketing needed
│   │   ├── support_advice.py     # PoB2-measured support gem swaps
│   │   ├── passive_respec.py     # PoB2-measured next passive points & respec
│   │   ├── item_ratings.py       # Equipped gear mod-tier & PoB2 removal audit ratings
│   │   ├── item_upgrades.py      # PoB2-tested best upgrade mods per slot + trade links
│   │   ├── build_guide.py        # .build & Mobalytics .zip build guide checklist parser
│   │   ├── pob_engine/           # Headless PoB2 calc worker (Windows lua51.dll & Linux/macOS libluajit-5.1)
│   │   ├── item_translate.py     # Verified translation of non-English Ctrl+C items for PoB2
│   │   ├── item_text_table.py    # Offline game-text tables (Turkish, Spanish, Japanese, Korean, ...) -> English
│   │   ├── client_log.py         # Read-only PoE 2 Client.txt tailer (zone, level)
│   │   ├── overlay_state.py      # Live SSE event hub & HUD preferences
│   │   ├── pob_parser.py         # PoB2 share code / pobb.in / local XML + PlayerStat & Config
│   │   ├── mobalytics_parser.py  # Visual Mobalytics build extractor
│   │   ├── sessions.py           # SQLite Build Environments & persistent chat memory
│   │   └── tools/                # poe2wiki.net MediaWiki/Cargo, trade2 links & opt-in price check
│   ├── data/tree.json            # PoE 2 v1.0 Passive Skill Tree (5,443 nodes)
│   ├── mcp_server.py             # Standalone MCP stdio server (18 PoE 2 tools)
│   ├── scripts/                  # poe2_tool.py CLI & data refresh scripts
│   └── tests/                    # Pytest test suite (640+ tests)
├── frontend/                     # Next.js + Tailwind visual workspace & overlay UI
├── installer/                    # Windows Inno Setup (.exe) & Linux/macOS setup/install scripts (.tar.gz)
├── launch_app.ps1 / .vbs / .sh   # Desktop app launchers (Windows, Linux & macOS)
├── launch_overlay.ps1 / .vbs     # Standalone Windows in-game overlay launcher
├── stop_app.ps1 / .sh            # Stop background server (Windows, Linux & macOS)
├── .agents/ & .claude/           # Cross-agent PoE 2 Oracle skills
├── AGENTS.md / CLAUDE.md         # Multi-agent development instructions
├── SETUP.md                      # Step-by-step human & AI coding agent setup guide
└── mcp-setup.md                  # Standalone MCP Server setup guide
```

</details>

---

## Credits & Support

- **[Path of Building Community (PoE 2)](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2)** — Passive Skill Tree data (`tree.json`), PoB2 XML/share-code format, and headless calculation engine.
- **[PoE 2 Wiki (`poe2wiki.net`)](https://www.poe2wiki.net)** — Community-maintained MediaWiki & Cargo API and item/gem artwork.
- **[pobb.in](https://pobb.in)** — Supported build link source.
- **[Mobalytics](https://mobalytics.gg/poe-2)** — Build guides, added as the `.zip` the site exports. Its links can be read only while Mobalytics allows automated requests, which it currently blocks.

<p align="center">
  <br />
  If Path of Assistant helps your build, consider <a href="https://github.com/ariftahab/path-of-assistant"><strong>starring the repo</strong></a> or <a href="https://buymeacoffee.com/ariftahab"><strong>supporting the project</strong></a> ♥
  <br />
  <sub>Independent fan-made open-source project under the <a href="LICENSE">MIT License</a>. Not affiliated with or endorsed by Grinding Gear Games. Path of Exile 2 is a trademark of Grinding Gear Games.</sub>
</p>
