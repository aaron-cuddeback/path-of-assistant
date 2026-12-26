"""Every skill and support gem of the game, from the user's Path of Building 2 install.

PoB2 describes the gems itself (``PobEngine.all_gems``); the list is kept in ``data/pob_gems.json``
until PoB2's gem files change. Which support fits which skill follows PoB2's own rule
(``calcLib.canGrantedEffectSupportActiveSkill``).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.pob_engine import find_pob2_install, pob_engine

logger = logging.getLogger(__name__)

CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "pob_gems.json"
_FORMAT = 3  # raise when headless.lua's poa_gems returns other fields


def _stamp(install: Path) -> str:
    files = [install / "Data" / "Gems.lua", *sorted((install / "Data" / "Skills").glob("*.lua"))]
    return f"{_FORMAT}|" + "|".join(f"{f.name}:{f.stat().st_size}:{f.stat().st_mtime_ns}" for f in files if f.is_file())


def load_gems() -> list[dict[str, Any]] | None:
    """All gems, or None without a working PoB2 install."""
    install = find_pob2_install()
    if install is None:
        return None
    stamp = _stamp(install)
    try:
        cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if cached.get("stamp") == stamp and cached.get("gems"):
            return cached["gems"]
    except (OSError, ValueError, AttributeError):
        pass
    gems = pob_engine.all_gems()
    if not gems:
        return None
    try:
        CACHE_PATH.write_text(json.dumps({"stamp": stamp, "gems": gems}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.info("Could not save the gem list: %s", exc)
    return gems


def _matches(expression: list[str], types: set[str]) -> bool:
    """PoB2's postfix type expression: true when anything left on the stack is true."""
    stack: list[bool] = []
    for name in expression:
        if name in ("OR", "AND") and len(stack) > 1:
            other = stack.pop()
            stack[-1] = (stack[-1] or other) if name == "OR" else (stack[-1] and other)
        elif name == "NOT" and stack:
            stack[-1] = not stack[-1]
        else:
            stack.append(name in types)
    return any(stack)


def can_support(support: dict[str, Any], skill: dict[str, Any]) -> bool:
    if skill.get("unsupportable"):
        return False
    types = set(skill.get("types") or [])
    if support.get("exclude") and _matches(support["exclude"], types):
        return False
    if not support.get("ignore_minion"):
        types = types | set(skill.get("minion_types") or [])
    return not support.get("require") or _matches(support["require"], types)


def _shown(gem: dict[str, Any]) -> dict[str, Any]:
    keys = ["name", "type", "tags", "tier", "weapon", "description", "effects", "effects_max", "family"]
    if not gem.get("support"):
        keys.append("max_level")
    out = {k: gem[k] for k in keys if gem.get(k) not in (None, "", [], {})}
    if gem.get("lineage"):
        out["lineage"] = True
    attributes = [label for label, key in (("Str", "str"), ("Dex", "dex"), ("Int", "int")) if gem.get(key)]
    if attributes:
        out["attribute"] = "/".join(attributes)
    return out


def _text(gem: dict[str, Any]) -> str:
    return " ".join(
        [gem["name"], gem.get("tags") or "", gem.get("description") or "", *(gem.get("effects") or [])]
    ).lower()


def _granted(gem: dict[str, Any]) -> bool:
    """A weapon, another item or the passive tree gives this skill: PoB2 does not offer it as a gem either."""
    return bool(gem.get("from_item") or gem.get("from_tree"))


def search_gems(
    name: str | None = None,
    for_skill: str | None = None,
    query: str | None = None,
    kind: str = "all",
    limit: int = 40,
) -> dict[str, Any]:
    """Gems by name, by words in their text, or the supports PoB2 allows on a skill."""
    gems = load_gems()
    if gems is None:
        return {"error": "Path of Building 2 is not available, so there is no gem list. Use `wiki-search` instead."}
    usable = [g for g in gems if not g.get("legacy") and not g.get("hidden")]
    found = [g for g in usable if not _granted(g)]
    out: dict[str, Any] = {"source": "Path of Building 2"}
    if for_skill:
        wanted = for_skill.strip().lower()
        # A weapon's own attack or a skill from an item or the tree takes supports too; a real gem of that name goes first.
        skills = sorted((g for g in usable if not g.get("support")), key=_granted)
        skill = next((g for g in skills if g["name"].lower() == wanted), None)
        if skill is None:
            near = [g["name"] for g in skills if wanted in g["name"].lower()][:10]
            return {"error": f"No skill named '{for_skill}'.", "similar": near}
        found = [g for g in found if g.get("support") and can_support(g, skill)]
        out["for_skill"] = skill["name"]
        out["note"] = (
            "Supports PoB2 allows on this skill by its own skill types; another support can add a type. "
            "Only one support of the same `family` fits in one skill."
        )
    elif kind != "all":
        found = [g for g in found if bool(g.get("support")) == (kind == "support")]
    if name:
        found = [g for g in found if name.strip().lower() in g["name"].lower()]
    for word in (query or "").lower().split():
        found = [g for g in found if word in _text(g)]
    out["total"] = len(found)
    out["gems"] = [_shown(g) for g in found[:limit]]
    if len(found) > limit:
        out["more_names"] = [g["name"] for g in found[limit:]]
    return out
