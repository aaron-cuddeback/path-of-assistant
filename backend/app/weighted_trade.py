"""PoB2-weighted trade links: a trade search that ranks items by what they do for one build.

PoB2's own ``TradeQueryGenerator`` (behind "Find best" in the desktop Trader) tries every mod a slot
can have on the loaded build and gives each trade stat a weight (``pob_engine.trade_weights``). Here
the result is cut to what the trade site accepts and handed to the normal link builder
(``tools.trade.build_trade_query``), which adds league, price and the other filters.

Nothing here searches the trade site. When PoB2 cannot weigh a slot the caller's ordinary mod search
is used instead, and ``link_type`` always says which of the two the player got.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.item_compare import POB_TO_PAPERDOLL_ALL_SETS
from app.pob_details import stored_build_xml
from app.pob_engine import pob_engine

logger = logging.getLogger(__name__)

WEIGHTED, BY_FILTERS = "pob2_weighted", "mod_filters"

# What "better" means: DPS and effective HP count the same, as in item_upgrades.score, so the link looks for
# the mods the app suggests next to it (PoB2's Trader starts with 0.5 for EHP). Movement speed is added,
# or the best boots of a search would be slow ones
STAT_WEIGHTS = (
    {"stat": "FullDPS", "weightMult": 1.0},
    {"stat": "TotalEHP", "weightMult": 1.0},
    {"stat": "EffectiveMovementSpeedMod", "weightMult": 0.5},
)
# PoB2 fills the site's complexity limit of 200 with about 32 stats. A visitor who is not logged in is
# refused any weighted sum, even one with a single stat, so the link always comes with a hint to log in
MAX_STAT_FILTERS = 16
# Mods one item can really have at the same time
_MODS_ON_ITEM = 6
# PoB2 counts in tenths of a percent; an item below 1 does nothing for the build
_LOWEST_MIN = 1.0

_REASONS = {
    "engine_unavailable": "Path of Building 2 is not available, so the mods could not be weighed for this build.",
    "engine_error": "Path of Building 2 could not weigh the mods of this slot.",
    "timeout": "Path of Building 2 took too long to weigh the mods of this slot.",
    "missing_data": "This Path of Building 2 install has no trade data (Data/QueryMods.lua).",
    "unsupported_slot": "PoB2 weighs weapons, off-hands, armour, amulet, rings and belt only. Name the slot as PoB2 does, e.g. 'Ring 1'.",
    "empty_slot": "Nothing is equipped in this slot, so PoB2 cannot tell which item class to search for.",
    "inactive_weapon_set": "PoB2 calculates this build with another weapon set, so this one cannot be weighed.",
    "no_weights": "PoB2 found no mods for this slot that would help this build enough.",
    "trade_data_mismatch": "The weighted search did not match the trade site's current data.",
}

_SLOT_KEYS = {
    **{re.sub(r"\W", "", name.lower()): name for name in POB_TO_PAPERDOLL_ALL_SETS},
    **{paperdoll.lower(): name for name, paperdoll in POB_TO_PAPERDOLL_ALL_SETS.items()},
}

BuildLink = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def pob_slot(slot: str) -> str | None:
    """'Ring 1', 'ring1' or 'leftRing' -> 'Ring 1'. None for a slot whose items PoB2 is not asked to weigh."""
    name = _SLOT_KEYS.get(re.sub(r"\W", "", str(slot or "").lower()))
    return None if not name or name.startswith(("Flask", "Charm")) else name


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def weighted_filters(answer: dict[str, Any]) -> dict[str, Any] | None:
    """The filters of ``build_trade_query`` for PoB2's answer; None when no real item could pass them."""
    query = answer.get("query") or {}
    try:
        category = query["filters"]["type_filters"]["filters"]["category"]["option"]
        minimum = _number(query["stats"][0]["value"]["min"])
    except (KeyError, IndexError, TypeError):
        return None
    mods = []
    for mod in answer.get("mods") or []:
        weight, gain = _number(mod.get("weight")), _number(mod.get("gain"))
        if mod.get("id") and weight and gain:
            mods.append({"id": str(mod["id"]), "text": str(mod.get("text") or ""), "weight": weight, "gain": gain})
    # By what a typical roll gives: the weight itself is per point, and a point of life is not a level
    mods.sort(key=lambda mod: -mod["gain"])
    if not category or minimum is None or not mods:
        return None
    if sum(mod["gain"] for mod in mods[:_MODS_ON_ITEM]) < minimum:
        return None
    level = (((query.get("filters") or {}).get("req_filters") or {}).get("filters") or {}).get("lvl") or {}
    return {
        "category": category,
        "rarity": "nonunique",
        **({"max_level": level["max"]} if level.get("max") else {}),
        "weighted_sum": {"min": max(minimum, _LOWEST_MIN), "mods": mods, "max_filters": MAX_STAT_FILTERS},
    }


def _weigh(build_xml: str, slot: str, max_level: int | None) -> tuple[dict[str, Any] | None, str]:
    """(filters, "") or (None, reason code)."""
    name = pob_slot(slot)
    if not name:
        return None, "unsupported_slot"
    try:
        answer = pob_engine.trade_weights(build_xml, name, list(STAT_WEIGHTS), max_level)
    except Exception:  # noqa: BLE001 - the ordinary link must still come out
        logger.exception("PoB2 trade weights failed for %s", name)
        return None, "engine_error"
    if not answer:
        return None, "engine_error" if pob_engine.available() else "engine_unavailable"
    if code := answer.get("unavailable"):
        logger.info("No PoB2-weighted search for %s: %s %s", name, code, answer.get("detail") or "")
        return None, code if code in _REASONS else "engine_error"
    filters = weighted_filters(answer)
    return (filters, "") if filters else (None, "no_weights")


_SEARCH_FILTERS = ("category", "item_name", "base_type", "stats")


async def build_trade_link(build_id: str, slot: str, spec: dict[str, Any], build_link: BuildLink) -> dict[str, Any]:
    """``slot_trade_link`` for the trade link tool: a stored build and whatever filters the caller gave.

    Those filters narrow the weighted search and are the whole search when PoB2 cannot weigh the slot.
    """
    build_xml, error = stored_build_xml(build_id)
    if error:
        return error
    fallback = spec if any(spec.get(key) for key in _SEARCH_FILTERS) else None
    return await slot_trade_link(build_xml, slot, spec, fallback, build_link)


async def slot_trade_link(
    build_xml: str, slot: str, extra: dict[str, Any], fallback: dict[str, Any] | None, build_link: BuildLink
) -> dict[str, Any]:
    """The trade link for a better item in ``slot``: PoB2-weighted when possible, else for ``fallback``.

    ``extra`` holds the player's own filters for the weighted search (price, league, a mod it must
    have). ``build_link`` is ``build_trade_search_link``. The result is its result plus ``link_type``
    and, for the fallback, ``weighted_unavailable`` {code, message}.
    """
    filters, code = await asyncio.to_thread(_weigh, build_xml, slot, extra.get("max_level"))
    if filters:
        # PoB2 names the item class of the slot; the player's own filters win everywhere else
        link = await build_link({**filters, **extra, "category": filters["category"]})
        if link.get("weights") and not any(str(u).startswith("category:") for u in link.get("unresolved") or []):
            return {**link, "link_type": WEIGHTED}
        if link.get("error"):
            return link  # No trade data or an unknown league: another search has the same problem
        code = "trade_data_mismatch"
    why = {"code": code, "message": _REASONS[code]}
    if fallback is None:
        return {
            "error": "weighted_unavailable",
            "message": why["message"] + " Build an ordinary link instead: give a category and the mods to look for.",
            "weighted_unavailable": why,
        }
    return {**await build_link(fallback), "link_type": BY_FILTERS, "weighted_unavailable": why}
