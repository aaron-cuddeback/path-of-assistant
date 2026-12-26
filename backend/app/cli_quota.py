"""Disabled CLI account quota reader under shell-free Gemini MCP chat."""

from __future__ import annotations


def cli_quota(_provider: str) -> list[dict[str, object]]:
    """Return an empty quota list without spawning external CLI binaries."""
    return []
