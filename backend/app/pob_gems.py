"""Every skill and support gem of the game, from the user's Path of Building 2 install.

PoB2 describes the gems itself (``PobEngine.all_gems``); the list is kept in ``data/pob_gems.json``
until PoB2's gem files change. Which support fits which skill follows PoB2's own rule
(``calcLib.canGrantedEffectSupportActiveSkill``).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Required, TypedDict

from app._pob_xml_types import as_dict, as_dict_list, as_str, as_str_list
from app.pob_engine import find_pob2_install, pob_engine

logger = logging.getLogger(__name__)


class GemDict(TypedDict, total=False):
    """Typed schema for a PoB2 gem entry returned by load_gems()."""

    name: Required[str]
    id: str
    type: str
    tags: str
    description: str
    family: str
    weapon: str
    tier: int | None
    effects: list[str]
    effects_max: list[str]
    types: list[str]
    exclude: list[str]
    require: list[str]
    minion_types: list[str]
    support: bool
    legacy: bool
    hidden: bool
    from_item: bool
    from_tree: bool
    lineage: bool
    enabled: bool
    unsupportable: bool
    ignore_minion: bool


GemList = list[GemDict]


CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "pob_gems.json"
_FORMAT = 3  # raise when headless.lua's poa_gems returns other fields
_DEFAULT_LIMIT = 40
_FOR_SKILL_NOTE = (
    "Supports PoB2 allows on this skill by its own skill types; another support can add a type. "
    "Only one support of the same `family` fits in one skill."
)
_NO_POB2_ERROR = "Path of Building 2 is not available, so there is no gem list. Use `wiki-search` instead."
_SHOWN_BASE_KEYS: tuple[str, ...] = (
    "name",
    "type",
    "tags",
    "tier",
    "weapon",
    "description",
    "effects",
    "effects_max",
    "family",
)
_ATTR_LABELS: tuple[tuple[str, str], ...] = (("Str", "str"), ("Dex", "dex"), ("Int", "int"))


def _file_stamp_entry(path: Path) -> str | None:
    if not path.is_file():
        return None
    stat = path.stat()
    return f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"


def _stamp(install: Path) -> str:
    files = [install / "Data" / "Gems.lua", *sorted((install / "Data" / "Skills").glob("*.lua"))]
    parts = [entry for path in files if (entry := _file_stamp_entry(path)) is not None]
    return f"{_FORMAT}|" + "|".join(parts)


def _opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _to_gem_dict(raw: Mapping[str, object]) -> GemDict:
    gem: GemDict = {"name": as_str(raw.get("name"))}
    for key in ("id", "type", "tags", "description", "family", "weapon"):
        if key in raw:
            gem[key] = as_str(raw[key])
    if "tier" in raw:
        gem["tier"] = _opt_int(raw["tier"])
    for key in ("effects", "effects_max", "types", "exclude", "require", "minion_types"):
        if key in raw:
            gem[key] = as_str_list(raw[key])
    for key in ("support", "legacy", "hidden", "from_item", "from_tree", "lineage", "enabled", "unsupportable", "ignore_minion"):
        if key in raw:
            gem[key] = bool(raw[key])
    return gem


def _wrap_gem_list(gems: Sequence[Mapping[str, object]]) -> GemList:
    return [_to_gem_dict(g) for g in gems]


def _read_cached_gems(stamp: str) -> GemList | None:
    try:
        raw: object = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    cached = as_dict(raw)
    if cached.get("stamp") != stamp:
        return None
    gems = as_dict_list(cached.get("gems"))
    return _wrap_gem_list(gems) if gems else None


def _write_cached_gems(stamp: str, gems: Sequence[Mapping[str, object]]) -> None:
    try:
        payload = json.dumps({"stamp": stamp, "gems": list(gems)}, ensure_ascii=False)
        CACHE_PATH.write_text(payload, encoding="utf-8")
    except OSError as exc:
        logger.info("Could not save the gem list: %s", exc)


def load_gems() -> GemList | None:
    """All gems, or None without a working PoB2 install."""
    install = find_pob2_install()
    if install is None:
        return None
    stamp = _stamp(install)
    cached = _read_cached_gems(stamp)
    if cached is not None:
        return cached
    raw_gems: object = pob_engine.all_gems()
    gems = as_dict_list(raw_gems)
    if not gems:
        return None
    _write_cached_gems(stamp, gems)
    return _wrap_gem_list(gems)


def _apply_stack_token(stack: list[bool], token: str, types: set[str]) -> None:
    if token in ("OR", "AND") and len(stack) > 1:
        other = stack.pop()
        stack[-1] = (stack[-1] or other) if token == "OR" else (stack[-1] and other)
        return
    if token == "NOT" and stack:
        stack[-1] = not stack[-1]
        return
    stack.append(token in types)


def _matches(expression: Sequence[str], types: set[str]) -> bool:
    """PoB2's postfix type expression: true when anything left on the stack is true."""
    stack: list[bool] = []
    for name in expression:
        _apply_stack_token(stack, name, types)
    return any(stack)


def can_support(support: Mapping[str, object], skill: Mapping[str, object]) -> bool:
    if skill.get("unsupportable"):
        return False
    types = set(as_str_list(skill.get("types")))
    exclude = as_str_list(support.get("exclude"))
    if exclude and _matches(exclude, types):
        return False
    if not support.get("ignore_minion"):
        types = types | set(as_str_list(skill.get("minion_types")))
    require = as_str_list(support.get("require"))
    return not require or _matches(require, types)


def _shown(gem: Mapping[str, object]) -> dict[str, object]:
    keys = list(_SHOWN_BASE_KEYS)
    if not gem.get("support"):
        keys.append("max_level")
    out: dict[str, object] = {k: gem[k] for k in keys if gem.get(k) not in (None, "", [], {})}
    if gem.get("lineage"):
        out["lineage"] = True
    attributes = [label for label, key in _ATTR_LABELS if gem.get(key)]
    if attributes:
        out["attribute"] = "/".join(attributes)
    return out


def _text(gem: Mapping[str, object]) -> str:
    parts = [
        as_str(gem.get("name")),
        as_str(gem.get("tags")),
        as_str(gem.get("description")),
        *as_str_list(gem.get("effects")),
    ]
    return " ".join(parts).lower()


def _granted(gem: Mapping[str, object]) -> bool:
    """A weapon, another item or the passive tree gives this skill: PoB2 does not offer it as a gem either."""
    return bool(gem.get("from_item") or gem.get("from_tree"))


def _resolve_limit(limit_arg: tuple[int, ...], limit: int | None) -> int:
    if len(limit_arg) > 1:
        raise TypeError(f"search_gems() takes at most 5 positional arguments ({4 + len(limit_arg)} given)")
    if limit_arg and limit is not None:
        raise TypeError("search_gems() got multiple values for argument 'limit'")
    if limit_arg:
        return limit_arg[0]
    return _DEFAULT_LIMIT if limit is None else limit


def _skill_entries(usable: Sequence[GemDict]) -> list[GemDict]:
    # A weapon's own attack or a skill from an item or the tree takes supports too; a real gem goes first.
    return sorted((g for g in usable if not g.get("support")), key=_granted)


def _similar_skill_names(skills: Sequence[GemDict], wanted: str) -> list[str]:
    return [as_str(g.get("name")) for g in skills if wanted in as_str(g.get("name")).lower()][:10]


def _filter_for_skill(
    usable: Sequence[GemDict],
    found: Sequence[GemDict],
    for_skill: str,
) -> tuple[list[GemDict] | None, dict[str, object]]:
    wanted = for_skill.strip().lower()
    skills = _skill_entries(usable)
    skill = next((g for g in skills if as_str(g.get("name")).lower() == wanted), None)
    if skill is None:
        return None, {"error": f"No skill named '{for_skill}'.", "similar": _similar_skill_names(skills, wanted)}
    filtered = [g for g in found if g.get("support") and can_support(g, skill)]
    return filtered, {"for_skill": as_str(skill.get("name")), "note": _FOR_SKILL_NOTE}


def _filter_by_name_and_query(
    found: Sequence[GemDict],
    name: str | None,
    query: str | None,
) -> list[GemDict]:
    result = list(found)
    if name:
        needle = name.strip().lower()
        result = [g for g in result if needle in as_str(g.get("name")).lower()]
    for word in (query or "").lower().split():
        result = [g for g in result if word in _text(g)]
    return result


def _format_gem_results(
    found: Sequence[GemDict],
    limit: int,
    out: dict[str, object],
) -> dict[str, object]:
    out["total"] = len(found)
    out["gems"] = [_shown(g) for g in found[:limit]]
    if len(found) > limit:
        out["more_names"] = [as_str(g.get("name")) for g in found[limit:]]
    return out


def _filter_by_skill_or_kind(
    usable: Sequence[GemDict],
    found: Sequence[GemDict],
    for_skill: str | None,
    kind: str,
) -> tuple[list[GemDict] | None, dict[str, object]]:
    if for_skill:
        return _filter_for_skill(usable, found, for_skill)
    if kind != "all":
        want_support = kind == "support"
        return [g for g in found if bool(g.get("support")) == want_support], {}
    return list(found), {}


def search_gems(
    name: str | None = None,
    for_skill: str | None = None,
    query: str | None = None,
    kind: str = "all",
    *limit_arg: int,
    limit: int | None = None,
) -> dict[str, object]:
    """Gems by name, by words in their text, or the supports PoB2 allows on a skill.

    ``limit`` is accepted either as the legacy 5th positional argument or as a keyword argument.
    """
    resolved_limit = _resolve_limit(limit_arg, limit)
    gems = load_gems()
    if gems is None:
        return {"error": _NO_POB2_ERROR}
    usable = [g for g in gems if not g.get("legacy") and not g.get("hidden")]
    found = [g for g in usable if not _granted(g)]
    filtered, meta = _filter_by_skill_or_kind(usable, found, for_skill, kind)
    if filtered is None:
        return meta
    out: dict[str, object] = {"source": "Path of Building 2", **meta}
    return _format_gem_results(_filter_by_name_and_query(filtered, name, query), resolved_limit, out)
