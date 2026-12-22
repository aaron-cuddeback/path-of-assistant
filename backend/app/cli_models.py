"""Static allowlist of Google Gemini models offered in Settings (zero subprocess spawning)."""

from __future__ import annotations

from app.ai.mcp_chat import ALLOWED_GEMINI_MODELS

ModelList = list[dict[str, str]]


def list_cli_models(provider: str = "gemini") -> ModelList:
    """Return the static allowlisted models for Gemini only."""
    if provider != "gemini":
        return []
    return [dict(item) for item in ALLOWED_GEMINI_MODELS]
