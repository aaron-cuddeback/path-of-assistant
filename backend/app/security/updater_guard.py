"""Fail-closed guard replacing the unsigned remote auto-updater."""

from __future__ import annotations

DISABLED_MESSAGE = (
    "In-app auto-updates are disabled on this hardened fork because upstream archives are unsigned. "
    "Update code manually via git and pull only verified backend/data/*.json refreshes."
)


def disabled_update_response(current_version: str) -> dict[str, object]:
    """Return a consistent fail-closed payload with zero outbound requests or disk writes."""
    return {
        "status": "disabled",
        "method": "none",
        "current_version": current_version,
        "previous_version": current_version,
        "version": current_version,
        "latest_version": None,
        "update_available": False,
        "restart_required": False,
        "can_restart": False,
        "warnings": [],
        "message": DISABLED_MESSAGE,
    }
