from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeGuard

from app.client_log import ClientLogWatcher
from app.config import get_settings

logger = logging.getLogger(__name__)

PREFS_PATH = Path(__file__).resolve().parent.parent / "data" / "overlay_prefs.json"
# Saved between runs. click_through is deliberately not: a freshly opened overlay must always be clickable.
PERSISTED_PREFS = ("auto_compare_clipboard", "auto_hide_outside_poe2", "opacity")
# The only file the Client.txt tailer may be pointed at through the API. PoE 2 writes logs/Client.txt
# (every path client_log.detect_client_txt_path looks for has this name).
CLIENT_LOG_FILE_NAME = "client.txt"


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def validate_client_txt_path(raw: str) -> str:
    """Return the cleaned path, or raise ValueError unless it is an existing file named Client.txt.

    An empty value is allowed: it clears the override and goes back to auto-detection.
    """
    cleaned = (raw or "").strip().strip('"')
    if not cleaned:
        return ""
    path = Path(cleaned).expanduser()
    if path.name.lower() != CLIENT_LOG_FILE_NAME:
        raise ValueError("The log path must point to Path of Exile 2's Client.txt file.")
    try:
        exists = path.is_file()
    except OSError:
        exists = False
    if not exists:
        raise ValueError("Client.txt was not found at that path.")
    return str(path)


DEFAULT_PREFS: dict[str, bool | float] = {
    "auto_compare_clipboard": True,
    "auto_hide_outside_poe2": False,
    "opacity": 0.94,
    "click_through": False,
}


def load_preferences(path: Path) -> dict[str, bool | float]:
    prefs: dict[str, bool | float] = dict(DEFAULT_PREFS)
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return prefs
    if not _is_obj_dict(parsed):
        return prefs
    raw = {str(k): v for k, v in parsed.items()}
    for key in ("auto_compare_clipboard", "auto_hide_outside_poe2"):
        val = raw.get(key)
        if isinstance(val, bool):
            prefs[key] = val
    opacity = raw.get("opacity")
    if isinstance(opacity, (int, float)) and not isinstance(opacity, bool):
        prefs["opacity"] = max(0.35, min(1.0, float(opacity)))
    return prefs


def save_preferences(path: Path, prefs: Mapping[str, bool | float]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({k: prefs[k] for k in PERSISTED_PREFS}), encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        logger.debug("Could not save overlay preferences: %s", exc)


class OverlayHub:
    """In-memory pub/sub hub connecting the native Windows overlay runner, Client.txt watcher, and WebView UI."""

    def __init__(self, prefs_path: Path = PREFS_PATH) -> None:
        settings = get_settings()
        self.prefs_path = prefs_path
        self.client_log = ClientLogWatcher(configured_path=settings.poe2_client_txt)
        self._subscribers: set[asyncio.Queue[dict[str, object]]] = set()
        self._seq: int = 0
        self.latest_comparison: dict[str, Any] | None = None
        self.latest_comparison_raw: str = ""
        self.latest_comparison_at: float = 0.0
        # What the "I equipped it" action needs about the comparison on screen: ``session_id``,
        # ``pob_text`` (the English text PoB2 read), ``slot_fixed`` (the player picked the slot),
        # ``compared_at`` (when the item was compared; a background update does not reset it) and
        # ``applied`` once the item was equipped into the session build.
        self.latest_comparison_meta: dict[str, Any] = {}
        self.preferences: dict[str, bool | float] = load_preferences(prefs_path)

    def subscribe(self) -> asyncio.Queue[dict[str, object]]:
        q: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, object]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event_type: str, payload: Mapping[str, Any]) -> dict[str, object]:
        self._seq += 1
        event: dict[str, object] = {
            "type": event_type,
            "seq": self._seq,
            "ts": time.time(),
            "payload": dict(payload),
        }
        stale: list[asyncio.Queue[dict[str, object]]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    stale.append(q)
        for q in stale:
            self._subscribers.discard(q)
        return event

    def record_comparison(
        self,
        raw_text: str,
        comparison: Mapping[str, Any],
        *,
        source: str = "manual",
        update: bool = False,
        meta: Mapping[str, Any] | None = None,
    ) -> dict[str, object]:
        """Publish a comparison. ``update`` refreshes the card already shown without reopening it.

        ``meta`` replaces ``latest_comparison_meta`` for a new comparison and is merged into it for
        an update (so a background update keeps ``compared_at``).
        """
        comp_dict = dict(comparison)
        self.latest_comparison_raw = raw_text
        self.latest_comparison = comp_dict
        self.latest_comparison_at = time.time()
        meta_in = dict(meta) if meta is not None else {}
        if update:
            self.latest_comparison_meta = {**self.latest_comparison_meta, **meta_in}
        else:
            self.latest_comparison_meta = {"compared_at": self.latest_comparison_at, **meta_in}
        return self.publish(
            "item_compared",
            {
                "source": source,
                "raw_text": raw_text,
                "comparison": comp_dict,
                "update": update,
            },
        )

    def clear_comparison(self) -> dict[str, object]:
        self.latest_comparison_raw = ""
        self.latest_comparison = None
        self.latest_comparison_at = 0.0
        self.latest_comparison_meta = {}
        return self.publish("comparison_cleared", {})

    def poll_client_log(self) -> dict[str, object]:
        changed, state = self.client_log.poll()
        if changed:
            self.publish("client_log", state)
        return state

    def update_config(
        self,
        *,
        client_txt_path: str | None = None,
        auto_compare_clipboard: bool | None = None,
        auto_hide_outside_poe2: bool | None = None,
        opacity: float | None = None,
        click_through: bool | None = None,
    ) -> dict[str, object]:
        if client_txt_path is not None:
            # Raises ValueError (HTTP 400) for anything but an existing Client.txt: this endpoint
            # must not be a way to make the server open and tail arbitrary files.
            log_state = self.client_log.set_path(validate_client_txt_path(client_txt_path))
            self.publish("client_log", log_state)
        if auto_compare_clipboard is not None:
            self.preferences["auto_compare_clipboard"] = bool(auto_compare_clipboard)
        if auto_hide_outside_poe2 is not None:
            self.preferences["auto_hide_outside_poe2"] = bool(auto_hide_outside_poe2)
        if opacity is not None:
            self.preferences["opacity"] = max(0.35, min(1.0, float(opacity)))
        if click_through is not None:
            self.preferences["click_through"] = bool(click_through)
        if any(v is not None for v in (auto_compare_clipboard, auto_hide_outside_poe2, opacity)):
            save_preferences(self.prefs_path, self.preferences)
        self.publish("preferences", dict(self.preferences))
        return {
            "preferences": dict(self.preferences),
            "client_log": self.client_log.state.to_dict(),
        }


overlay_hub = OverlayHub()
