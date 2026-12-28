"""Protected-path rules for release packaging and disabled fail-closed updater stubs."""

from __future__ import annotations

from pathlib import Path

from app.security.updater_guard import DISABLED_MESSAGE, disabled_update_response

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RESTART_FLAG = "backend/data/update_pending.txt"
RESTART_MESSAGE = "Restart Path of Assistant to finish the update."

PROTECTED_EXACT = frozenset(
    {
        ".env",
        "backend/.env",
        "frontend/.env",
        "frontend/.env.local",
        "backend/data/sessions.db",
        "backend/data/item_translations.json",
        "backend/data/overlay_positions.json",
        "backend/data/overlay_settings.json",
        "backend/data/overlay_prefs.json",
        "backend/data/server_token",
        "backend/data/gemini_key",
    }
)
PROTECTED_PREFIXES = (
    ".git/",
    ".venv/",
    "venv/",
    "backend/.venv/",
    "backend/venv/",
    "frontend/node_modules/",
    "frontend/.next/",
    "backend/data/tmp_uploads/",
    "backend/data/pob_builds/",
    ".quarantine/",
    ".agents/",
    ".claude/",
)
PROTECTED_DATA_PREFIXES = (
    "sessions.db",
    "app_settings.json",
    ".app_settings.json.",
    "trade_price_state.",
    "trade_data_cache.json",
    "update_pending.txt",
    "server_token",
    ".server_token.",
    "gemini_key",
    ".gemini_key.",
)


def is_protected_path(rel_posix: str) -> bool:
    """Return True for personal configs, DBs, bearer tokens, agent files, venvs, and build caches."""
    norm = rel_posix.replace("\\", "/").lstrip("/")
    lower = norm.lower()
    if lower in PROTECTED_EXACT:
        return True
    if any(lower.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        return True
    if lower.startswith("backend/data/"):
        name = lower[len("backend/data/") :]
        if name.endswith(".log") or any(name.startswith(p) for p in PROTECTED_DATA_PREFIXES):
            return True
    return False


def clear_restart_flag(root: Path = PROJECT_ROOT) -> None:
    flag = root / RESTART_FLAG
    if flag.exists():
        flag.unlink()


def cancel_update_on_close() -> bool:
    return False


def schedule_update_on_close(_current_version: str) -> bool:
    return False


def trigger_restart(_root: Path = PROJECT_ROOT) -> dict[str, object]:
    return disabled_update_response("")


async def check_update_status(current_version: str, *, force: bool = False) -> dict[str, object]:
    del force
    return disabled_update_response(current_version)


async def apply_update(current_version: str, root: Path = PROJECT_ROOT) -> dict[str, object]:
    del root
    return disabled_update_response(current_version)


__all__ = [
    "DISABLED_MESSAGE",
    "PROTECTED_DATA_PREFIXES",
    "PROTECTED_EXACT",
    "PROTECTED_PREFIXES",
    "RESTART_FLAG",
    "RESTART_MESSAGE",
    "apply_update",
    "cancel_update_on_close",
    "check_update_status",
    "clear_restart_flag",
    "is_protected_path",
    "schedule_update_on_close",
    "trigger_restart",
]
