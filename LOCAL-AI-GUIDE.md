# Hit Your Antigravity Free Limit? Upgrade or Run 100% Local Guide

**Hit your free weekly limit in Antigravity?** You have two main paths: **upgrade to a paid plan** (easiest, zero GPU usage) or **run a local AI model on your own PC for $0 with zero limits**.

---

## Option A — Want to Upgrade to a Paid Plan? (Easiest, No GPU Load)

If you don't want to set up local AI or share GPU memory with PoE 2, you can upgrade to a paid plan — or plug in a subscription you **already pay for**:

- **Antigravity / Google AI Pro (Easiest — zero extra setup):** Upgrade at **[antigravity.google/pricing](https://antigravity.google/pricing)**. Unlocks much higher limits and stronger models (`Gemini 4 Neon`) right inside Path of Assistant — nothing else to install.
- **ChatGPT Plus / Pro (`Codex CLI`):** Subscribe at **[chatgpt.com/pricing](https://chatgpt.com/pricing)** (or use your existing subscription), install Codex CLI (`codex login`), and select **Codex CLI** in **Settings → AI CLI**.
- **GitHub Copilot (`copilot`):** Subscribe at **[github.com/features/copilot/plans](https://github.com/features/copilot/plans)**, install the Copilot CLI, and select **GitHub Copilot CLI** in **Settings**.
- **Cursor (`cursor`):** Subscribe at **[cursor.com/pricing](https://cursor.com/pricing)**, install the Cursor Agent CLI, and select **Cursor Agent** in **Settings**.

*(Note on Claude: Anthropic's consumer terms prohibit routing Claude Pro/Max subscriptions through third-party apps, so we do not recommend buying Claude Pro for this.)*

---

## Option B — Want to Run 100% Locally for $0 With Zero Limits?

**Yes — you can run Path of Assistant completely on your own PC with zero accounts, zero subscriptions, and zero usage limits.** This guide assumes zero AI experience — compare the options below, then follow the 4 steps.

| Option | Cost | Limits | GPU Load While Playing PoE 2 | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **1. 100% Local (Ollama + OpenCode)** *(guide below)* | **$0** | **None (unlimited)** | Uses your GPU VRAM | Players with a **12 GB+ VRAM GPU** who want zero accounts & zero limits |
| **2. Hybrid Mode (Antigravity Free + Local Ollama Fallback)** | **$0** | **Unlimited** *(cloud first, local fallback)* | **None** until free quota runs out | **Most players** — fast cloud answers normally, unlimited local backup when quota hits |
| **3. Free Cloud Fallback (`OpenCode` free models or `Qwen Code`)** | **$0** | Generous free tiers | **None** | Players with **8 GB GPU / laptops** who don't want local AI slowing down PoE 2 |

> [!TIP]
> **Free Cloud Alternative (Zero GPU Usage):**
> If your PC has an 8 GB GPU or no dedicated GPU and you don't want Ollama sharing VRAM with PoE 2, you can install **OpenCode** (Step 2 below) and use one of the free cloud models listed in [OpenCode Zen](https://opencode.ai/docs/zen/) *(note: free model lists change over time and some may use prompts for training — check the page first)*, or install **Qwen Code** (`qwen`) with a free Qwen account. Set it as your **Fallback CLI** in Settings so it only activates when Antigravity runs out of quota.

---

## First: What Already Runs 100% Locally Without Any AI?

Before you even install a local AI model, these features in Path of Assistant **never use an AI quota** and work offline/locally with zero limits:

- **Path of Building 2 sync** (Offence, Defence, Act resistances, skills, gear)
- **In-Game Overlay `Ctrl+C` Item Compare** (exact PoB2 character DPS before → after)
- **Item Ratings & Upgrade Mod Finder** (powered directly by your local PoB2 engine)
- **Interactive Passive Tree** (shortest-path point calculation)
- **Build Guide Checklist** (`.build` / Mobalytics `.zip`)

Only the **AI Chat** and **Quick AI** overlay button use an AI model. To make those unlimited and 100% local, you install two free, open-source tools:

1. **Ollama** — downloads and runs an AI model directly on your graphics card (GPU).
2. **OpenCode** — the free bridge CLI that lets Path of Assistant talk to Ollama.

---

## Before You Start: Can Your PC Run Local AI While Playing PoE 2?

Path of Exile 2 already uses a lot of graphics card memory (**VRAM**). A local AI model shares that same VRAM, so pick a model size that fits your GPU:

| Your GPU VRAM | Recommended Model | What to Expect While Playing PoE 2 |
| :--- | :--- | :--- |
| **8 GB** *(e.g. RTX 3060 Ti, 4060)* | `qwen3:4b` or `qwen3:8b` | Works, but `8b` may cause brief FPS dips while answering. Consider **Hybrid Mode** below. |
| **12–16 GB** *(e.g. RTX 3060 12GB, 4070, 4080, 5070 Ti)* | `qwen3:8b` or `qwen3:14b` | **Sweet spot** — smooth gameplay and solid build advice. |
| **24 GB+** *(e.g. RTX 3090, 4090, 5090, or Mac 32GB+)* | `qwen3:14b` or `qwen3:30b` | Fast replies and reliable tool use even with PoE 2 open. |
| **No dedicated GPU / Integrated graphics** | `qwen3:4b` | Runs on CPU/RAM — replies will be slow (30–90+ seconds). **Hybrid Mode** is strongly recommended. |

> [!TIP]
> **Best of Both Worlds — Hybrid Mode (Recommended for most players):**
> You don't have to give up Antigravity! In Path of Assistant **Settings**, you can keep **Antigravity** as your main **AI CLI** (fast cloud answers, zero GPU usage while playing) and set **OpenCode (Ollama)** as your **Fallback CLI**. Whenever Antigravity hits its weekly limit, Path of Assistant automatically switches to your unlimited local Ollama model without interrupting your session.

---

## Step 1 — Install Ollama & Download a Model *(~5 minutes)*

1. Download and install **Ollama** from **[ollama.com/download](https://ollama.com/download)** (click Next → Install, just like any normal app).
2. Once installed, open **PowerShell** (Windows: press `Win`, type `PowerShell`, press Enter) or **Terminal** (macOS/Linux).
3. Download a model that matches your GPU from the table above. For example, for 12–16 GB VRAM:

   ```bash
   ollama pull qwen3:8b
   ```

   *(Wait for the download to finish — `qwen3:8b` is ~5 GB. We recommend the **Qwen 3** family because Path of Assistant relies on tool calling to check your passive tree, PoB2 gems, wiki, and trade links.)*

4. **Important — Increase Context Length in Ollama:**
   Path of Assistant sends your full PoB2 build summary along with each question.
   - Click the **Ollama icon** in your system tray (bottom-right near the clock on Windows, top bar on macOS) → **Settings**.
   - Set **Context Length** to **32768 (32k)** (or **65536 / 64k** if you have 16 GB+ VRAM).

---

## Step 2 — Install OpenCode *(~2 minutes)*

OpenCode is the free open-source CLI that connects Path of Assistant to Ollama.

### Windows
Choose **either** option:

- **Option A — Standalone binary (no Node.js needed):**
  Download the Windows CLI binary from **[opencode.ai](https://opencode.ai)** and add its folder to your Windows `PATH`.
- **Option B — Via Node.js (easiest if you have or install [Node.js LTS](https://nodejs.org/)):**
  Open a **new** PowerShell window and run:
  ```powershell
  npm install -g @opencode/cli
  ```

### macOS / Linux
```bash
curl -fsSL https://opencode.ai/v2/install | bash
```
*(Or `npm install -g @opencode/cli` if you already use Node.js.)*

Verify it installed by running:
```bash
opencode --version
```
If it prints a version number, you're ready for Step 3.

---

## Step 3 — Connect OpenCode to Ollama *(~1 minute)*

### Easiest Way (Automatic)
In your terminal, run:
```bash
ollama launch opencode --config
```
Ollama will write the OpenCode configuration file for you automatically.

### Manual Way (If the command above isn't available)
Create the file:
- **Windows:** `%USERPROFILE%\.config\opencode\opencode.json`
  *(You can paste `%USERPROFILE%\.config\opencode` into File Explorer's address bar — create the `opencode` folder if it doesn't exist yet.)*
- **macOS / Linux:** `~/.config/opencode/opencode.json`

Paste this inside (replace `qwen3:8b` with the exact model name you pulled in Step 1):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "model": "ollama/qwen3:8b",
  "provider": {
    "ollama": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Ollama (Local)",
      "options": {
        "baseURL": "http://127.0.0.1:11434/v1"
      },
      "models": {
        "qwen3:8b": {
          "name": "qwen3:8b",
          "tools": true
        }
      }
    }
  }
}
```

> [!NOTE]
> On Windows, keep `127.0.0.1` instead of `localhost` in `baseURL` — this avoids Windows IPv6 connection delays.

### Verify the Connection
Run this in your terminal:
```bash
opencode models
```
You should see `ollama/qwen3:8b` (or your chosen model) in the list.

---

## Step 4 — Turn It On in Path of Assistant *(~30 seconds)*

1. **Restart Path of Assistant** *(important: if the app was already open before you installed OpenCode, close it and run `stop_app.ps1` / relaunch from the Desktop shortcut so it detects the new `opencode` command)*.
2. Click the **Settings** gear icon (⚙) in the top-right corner of Path of Assistant.
3. Choose how you want to use it:
   - **100% Local & Unlimited Mode:**
     - Set **AI CLI** → **OpenCode**
     - Under **OpenCode model**, select `ollama/qwen3:8b` (your local model)
   - **Hybrid Mode (Antigravity + Unlimited Local Fallback):**
     - Keep **AI CLI** → **Antigravity (agy)**
     - Set **Fallback CLI** → **OpenCode**
     - Under **OpenCode model**, select `ollama/qwen3:8b`
4. Close Settings and ask a question in chat — it applies immediately from your very next message!

---

<details>
<summary><strong>Optional Alternative: Using LM Studio Instead of Ollama</strong></summary>

If you prefer **LM Studio**'s graphical interface:
1. Download **[LM Studio](https://lmstudio.ai/)**, search for a tool-calling model (e.g. `Qwen3-8B` or `Qwen3-14B`), and load it.
2. Go to LM Studio's **Developer** tab and click **Start Server** (runs at `http://127.0.0.1:1234`).
3. In `%USERPROFILE%\.config\opencode\opencode.json` (or `~/.config/opencode/opencode.json`), point OpenCode to LM Studio:
   ```json
   {
     "$schema": "https://opencode.ai/config.json",
     "provider": {
       "lmstudio": {
         "npm": "@ai-sdk/openai-compatible",
         "name": "LM Studio (Local)",
         "options": {
           "baseURL": "http://127.0.0.1:1234/v1"
         }
       }
     }
   }
   ```
4. Restart Path of Assistant and select **OpenCode** + your `lmstudio/...` model in **Settings**.

</details>

---

## Troubleshooting

- **`OpenCode (not installed)` is greyed out in Settings:**
  Path of Assistant only sees tools that were on your system `PATH` when the server started. Fully stop and relaunch Path of Assistant (on Windows, run `stop_app.ps1` or restart your PC once after installing Node.js/OpenCode).
- **My Ollama model doesn't show up in the Settings dropdown:**
  1. Make sure **Ollama** is running (check the system tray icon).
  2. Run `opencode models` in PowerShell/Terminal. If your model isn't listed there, double-check the path and JSON formatting of `opencode.json` in Step 3.
- **Replies time out on big questions:**
  Local models take longer than cloud models, especially on large builds. Open `.env` inside the `backend/` directory of your Path of Assistant folder (Windows installer default: `%LOCALAPPDATA%\PathOfAssistant\backend\.env`), change `CLI_TIMEOUT_SECONDS=120` to `CLI_TIMEOUT_SECONDS=300`, and restart the app.
- **PoE 2 FPS drops while the AI is replying:**
  Your GPU is sharing VRAM between PoE 2 and Ollama. Try a smaller model (`qwen3:4b` or `qwen3:8b`), or switch to **Hybrid Mode** (Antigravity as Main AI CLI + OpenCode/Ollama as Fallback CLI).
- **The AI gives strange answers or ignores my build stats:**
  Make sure you are using a model with good tool-calling support (like `qwen3:8b` or `qwen3:14b`) and that Ollama's **Context Length** is set to at least **32768 (32k)**. Smaller local models are still less reliable than large cloud models on complex PoE 2 mechanics, so always trust the deterministic numbers shown in the Equipment Paperdoll and Overlay cards.
