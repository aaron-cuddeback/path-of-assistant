"""Strictly typed prompt assembly, class/node detection, and passive-plan helpers for app.agent."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from app._agent_text import (
    OWNS_CLASS_RE,
    OWNS_PASSIVE_RE,
    is_equip_statement,
    statement_clauses,
    user_prose,
)
from app._agent_types import (
    ObjDict,
    ObjMap,
    StrDict,
    StrList,
    as_dict_list,
    as_int,
)

# Common Turkish class words mapped to PoE 2 English class names.
TR_CLASS_MAP: StrDict = {
    "okçu": "Ranger",
    "okcu": "Ranger",
    "büyücü": "Sorceress",
    "buyucu": "Sorceress",
    "cadı": "Witch",
    "cadi": "Witch",
    "savaşçı": "Warrior",
    "savasci": "Warrior",
    "keşiş": "Monk",
    "kesis": "Monk",
    "paralı asker": "Mercenary",
}

_REMOVED_GUIDE_NOTE = "No build guide is attached now: disregard any guide from earlier messages."
_MAX_DETECTED_NODES = 6
_MIN_NODE_NAME_LEN = 5


class PassiveTreePort(Protocol):
    """Minimal structural interface required from PassiveTreeEngine or test doubles."""

    @property
    def version(self) -> str: ...
    @property
    def ascendancy_to_class(self) -> Mapping[str, str]: ...
    @property
    def class_start_ids(self) -> Mapping[str, str]: ...
    @property
    def nodes(self) -> Mapping[str, ObjMap]: ...

    def for_character(self, class_name: str = "", ascendancy: str = "") -> PassiveTreePort: ...

    def plan_from_allocated(self, allocated_ids: list[str], targets: list[str]) -> ObjDict: ...

    def plan_path(self, start: str, targets: list[str]) -> ObjDict: ...


TreeLoader = Callable[[], PassiveTreePort]
AllocatedIdsFn = Callable[[ObjMap | None], StrList]


@dataclass(frozen=True)
class PromptContextSections:
    """Pre-formatted prompt context blocks passed into pure prompt builders."""

    memory: str = ""
    build: str = ""
    squire: str = ""
    guide: str = ""


def _match_ascendancy(tree: PassiveTreePort, lower: str) -> tuple[str | None, str | None]:
    for asc, base_cls in tree.ascendancy_to_class.items():
        if re.search(rf"\b{re.escape(asc)}\b", lower):
            return base_cls.title(), asc.title()
    return None, None


def _match_english_class(tree: PassiveTreePort, lower: str) -> str | None:
    for cls_name in tree.class_start_ids:
        if re.search(rf"\b{re.escape(cls_name)}\b", lower):
            return cls_name.title()
    return None


def _match_turkish_class(lower: str) -> str | None:
    for tr_word, eng_cls in TR_CLASS_MAP.items():
        if tr_word in lower:
            return eng_cls
    return None


def _match_base_class(tree: PassiveTreePort, lower: str) -> str | None:
    return _match_english_class(tree, lower) or _match_turkish_class(lower)


def _eligible_node_name(raw_node: ObjMap, seen: set[str]) -> str | None:
    if raw_node.get("isOnlyImage"):
        return None
    if not (raw_node.get("isKeystone") or raw_node.get("isNotable")):
        return None
    name = str(raw_node.get("name") or "").strip()
    name_lower = name.lower()
    if len(name_lower) < _MIN_NODE_NAME_LEN or name_lower in seen:
        return None
    return name


def _match_tree_nodes(tree: PassiveTreePort, lower: str) -> StrList:
    matched: StrList = []
    seen: set[str] = set()
    for raw_node in tree.nodes.values():
        name = _eligible_node_name(raw_node, seen)
        if name is None or name.lower() not in lower:
            continue
        seen.add(name.lower())
        matched.append(name)
        if len(matched) >= _MAX_DETECTED_NODES:
            break
    return matched


def detect_class_and_nodes(
    text: str,
    fallback_class: str = "",
    fallback_ascendancy: str = "",
    *,
    tree_loader: TreeLoader,
) -> tuple[str | None, str | None, StrList]:
    """Detect mentioned class, ascendancy, and up to 6 keystones/notables."""
    tree = tree_loader()
    lower = text.lower()
    detected_class, detected_asc = _match_ascendancy(tree, lower)
    if not detected_class:
        detected_class = _match_base_class(tree, lower)
    view = tree.for_character(detected_class or fallback_class, detected_asc or fallback_ascendancy)
    return detected_class, detected_asc, _match_tree_nodes(view, lower)


def _owns_named_entity(clause: str, name: str | None) -> bool:
    if not name:
        return False
    pattern = rf"\bmy\s+(?:\w+\s+)?{re.escape(name)}\b|\b{re.escape(name)}['’]?y?[ıiuü]m\b"
    return bool(re.search(pattern, clause, re.IGNORECASE))


def _clause_owns_class(clause: str, found_cls: str | None, found_asc: str | None) -> bool:
    if OWNS_CLASS_RE.search(clause):
        return True
    return _owns_named_entity(clause, found_cls) or _owns_named_entity(clause, found_asc)


def _merge_nodes(target: StrList, found_nodes: StrList) -> None:
    target.extend(node for node in found_nodes if node not in target)


def _apply_stated_clause(
    clause: str,
    state: tuple[str | None, str | None, StrList],
    *,
    fallback_class: str,
    fallback_ascendancy: str,
    tree_loader: TreeLoader,
) -> tuple[str | None, str | None]:
    cls, asc, nodes = state
    owns_passive = bool(OWNS_PASSIVE_RE.search(clause))
    found_cls, found_asc, found_nodes = detect_class_and_nodes(
        clause,
        cls or fallback_class,
        asc or fallback_ascendancy,
        tree_loader=tree_loader,
    )
    if owns_passive:
        _merge_nodes(nodes, found_nodes)
    if _clause_owns_class(clause, found_cls, found_asc):
        return cls or found_cls, asc or found_asc
    return cls, asc


def stated_class_and_nodes(
    text: str,
    fallback_class: str = "",
    fallback_ascendancy: str = "",
    *,
    tree_loader: TreeLoader,
) -> tuple[str | None, str | None, StrList]:
    """Class, ascendancy, and passives the message states as the user's own."""
    cls: str | None = None
    asc: str | None = None
    nodes: StrList = []
    for clause in statement_clauses(user_prose(text)):
        cls, asc = _apply_stated_clause(
            clause,
            (cls, asc, nodes),
            fallback_class=fallback_class,
            fallback_ascendancy=fallback_ascendancy,
            tree_loader=tree_loader,
        )
    return cls, asc, nodes


def _first_nonempty(*values: object) -> str:
    for value in values:
        if value:
            return str(value)
    return ""


def resolve_fallback_class_asc(
    character_memory: ObjMap | None,
    loaded_build: ObjMap | None,
) -> tuple[str, str]:
    """Pick fallback class and ascendancy from loaded build first, then character memory."""
    build = loaded_build or {}
    memory = character_memory or {}
    fallback_cls = _first_nonempty(
        build.get("class_name"),
        build.get("ascendancy"),
        memory.get("class_name"),
        memory.get("ascendancy"),
    )
    fallback_asc = _first_nonempty(build.get("ascendancy"), memory.get("ascendancy"))
    return fallback_cls, fallback_asc


def _format_allocated_plan(plan: ObjMap) -> str | None:
    if "error" in plan:
        return None
    steps = as_dict_list(plan.get("path"))
    names = " -> ".join(str(step.get("name") or step.get("type") or "") for step in steps)
    count = as_int(plan.get("new_points"), 0)
    suffix = "" if count == 1 else "s"
    detail = f": {names}" if names else " (every node named is already allocated)"
    line = f"from your allocated tree: {count} new point{suffix}{detail}"
    return (
        "### Exact Passive Path Plan (v1.0)\n"
        f"Counted {line}\n"
        "`path` is the order to allocate the new nodes in; nodes the character already has are not "
        "counted or listed.\n```json\n"
        + json.dumps(plan, indent=2, ensure_ascii=False)
        + "\n```"
    )


def _format_start_plan(plan: ObjMap) -> str:
    return (
        "### Exact Passive Path Plan (v1.0)\n```json\n"
        + json.dumps(plan, indent=2, ensure_ascii=False)
        + "\n```"
    )


def passive_plan_block(
    latest_user_text: str,
    character_memory: ObjMap | None,
    loaded_build: ObjMap | None,
    *,
    tree_loader: TreeLoader,
    allocated_ids_fn: AllocatedIdsFn,
) -> str | None:
    """Precomputed route to the keystones / notables mentioned in the message."""
    fallback_cls, fallback_asc = resolve_fallback_class_asc(character_memory, loaded_build)
    detected_cls, detected_asc, matched_nodes = detect_class_and_nodes(
        latest_user_text,
        fallback_cls,
        fallback_asc,
        tree_loader=tree_loader,
    )
    if not matched_nodes:
        return None
    active_cls = detected_cls or fallback_cls
    active_asc = detected_asc or fallback_asc
    tree = tree_loader().for_character(active_cls, active_asc)
    allocated = allocated_ids_fn(loaded_build)
    if allocated:
        formatted = _format_allocated_plan(tree.plan_from_allocated(allocated, matched_nodes))
        if formatted is not None:
            return formatted
    if not active_cls:
        return None
    return _format_start_plan(tree.plan_path(start=active_cls, targets=matched_nodes))


def _append_nonempty(parts: StrList, text: str) -> None:
    if text:
        parts.append(text)


def _context_section_list(
    sections: PromptContextSections,
    *,
    include_removed_guide_note: bool,
) -> StrList:
    items: StrList = []
    _append_nonempty(items, sections.memory)
    _append_nonempty(items, sections.build)
    _append_nonempty(items, sections.squire)
    if sections.guide:
        items.append(sections.guide)
    elif include_removed_guide_note:
        items.append(_REMOVED_GUIDE_NOTE)
    return items


def build_fresh_prompt(
    history: Sequence[Mapping[str, str]],
    *,
    system_prompt: str,
    sections: PromptContextSections,
    prior_history: str = "",
    precomputed_blocks: Sequence[str] | None = None,
    language_directive: str = "",
) -> str:
    """Build a full initial/fallback prompt without truncating system or latest message."""
    latest_user_text = str(history[-1].get("content") or "") if history else ""
    parts: StrList = [system_prompt]
    parts.extend(_context_section_list(sections, include_removed_guide_note=False))
    if prior_history:
        parts.append(f"## PRIOR CONVERSATION SUMMARY\n{prior_history}")
    if precomputed_blocks:
        parts.append("## PRECOMPUTED DETERMINISTIC DATA\n" + "\n\n".join(precomputed_blocks))
    parts.append(f"## LATEST USER MESSAGE\n{latest_user_text}")
    parts.append(
        "Use your tools as needed, then give a clear, accurate, grounded response. "
        + language_directive
    )
    return "\n\n---\n\n".join(parts)


def _resumed_context_parts(
    *,
    context_changed: bool,
    sources_rule: str,
    sections: PromptContextSections,
    stats_lines: Sequence[str],
) -> StrList:
    if context_changed:
        delta_sections = _context_section_list(sections, include_removed_guide_note=True)
        return [
            f"Web sources from now on: {sources_rule}",
            "## UPDATED BUILD / CHARACTER CONTEXT (Supersedes earlier build data)\n\n"
            + "\n\n".join(delta_sections),
        ]
    stats_text = "\n".join(stats_lines).strip()
    return [stats_text] if stats_text else []


def build_resumed_prompt(
    latest_user_text: str,
    *,
    context_changed: bool,
    sources_rule: str,
    new_instructions: str = "",
    sections: PromptContextSections | None = None,
    stats_lines: Sequence[str] = (),
    precomputed_blocks: Sequence[str] | None = None,
    closing_line: str = "",
) -> str:
    """Build a lightweight follow-up prompt for a resumed conversation."""
    parts: StrList = []
    if new_instructions:
        parts.append(f"## UPDATED INSTRUCTIONS (These replace all earlier instructions)\n\n{new_instructions}")
    parts.extend(
        _resumed_context_parts(
            context_changed=context_changed,
            sources_rule=sources_rule,
            sections=sections or PromptContextSections(),
            stats_lines=stats_lines,
        )
    )
    if precomputed_blocks:
        parts.append("## PRECOMPUTED DETERMINISTIC DATA\n" + "\n\n".join(precomputed_blocks))
    parts.append(latest_user_text)
    parts.append(closing_line)
    return "\n\n---\n\n".join(parts)


__all__ = [
    "PassiveTreePort",
    "PromptContextSections",
    "TR_CLASS_MAP",
    "build_fresh_prompt",
    "build_resumed_prompt",
    "detect_class_and_nodes",
    "is_equip_statement",
    "passive_plan_block",
    "resolve_fallback_class_asc",
    "stated_class_and_nodes",
]
