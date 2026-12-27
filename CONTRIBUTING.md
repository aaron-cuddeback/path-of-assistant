# Contributing to Path of Assistant

Thanks for your interest in contributing to **Path of Assistant**! Bug fixes, PoE 2 parser improvements, UI refinements, new local CLI adapters, MCP server enhancements, and documentation updates are all welcome.

## Project Guidelines

- **100% ToS-Safe:** Never add features that hook into the Path of Exile 2 client, read game process memory, modify game files, or automate in-game actions.
- **Zero Paid API Keys:** Keep all features compatible with local AI CLIs and free public data sources (`poe2wiki.net`, local PoB2 XML, Mobalytics public pages).
- **Keep Secrets Untracked:** Never commit local `.env` files in `backend/`, `backend/data/sessions.db`, or personal PoB2 builds.

## Local Development Setup

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/ariftahab/path-of-assistant.git
   cd path-of-assistant
   ```

2. Set up the Python backend:
   ```bash
   cd backend
   python -m venv .venv
   # Windows: .\.venv\Scripts\pip install -r requirements.txt
   # macOS/Linux: ./.venv/bin/pip install -r requirements.txt
   ```

3. Set up the Next.js frontend (for UI work):
   ```bash
   cd frontend
   npm install
   ```

See [`SETUP.md`](SETUP.md) for Full Hybrid Workspace setup and [`mcp-setup.md`](mcp-setup.md) for standalone MCP Server setup.

## Running Tests & Builds

Before opening a pull request, verify that tests pass and the static frontend builds cleanly:

### Backend Tests (pytest)
- **Windows:**
  ```powershell
  cd backend; .\.venv\Scripts\pytest.exe -v
  ```
- **macOS / Linux:**
  ```bash
  cd backend && ./.venv/bin/pytest -v
  ```

### Static Frontend Build
- **Windows:**
  ```powershell
  cd frontend; $env:NEXT_PUBLIC_API_URL=""; npm run build
  ```
- **macOS / Linux:**
  ```bash
  cd frontend && NEXT_PUBLIC_API_URL="" npm run build
  ```

## Pull Request Process

1. Create a focused branch from `main` (e.g., `fix/pob2-spirit-parse` or `feat/item-dps-crossbow`).
2. Add or update unit tests in `backend/tests/` for parser, passive tree, MCP, or API changes.
3. Keep PRs concise and fill out the Pull Request template so reviewers can test quickly.
4. Ensure all checks pass and follow the [Code of Conduct](CODE_OF_CONDUCT.md).
