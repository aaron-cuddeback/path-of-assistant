"""Choices the user makes in the app's Settings dialog, saved between runs.

Kept in ``backend/data/app_settings.json`` rather than in memory because the tools that read
them (``scripts/poe2_tool.py``, ``mcp_server.py``) run as separate processes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, get_args

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, TypeAdapter, field_validator

from app.ai.mcp_chat import (
    ALLOWED_GEMINI_MODEL_IDS,
    gemini_key_source,
    resolve_gemini_api_key,
)
from app.config import CliProvider, get_settings
from app.security.secret_store import save_gemini_api_key, write_owner_only_bytes
from app.tools import trade_price

router = APIRouter()
_DICT_ADAPTER: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])

PRICE_CHECK_RISK_NOTE = (
    "Runs your trade search and reads the cheapest listings through the trade site's undocumented "
    "API (api/trade2). Grinding Gear Games' developer rules say endpoints outside their documented "
    "API must not be used, and they do not approve third-party tools. The requests carry no login "
    "and stay far below the rate limit, and no account action over a price check is documented, "
    "but the risk is yours: at minimum a temporary trade-site block for your IP if a limit is hit."
)

OPEN_IN_APP_WINDOW_KEY = "open_in_app_window"
SELECTED_MODELS_KEY = "selected_models"
UI_LANGUAGE_KEY = "ui_language"

UiLanguage = Literal["en", "tr", "de", "fr", "es", "pt", "ru", "ja", "ko", "zh-TW"]
_UI_LANGUAGES: tuple[str, ...] = get_args(UiLanguage)
CLI_LABELS = {"gemini": "Google Gemini API (MCP-only)"}


def _read(path: Path) -> dict[str, object]:
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return {}
        return _DICT_ADAPTER.validate_python(parsed)
    except (OSError, ValueError):
        return {}


def save_setting(key: str, value: object, path: Path | None = None) -> None:
    """Merge one value into the settings file (atomic replace, owner-only permissions)."""
    target = path or trade_price.SETTINGS_FILE
    data = _read(target)
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value
    write_owner_only_bytes(target, json.dumps(data, indent=2).encode("utf-8"))


def _saved_models(saved: dict[str, object]) -> dict[str, str]:
    raw = saved.get(SELECTED_MODELS_KEY)
    if not isinstance(raw, dict):
        return {}
    raw_dict = _DICT_ADAPTER.validate_python(raw)
    model = raw_dict.get("gemini")
    if isinstance(model, str) and model in ALLOWED_GEMINI_MODEL_IDS:
        return {"gemini": model}
    return {}


def apply_saved_cli_choices() -> None:
    """Apply saved Gemini model selection over defaults."""
    saved = _read(trade_price.SETTINGS_FILE)
    settings = get_settings()
    settings.cli_provider = "gemini"
    settings.selected_models = _saved_models(saved)


def ui_language() -> str:
    """The language chosen for the app's interface."""
    saved = _read(trade_price.SETTINGS_FILE).get(UI_LANGUAGE_KEY)
    return saved if isinstance(saved, str) and saved in _UI_LANGUAGES else "en"


def current_settings() -> dict[str, object]:
    status = trade_price.price_check_status()
    saved = _read(trade_price.SETTINGS_FILE)
    open_in_app_window = saved.get(OPEN_IN_APP_WINDOW_KEY)
    settings = get_settings()
    configured = bool(resolve_gemini_api_key())
    return {
        "trade_price_check": {
            "enabled": status["enabled"],
            "source": status["source"],
            "locked": status["source"] == "environment",
            "risk_note": PRICE_CHECK_RISK_NOTE,
        },
        "gemini": {
            "configured": configured,
            "source": gemini_key_source(),
        },
        "cli": {
            "provider": "gemini",
            "fallback": "",
            "models": settings.selected_models,
            "options": [
                {"id": "gemini", "label": CLI_LABELS["gemini"], "installed": configured},
            ],
        },
        "open_in_app_window": open_in_app_window if isinstance(open_in_app_window, bool) else True,
        "ui_language": ui_language(),
    }


class CliModelChoice(BaseModel):
    cli: CliProvider
    model: str  # "" = choose automatically

    @field_validator("model")
    @classmethod
    def _valid_model(cls, value: str) -> str:
        value = value.strip()
        if value and value not in ALLOWED_GEMINI_MODEL_IDS:
            raise ValueError("Unsupported Gemini model.")
        return value


class SettingsPatch(BaseModel):
    trade_price_check_enabled: bool | None = None
    open_in_app_window: bool | None = None
    ui_language: UiLanguage | None = None
    cli_model: CliModelChoice | None = None
    gemini_api_key: str | None = None


def _save_or_raise(key: str, value: object) -> None:
    try:
        save_setting(key, value)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not save the setting: {exc}") from exc


def _update_price_check_setting(enabled: bool | None) -> None:
    if enabled is None:
        return
    if trade_price.price_check_status()["source"] == "environment":
        raise HTTPException(
            status_code=409,
            detail=(
                f"The live price check is fixed by the {trade_price.ENABLE_ENV} environment "
                "variable this app was started with. Remove it to use this switch."
            ),
        )
    _save_or_raise(trade_price.SETTING_KEY, enabled)


def _update_cli_model_setting(choice: CliModelChoice | None) -> None:
    if choice is None:
        return
    saved = _saved_models(_read(trade_price.SETTINGS_FILE))
    if choice.model:
        next_models = {**saved, "gemini": choice.model}
    else:
        next_models = {k: v for k, v in saved.items() if k != "gemini"}
    try:
        _save_or_raise(SELECTED_MODELS_KEY, next_models)
    finally:
        apply_saved_cli_choices()


def _save_gemini_key_or_raise(api_key: str) -> None:
    try:
        save_gemini_api_key(api_key, trade_price.SETTINGS_FILE)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not save the setting: {exc}") from exc


@router.get("/api/settings")
async def get_settings_endpoint() -> dict[str, object]:
    return current_settings()


@router.put("/api/settings")
async def update_settings_endpoint(patch: SettingsPatch) -> dict[str, object]:
    _update_price_check_setting(patch.trade_price_check_enabled)
    if patch.open_in_app_window is not None:
        _save_or_raise(OPEN_IN_APP_WINDOW_KEY, patch.open_in_app_window)
    if patch.ui_language is not None:
        _save_or_raise(UI_LANGUAGE_KEY, patch.ui_language)
    if patch.gemini_api_key is not None:
        _save_gemini_key_or_raise(patch.gemini_api_key)
    _update_cli_model_setting(patch.cli_model)
    return current_settings()
