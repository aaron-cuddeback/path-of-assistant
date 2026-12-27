from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import json
import logging
import re
import shutil
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from app._agent_build_format import (
    fill_from_snapshot,
    flatten_loaded_build,
    format_character_memory,
    format_compact_build,
    format_gear_line,
    format_passive_tree,
    format_pob_calculated_stats,
    format_pob_details,
    format_skills,
    gem_label,
    item_rune_summary,
    main_skill_note,
    main_tree_node_ids,
    skill_name,
    split_item_mods,
)
from app._agent_text import (
    ENGLISH_ITEM_TEXT_NOTE as _ENGLISH_ITEM_TEXT_NOTE,
)
from app._agent_text import (
    extract_attached_pasted_items,
    format_item_value_block,
    format_not_calculated_block,
    format_overlay_compare_block,
    format_recent_history,
    format_swap_block,
    parse_items_for_chat,
    pasted_item_texts,
    swap_for_prompt,
)
from app.ai.mcp_chat import oneshot_gemini_text, resolve_gemini_api_key, stream_gemini_mcp_turn
from app.app_settings import ui_language
from app.config import get_settings
from app.item_compare import character_unavailable
from app.item_parser import (
    ITEM_CLASS_PREFIXES,
    RARITY_PREFIXES,
    is_poe_item_text,
    parse_poe2_items,
    split_typed_text,
)
from app.passive_respec import MAX_POINTS, take_chat_result
from app.passive_tree import get_passive_tree
from app.sessions import session_store
from app.squire import format_squire_context
from app.tools.trade import cached_league

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent.parent
TMP_UPLOADS_DIR = BACKEND_DIR / "data" / "tmp_uploads"

_IMAGE_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

# asyncio.StreamReader defaults to a 64KB line-buffer limit; a single
# stream-json event line (e.g. a big tool result or long assistant turn)
# can exceed that and raise "Separator is not found, and chunk exceed the
# limit" (asyncio.LimitOverrunError), killing the whole CLI turn.
CLI_STREAM_READ_LIMIT = 16 * 1024 * 1024


_NO_WORKING_NOTES = (
    "Write only the answer for the player. Say nothing before or between tool calls, and never mention "
    "commands, file paths, shells, failed attempts or retries."
)

BASE_SYSTEM_PROMPT = """You are an expert Path of Exile 2 (PoE 2) build strategist, mechanics specialist, and gear advisor.

{today}

## Your Live PoE 2 MCP Tools (Use Them Autonomously!)
You have FULL multi-turn access to deterministic PoE 2 MCP tools. NEVER guess or say "I don't have data" without calling them first!

1. **Passive Skill Tree Tools (`tree-*` tools via MCP)**:
   - `poe2_tree_search`: Search every PoE 2 passive node with exact stats and point distance.
   - `poe2_tree_path` (passive `tree-path`): Exact shortest ordered route from the character's allocated tree (`--allocated` / `allocated` node ids copied from the `Allocated node ids` line of LOADED BUILD CONTEXT) to target nodes.
   - `poe2_tree_nearby`: Closest Keystones and Notables not yet allocated within N points.
   - `poe2_passive_respec`: Measured PoB2 passive point additions or respecs for the loaded build (`goal`: `no_loss`, `dps`, or `ehp`).

2. **Wiki, Gems, Build & Trade MCP Tools**:
   - `poe2_wiki_search` / `poe2_wiki_page`: Official `poe2wiki.net` MediaWiki API.
   - `poe2_query_items` / `poe2_query_skills`: `poe2wiki.net` Cargo structured item and skill DB.
   - `poe2_search_gems`: Every skill and support gem from installed Path of Building 2.
   - `poe2_parse_items`: Deterministic Ctrl+C clipboard item DPS and resistance parser.
   - `poe2_pob_build_section`: Read raw PoB2 sections (`Items`, `Skills`, `Tree`, `Config`, `Build`).
   - `poe2_trade_search_link`: Ready-to-open `pathofexile.com/trade2` search URL. Copy that `url` value character for character from the tool output (never retype or hand-write URLs/stat IDs). Give exactly ONE link per search you ran; to change filters, run the tool again. When a result has `stat_candidates`, run the tool once more with the exact `text` of the candidate the user meant (ask the user only if two candidates are equally plausible). Never present a link as complete while its `unresolved` is non-empty: say which filter was left out. When a trade tool returns `warnings`, pass each of its `warnings` on to the user in one line. Do not add filters the user did not ask for.
   - `poe2_trade_price`: Live price check (opt-in, off by default). If it returns `error: price_check_disabled`, tell the user it can be turned on in Settings ("Live price check"), do NOT offer to turn it on or mention config files, and run `poe2_trade_search_link` instead.
   - `poe2_equip_compared`: Updates the session build ONLY when the user plainly states they already equipped the last compared item.
   - Prefer authoritative sources: `poe2wiki.net`, `pathofexile.com`, `poe2db.tw`.
   - {sources_rule}

## Strict Rules
- You have NO shell, command-line, or arbitrary file-write access. Only query data through the provided PoE 2 MCP tools.
- Never confuse PoE 1 with PoE 2 mechanics.
- When a `LOADED BUILD CONTEXT` is present it already holds the character's complete allocated passive tree (every node, small ones counted and summed), the runes in each item and each gem's level. Use them and never say you cannot see the allocated passives, runes or skills; only for a node's neighbours, pathing or point costs use the `tree-*` tools, always with `allocated` set to its `Allocated node ids`.
- Trust deterministic DPS numbers and passive path point totals from the MCP tools and Item Parser. Never redo weapon DPS math mentally, and never call an item better or worse "on paper" when PoB2 has no result for it: say it was not calculated, name the differing stats without a verdict, and suggest pasting the item (Ctrl+C in game) to get PoB2's result.
- NEVER recommend a support gem for damage from its text alone without measured PoB2 data. Explain `condition_off` (`dps_percent_if_met` when its Config condition holds) and `nothing_calculated` effects rather than calling them weak.
- Required before you recommend, swap or rate a rune or soul core: measure it in Path of Building 2 rather than guessing or telling the user to socket one and see.
- Always respond in the **same language as the user's latest message**, even when earlier turns of the conversation were in another language, keeping official PoE 2 item, skill, ascendancy, passive node, and league names in English.
- Include clickable Markdown links to the sources you used.
- {no_working_notes}
"""


def select_model(
    user_message: str, mode: str, sources_mode: str = "wiki_only", provider: str | None = None
) -> tuple[str, str]:
    settings = get_settings()
    models = settings.cli_models_for(provider or settings.cli_provider)
    if mode == "fast":
        return models["fast"], "Fast"
    if mode == "deep":
        return models["deep"], "Deep"
    if sources_mode == "full" or (
        is_poe_item_text(user_message) and len(parse_poe2_items(user_message)) >= 2
    ):
        return models["deep"], "Auto (Deep)"
    return models["auto"], "Auto (Balanced)"


def active_quota_cooldowns() -> list[dict[str, Any]]:
    """No external CLI cooldowns exist in the MCP-only Gemini backend."""
    return []


def _note_answered_request(provider: str, model: str) -> None:
    """Count an answered request for the usage panel without ever breaking a reply."""
    try:
        session_store.record_cli_request(provider, model or "")
    except Exception:  # statistics must never cost the user their answer
        logger.warning("Could not record CLI usage", exc_info=True)
def _detect_class_and_nodes(
    text: str, fallback_class: str = "", fallback_ascendancy: str = ""
) -> tuple[str | None, str | None, list[str]]:
    tree = get_passive_tree()
    lower = text.lower()

    # Map common Turkish class words to PoE 2 English classes
    tr_class_map = {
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

    detected_class: str | None = None
    detected_asc: str | None = None

    for asc, base_cls in tree.ascendancy_to_class.items():
        if re.search(rf"\b{re.escape(asc)}\b", lower):
            detected_asc = asc.title()
            detected_class = base_cls.title()
            break

    if not detected_class:
        for cls_name in tree.class_start_ids:
            if re.search(rf"\b{re.escape(cls_name)}\b", lower):
                detected_class = cls_name.title()
                break

    if not detected_class:
        for tr_word, eng_cls in tr_class_map.items():
            if tr_word in lower:
                detected_class = eng_cls
                break

    tree = tree.for_character(detected_class or fallback_class, detected_asc or fallback_ascendancy)
    matched_nodes: list[str] = []
    seen: set[str] = set()
    for name_lower, ids in tree._name_to_ids.items():
        if len(name_lower) < 5 or name_lower in seen:
            continue
        first_node = tree.nodes[ids[0]]
        if not (first_node.get("isKeystone") or first_node.get("isNotable")):
            continue
        if name_lower in lower:
            seen.add(name_lower)
            matched_nodes.append(first_node["name"])
            if len(matched_nodes) >= 6:
                break

    return detected_class, detected_asc, matched_nodes


# --- What a message says the user HAS (auto-memory) --------------------------------------------
# Auto-memory is shown to the model as "Equipped Items" / the character's passives in every later
# turn, so a wrong entry is worse than a missing one: an item pasted to be inspected, or a passive
# or class named in a question, is not the user's. Only a plain first-person statement counts, and
# anything that reads as a question, a negation or a candidate being weighed records nothing.
_CLAUSE_RE = re.compile(r"[^,;.!?\n]+[,;.!?]*")
_NEGATION_RE = re.compile(r"\b(?:not|never|no longer)\b|n['’]t\b", re.IGNORECASE)
_QUESTION_RE = re.compile(
    r"\b(?:what|which|how|why|whether|if|do i|did i|have i|am i|can|could|would|"
    r"want|wanna|need|plan|planning|going to|gonna|thinking|path|"
    r"m[ıiuü](?:y[ıiuü]m|y[ıiuü]z|s[ıiuü]n)?|ne|neyi|hangi\w*|nas[ıi]l|neden|niye|ka[cç]|"
    r"istiyorum|laz[ıi]m|d[uü][sş][uü]n[uü]yorum)\b",
    re.IGNORECASE,
)
# The item / passive is being weighed against something, so it is not (yet) the user's.
_CANDIDATE_RE = re.compile(
    r"\b(?:should|shall|worth|instead|replace\w*|upgrade\w*|swap\w*|better|compare\w*|buy\w*|vs|versus|"
    r"yerine|de[gğ]i[sş]\w*|alsam|alay[ıi]m|takay[ıi]m|taksam|takmal[ıi]\w*|almal[ıi]\w*|"
    r"kar[sş][ıi]la[sş]t[ıi]r\w*|daha iyi)\b",
    re.IGNORECASE,
)
_OWNS_ITEM_RE = re.compile(
    r"\bi(?:['’]m|\s+am)\s+(?:currently\s+|now\s+)?(?:wearing|using|wielding)\b"
    r"|\bi\s+(?:currently\s+|now\s+|just\s+|already\s+)?(?:wear|use|wield|own|equipp?ed)\b"
    r"|\bi(?:['’]ve|\s+have)\s+(?:just\s+|already\s+)?equipp?ed\b"
    r"|\bi\s+have\s+(?:this|it|that|these)\s+equipped\b"
    r"|\b(?:this|here)\s+is\s+my\b|\bhere['’]s\s+my\b|\bthese\s+are\s+my\b"
    r"|\b(?:tak[ıi]yorum|kullan[ıi]yorum|giyiyorum|ku[sş]an[ıi]yorum|takt[ıi]m|giydim|ku[sş]and[ıi]m|"
    r"[uü]zerimde(?:ki)?|elimde(?:ki)?|bende\s+var|tak[ıi]l[ıi])\b",
    re.IGNORECASE,
)
_OWNS_PASSIVE_RE = re.compile(
    r"\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+)?"
    r"(?:took|taken|picked|allocated|specced|grabbed|got|have(?!\s+to\b))\b"
    r"|\bi(?:['’]m|\s+am)\s+(?:using|running)\b|\bi\s+(?:use|run)\b"
    r"|\bmy\s+(?:build|tree|character)\s+(?:has|uses|includes)\b"
    r"|\b(?:ald[ıi]m|a[cç]t[ıi]m|se[cç]tim|kullan[ıi]yorum|bende\s+var|var\s+bende)\b",
    re.IGNORECASE,
)
_OWNS_CLASS_RE = re.compile(
    r"\bi(?:['’]m|\s+am)\s+(?:an?|playing|levell?ing)\b|\bi\s+play\b"
    r"|\bmy\s+(?:character|class|ascendancy|build)\s+is\b"
    r"|\b(?:oynuyorum|oynuyom|karakterim|s[ıi]n[ıi]f[ıi]m|class[ıi]m)\b",
    re.IGNORECASE,
)


def _user_prose(text: str) -> str:
    """The user's own words in a message, without any pasted Ctrl+C item block."""
    text = (text or "").replace("\r\n", "\n")
    if not is_poe_item_text(text):
        return text
    lines = text.split("\n")
    headers = ITEM_CLASS_PREFIXES + RARITY_PREFIXES
    first = next((i for i, line in enumerate(lines) if line.strip().startswith(headers)), len(lines))
    _item, after = split_typed_text("\n".join(lines[first:]))
    return "\n".join([*lines[:first], after])


def _statement_clauses(prose: str) -> list[str]:
    """Clauses that state something: no question, no negation, nothing being weighed."""
    out: list[str] = []
    for clause in _CLAUSE_RE.findall(prose or ""):
        if clause.rstrip().endswith("?"):
            continue
        if _NEGATION_RE.search(clause) or _QUESTION_RE.search(clause) or _CANDIDATE_RE.search(clause):
            continue
        out.append(clause)
    return out


def _user_states_item_ownership(text: str) -> bool:
    """True when the message plainly says the pasted item is one the user has on."""
    prose = _user_prose(text)
    if _CANDIDATE_RE.search(prose):
        return False
    return any(_OWNS_ITEM_RE.search(clause) for clause in _statement_clauses(prose))


def _stated_class_and_nodes(
    text: str, fallback_class: str = "", fallback_ascendancy: str = ""
) -> tuple[str | None, str | None, list[str]]:
    """Class, ascendancy and passives the message states as the user's own (not merely mentions)."""
    cls: str | None = None
    asc: str | None = None
    nodes: list[str] = []
    for clause in _statement_clauses(_user_prose(text)):
        owns_passive = bool(_OWNS_PASSIVE_RE.search(clause))
        found_cls, found_asc, found_nodes = _detect_class_and_nodes(
            clause, cls or fallback_class, asc or fallback_ascendancy
        )
        owns_class = bool(_OWNS_CLASS_RE.search(clause)) or any(
            re.search(rf"\bmy\s+(?:\w+\s+)?{re.escape(name)}\b|\b{re.escape(name)}['’]?y?[ıiuü]m\b", clause, re.IGNORECASE)
            for name in (found_cls, found_asc)
            if name
        )
        if owns_class:
            cls = cls or found_cls
            asc = asc or found_asc
        if owns_passive:
            nodes.extend(n for n in found_nodes if n not in nodes)
    return cls, asc, nodes


def _dedupe_sources(sources: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for s in sources:
        url = s.get("url", "").strip()
        if url and url not in seen:
            seen.add(url)
            out.append(s)
    return out


def _format_character_memory(mem: dict[str, Any] | None, max_chars: int = 5200) -> str:
    return format_character_memory(mem, max_chars=max_chars)


def _main_skill_note(loaded_build: dict[str, Any]) -> list[str]:
    """Which skill every DPS number of this build is about, and that the app chose it when it did."""
    return main_skill_note(loaded_build)


def _format_pob_calculated_stats(
    pob_stats: dict[str, Any] | None,
    pob_config: dict[str, Any] | None,
) -> list[str]:
    return format_pob_calculated_stats(pob_stats, pob_config)


def _flatten_loaded_build(loaded_build: dict[str, Any]) -> dict[str, Any]:
    """Accept both build shapes a client can send (flattened or variants[n])."""
    return flatten_loaded_build(loaded_build)


def _gem_label(gem: dict[str, Any], fallback: str) -> str:
    """'Lightning Arrow (Lv 7, 12% quality)'. Level 1 with no quality adds nothing, so it is left out."""
    return gem_label(gem, fallback)


def _skill_name(raw: object) -> str:
    """A skill's display name; builds stored before naming granted skills hold ids like 'ManaDrainPlayer'."""
    return skill_name(raw)


def _format_skills(skills: list[dict[str, Any]]) -> list[str]:
    return format_skills(skills)


def _main_tree_node_ids(selected_ids: list[Any] | None) -> list[str]:
    """The allocated ids a passive route can start from (main tree, known to the local tree data)."""
    return main_tree_node_ids(selected_ids)


def _allocated_node_ids(loaded_build: dict[str, Any] | None) -> list[str]:
    """Main-tree node ids the loaded build has allocated; empty without a build or without ids."""
    if not loaded_build:
        return []
    build = _fill_from_snapshot(_flatten_loaded_build(loaded_build))
    passives = build.get("passives") if isinstance(build.get("passives"), dict) else {}
    return _main_tree_node_ids(passives.get("selected_ids"))


def _passive_plan_block(
    latest_user_text: str,
    character_memory: dict[str, Any] | None,
    loaded_build: dict[str, Any] | None,
) -> str | None:
    """Precomputed route to the keystones / notables the message names.

    With a loaded build the route starts from the character's allocated nodes, so the cost is what
    is still to spend; without one it starts from the class start as before.
    """
    build = loaded_build or {}
    memory = character_memory or {}
    fallback_cls = (
        build.get("class_name")
        or build.get("ascendancy")
        or memory.get("class_name")
        or memory.get("ascendancy")
        or ""
    )
    fallback_asc = build.get("ascendancy") or memory.get("ascendancy") or ""
    detected_cls, detected_asc, matched_nodes = _detect_class_and_nodes(
        latest_user_text, fallback_cls, fallback_asc
    )
    active_cls = detected_cls or fallback_cls
    active_asc = detected_asc or fallback_asc
    if not matched_nodes:
        return None
    tree = get_passive_tree().for_character(active_cls, active_asc)
    allocated = _allocated_node_ids(loaded_build)
    if allocated:
        plan = tree.plan_from_allocated(allocated, matched_nodes)
        if "error" not in plan:
            names = " -> ".join(str(step["name"] or step["type"]) for step in plan["path"])
            count = plan["new_points"]
            line = (
                f"from your allocated tree: {count} new point{'' if count == 1 else 's'}"
                + (f": {names}" if names else " (every node named is already allocated)")
            )
            return (
                "### Exact Passive Path Plan (v1.0)\n"
                f"Counted {line}\n"
                "`path` is the order to allocate the new nodes in; nodes the character already has are not "
                "counted or listed.\n```json\n"
                + json.dumps(plan, indent=2, ensure_ascii=False)
                + "\n```"
            )
    if not active_cls:
        return None
    plan = tree.plan_path(start=active_cls, targets=matched_nodes)
    return (
        "### Exact Passive Path Plan (v1.0)\n```json\n"
        + json.dumps(plan, indent=2, ensure_ascii=False)
        + "\n```"
    )


def _format_passive_tree(
    passives: dict[str, Any],
    class_name: str | None = None,
    ascendancy: str | None = None,
) -> list[str]:
    """Every allocated passive: named nodes with their stats, small nodes counted and summed."""
    return format_passive_tree(passives, class_name=class_name, ascendancy=ascendancy)


def _split_item_mods(item: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """An item's own mods, the names of its runes and what the runes grant."""
    return split_item_mods(item)


def _format_gear_line(item: dict[str, Any], mod_limit: int, rune_mod_limit: int) -> str:
    return format_gear_line(item, mod_limit, rune_mod_limit)


@functools.lru_cache(maxsize=8)
def _parse_snapshot(path: str, mtime_ns: int, size: int) -> dict[str, Any] | None:
    """The first variant of a snapshotted PoB2 build, re-read with the current parser. Never mutate it."""
    from app.pob_parser import parse_pob_xml

    try:
        xml_text = Path(path).read_text(encoding="utf-8", errors="replace")
        build = parse_pob_xml(xml_text)
        variant = (build.get("variants") or [None])[0]
        return variant and {**variant, "pob_stats": build.get("pob_stats") or {}}
    except Exception as exc:  # noqa: BLE001 - the prompt is still built from the stored build
        logger.warning("PoB2 snapshot %s could not be re-read: %s", path, exc)
        return None


def _snapshot_path(path_value: object) -> Path | None:
    """The build's XML snapshot; only a file inside the app's snapshot folder counts."""
    if not path_value:
        return None
    from app import pob_parser

    try:
        path = Path(str(path_value)).resolve()
        if path.suffix.lower() != ".xml" or path.parent != pob_parser.BUILD_XML_CACHE_DIR.resolve():
            return None
        return path if path.is_file() else None
    except (OSError, ValueError):
        return None


def _snapshot_variant(path_value: object) -> dict[str, Any] | None:
    """Parse the build's own XML snapshot."""
    path = _snapshot_path(path_value)
    if path is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return _parse_snapshot(str(path), stat.st_mtime_ns, stat.st_size)


def _fill_from_snapshot(build: dict[str, Any]) -> dict[str, Any]:
    """Runes, gem levels, attribute choices, jewels and minion DPS for older stored builds."""
    return fill_from_snapshot(build, snapshot_loader=_snapshot_variant)


def _format_pob_details(loaded_build: dict[str, Any]) -> str:
    """All further PoB2 data of a build that has its XML snapshot (see ``app.pob_details``)."""
    return format_pob_details(loaded_build, snapshot_path_fn=_snapshot_path)


def _format_compact_build(loaded_build: dict[str, Any] | None, max_chars: int = 30000) -> str:
    """The loaded build as the chat model reads it, keeping skills and passive tree intact."""
    return format_compact_build(
        loaded_build,
        max_chars=max_chars,
        snapshot_loader=_snapshot_variant,
        snapshot_path_fn=_snapshot_path,
    )


def _instructions_hash() -> str:
    """Changes when an update of the app changes what the AI is told, not with the day or the league."""
    return hashlib.sha256((BASE_SYSTEM_PROMPT + _NO_WORKING_NOTES).encode("utf-8")).hexdigest()[:8]


def _compute_context_hash(
    character_memory: dict[str, Any] | None,
    loaded_build: dict[str, Any] | None,
    sources_mode: str,
    squire_gear: dict[str, Any] | None = None,
    squire_skills: list[dict[str, Any]] | None = None,
    guide_block: str = "",
) -> str:
    payload = {
        "sources_mode": sources_mode,
        "memory": _format_character_memory(character_memory),
        "build": _format_compact_build(loaded_build),
    }
    squire_block = format_squire_context(squire_gear, loaded_build, squire_skills)
    if squire_block:
        payload["squire"] = squire_block
    if guide_block:
        payload["guide"] = guide_block
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _format_recent_history(
    history: list[dict[str, str]],
    max_prior_turns: int = 6,
    max_turn_chars: int = 1200,
    max_total_chars: int = 6000,
) -> str:
    """Format prior conversation turns (excluding the latest user message) within a strict budget."""
    return format_recent_history(
        history,
        max_prior_turns=max_prior_turns,
        max_turn_chars=max_turn_chars,
        max_total_chars=max_total_chars,
    )



_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\)\]>\"']+")
_TRADE_PATH_RE = re.compile(r"^/trade2(?:/|$)")


def _urls_in_text(text: str) -> list[str]:
    return [url.rstrip(".,;)") for url in _URL_IN_TEXT_RE.findall(text or "")]


def _is_trade_url(url: str) -> bool:
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    return (host == "pathofexile.com" or host.endswith(".pathofexile.com")) and bool(
        _TRADE_PATH_RE.match(parts.path)
    )


def _trade_url_is_tool_shaped(url: str) -> bool:
    """Whether a trade link can be one the `trade-link` tool returned.

    The tool always emits ``?q=`` + percent-encoded JSON of exactly
    ``{"query": {...}, "sort": {"price": "asc"}}`` (``{"statgroup.0": "desc"}`` for a PoB2-weighted
    search). A link the model retyped tends to break that
    (unencoded JSON, a filter moved into ``sort``, extra keys). A link without ``q`` (a league page
    or a saved-search id) cannot be judged and is left alone.
    """
    query = parse_qs(urlparse(url).query, keep_blank_values=True)
    if "q" not in query:
        return True
    try:
        payload = json.loads(query["q"][0])
    except (ValueError, IndexError):
        return False
    return (
        isinstance(payload, dict)
        and set(payload) == {"query", "sort"}
        and isinstance(payload["query"], dict)
        and payload["sort"] in ({"price": "asc"}, {"statgroup.0": "desc"})
    )


def _malformed_trade_urls(text: str) -> list[str]:
    """Trade links in an answer that cannot have come from the trade tool unchanged."""
    out: list[str] = []
    for url in _urls_in_text(text):
        if _is_trade_url(url) and not _trade_url_is_tool_shaped(url) and url not in out:
            out.append(url)
    return out


# Written by the app, not the model, so it follows the UI language
_MALFORMED_TRADE_LINK_NOTES = {
    "en": "**Note:** {count} trade link(s) above are not in the form the trade tool produces (retyped or edited) and may open the wrong search. Use the other link, or ask for the link again.",
    "tr": "**Not:** Yukarıdaki ticaret bağlantılarından {count} tanesi ticaret aracının ürettiği biçimde değil (elle yazılmış ya da değiştirilmiş) ve yanlış bir arama açabilir. Diğer bağlantıyı kullan ya da bağlantıyı yeniden iste.",
    "de": "**Hinweis:** {count} Handelslink(s) oben haben nicht die Form, die das Handelstool erzeugt (abgetippt oder geändert), und öffnen vielleicht die falsche Suche. Nutze den anderen Link oder frage erneut danach.",
    "fr": "**Remarque :** {count} lien(s) d'échange ci-dessus n'ont pas la forme produite par l'outil d'échange (retapés ou modifiés) et peuvent ouvrir la mauvaise recherche. Utilisez l'autre lien ou redemandez-le.",
    "es": "**Nota:** {count} enlace(s) de comercio de arriba no tienen la forma que genera la herramienta (reescritos o modificados) y pueden abrir una búsqueda incorrecta. Usa el otro enlace o vuelve a pedirlo.",
    "pt": "**Nota:** {count} link(s) de troca acima não estão no formato gerado pela ferramenta (redigitados ou alterados) e podem abrir a busca errada. Use o outro link ou peça o link novamente.",
    "ru": "**Примечание:** ссылки на торговлю выше ({count}) отличаются от тех, что создаёт инструмент (перепечатаны или изменены), и могут открыть не тот поиск. Используйте другую ссылку или запросите её снова.",
    "ja": "**注意:** 上のトレードリンクのうち{count}件は、ツールが生成した形式と異なり（書き写しまたは変更）、誤った検索が開く可能性があります。別のリンクを使うか、もう一度リンクを依頼してください。",
    "ko": "**참고:** 위 거래 링크 중 {count}개가 거래 도구가 만든 형식과 달라(다시 입력되었거나 수정됨) 잘못된 검색이 열릴 수 있습니다. 다른 링크를 사용하거나 링크를 다시 요청하세요.",
    "zh-TW": "**注意：** 上方有 {count} 個交易連結與交易工具產生的格式不符（重新輸入或經過修改），可能會開啟錯誤的搜尋。請使用其他連結，或重新索取連結。",
}


def _malformed_trade_link_note(count: int, ui_language: str) -> str:
    return "\n\n> " + _MALFORMED_TRADE_LINK_NOTES[ui_language].format(count=count)


def _source_title(url: str, host: str) -> str:
    """Readable citation title: the league for a trade search, else the decoded last path segment."""
    segments = [unquote(seg) for seg in urlparse(url).path.split("/") if seg]
    if _is_trade_url(url):
        league = ""
        if "poe2" in segments:
            league = " ".join(segments[segments.index("poe2") + 1 : segments.index("poe2") + 2]).strip()
        return f"Trade search: {league[:60]}" if league else "Trade search"
    slug = " ".join(segments[-1].replace("_", " ").replace("-", " ").split()) if segments else ""
    return slug[:50].title() if slug else host


def _extract_urls_from_text(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    allowed = ("poe2wiki.net", "pathofexile.com", "mobalytics.gg", "poe2db.tw")
    for clean_url in _urls_in_text(text):
        host = (urlparse(clean_url).hostname or "").replace("www.", "").lower()
        if any(dom in host for dom in allowed):
            if _is_trade_url(clean_url) and not _trade_url_is_tool_shaped(clean_url):
                continue  # a retyped trade link is not a source to send the user to
            found.append({"title": _source_title(clean_url, host), "url": clean_url, "domain": host})
    return found


_UI_LANGUAGE_NAMES = {
    "en": "English", "tr": "Turkish", "de": "German", "fr": "French", "es": "Spanish",
    "pt": "Portuguese", "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh-TW": "Traditional Chinese",
}


def _has_own_words(user_text: str) -> bool:
    """False when a message is nothing but pasted items and links."""
    prose = _user_prose(user_text).strip()
    # The 'Item class: ...' line of a client language that only the rarity line under it is known for
    if is_poe_item_text(user_text) and re.fullmatch(r"[^:：\n?]{1,40}[:：][^\n?]*", prose):
        return False
    return any(ch.isalpha() for ch in re.sub(r"https?://\S+", "", prose))


def _language_directive(user_text: str) -> str:
    """Closing reminder placed after the user's message, where every CLI's model honours it.

    The model names the language itself: guessing it here from letters and word lists took German
    for Turkish ('für') and only ever covered some languages. The UI language is named only when the
    message has no words: in the prompt of an English question, 'else answer in Turkish' got Turkish answers.
    """
    if not _has_own_words(user_text):
        return (
            f"IMPORTANT: Write your entire answer, headings included, in {_UI_LANGUAGE_NAMES[ui_language()]}. "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    return (
        "IMPORTANT: Write your entire answer, headings included, in the language the user wrote their latest "
        "message in (same script and regional variant). Judge it only by the user's own words: not by pasted item "
        "text, item or skill names, game terms, the data above, or earlier turns. "
        "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
    )


def _sources_rule(sources_mode: str) -> str:
    if sources_mode == "full":
        return "For builds also search `site:mobalytics.gg/poe-2/builds` and compare against the Mobalytics meta builds."
    return "Do NOT search mobalytics.gg unless the user explicitly asks for it."


def _today_line() -> str:
    """The date and league, which a model does not know from its training."""
    league = cached_league()
    return f"Today is {time.strftime('%Y-%m-%d')}." + (f" The current trade league is {league}." if league else "")


def _build_system_prompt(sources_mode: str, _provider: str = "gemini") -> str:
    return BASE_SYSTEM_PROMPT.format(
        no_working_notes=_NO_WORKING_NOTES,
        sources_rule=_sources_rule(sources_mode),
        today=_today_line(),
    ).strip()


def _build_fresh_prompt(
    history: list[dict[str, str]],
    sources_mode: str,
    character_memory: dict[str, Any] | None = None,
    loaded_build: dict[str, Any] | None = None,
    precomputed_blocks: list[str] | None = None,
    provider: str = "agy",
    squire_gear: dict[str, Any] | None = None,
    squire_skills: list[dict[str, Any]] | None = None,
    guide_block: str = "",
) -> str:
    """Build a full initial/fallback prompt with priority budgeting. Never truncates system prompt or latest user message."""
    latest_user_text = str(history[-1].get("content") or "")
    parts: list[str] = [_build_system_prompt(sources_mode, provider)]

    mem_block = _format_character_memory(character_memory)
    if mem_block:
        parts.append(mem_block)

    build_block = _format_compact_build(loaded_build)
    if build_block:
        parts.append(build_block)

    squire_block = format_squire_context(squire_gear, loaded_build, squire_skills)
    if squire_block:
        parts.append(squire_block)

    if guide_block:
        parts.append(guide_block)

    prior_history = _format_recent_history(history)
    if prior_history:
        parts.append(f"## PRIOR CONVERSATION SUMMARY\n{prior_history}")

    if precomputed_blocks:
        parts.append("## PRECOMPUTED DETERMINISTIC DATA\n" + "\n\n".join(precomputed_blocks))

    parts.append(f"## LATEST USER MESSAGE\n{latest_user_text}")
    parts.append(
        "Use your tools as needed, then give a clear, accurate, grounded response. "
        + _language_directive(latest_user_text)
    )

    return "\n\n---\n\n".join(parts)


def _build_resumed_prompt(
    latest_user_text: str,
    *,
    context_changed: bool,
    sources_mode: str,
    new_instructions: str = "",
    character_memory: dict[str, Any] | None = None,
    loaded_build: dict[str, Any] | None = None,
    precomputed_blocks: list[str] | None = None,
    squire_gear: dict[str, Any] | None = None,
    squire_skills: list[dict[str, Any]] | None = None,
    guide_block: str = "",
) -> str:
    """Build a lightweight follow-up prompt for a resumed CLI conversation.

    The full build goes along only when it changed, but PoB2's few stat lines go with every message:
    a CLI that summarizes a long conversation can lose single numbers. ``new_instructions`` is the
    system prompt when the conversation started with that of an older app version.
    """
    parts: list[str] = []

    if new_instructions:
        parts.append(f"## UPDATED INSTRUCTIONS (These replace all earlier instructions)\n\n{new_instructions}")

    if context_changed:
        # The overlay and the main app share chats but not this rule
        parts.append(f"Web sources from now on: {_sources_rule(sources_mode)}")
        delta_sections: list[str] = []
        mem_block = _format_character_memory(character_memory)
        if mem_block:
            delta_sections.append(mem_block)
        build_block = _format_compact_build(loaded_build)
        if build_block:
            delta_sections.append(build_block)
        squire_block = format_squire_context(squire_gear, loaded_build, squire_skills)
        if squire_block:
            delta_sections.append(squire_block)
        # The CLI still remembers a guide that was removed since
        delta_sections.append(guide_block or "No build guide is attached now: disregard any guide from earlier messages.")
        if delta_sections:
            parts.append(
                "## UPDATED BUILD / CHARACTER CONTEXT (Supersedes earlier build data)\n\n"
                + "\n\n".join(delta_sections)
            )
    elif loaded_build:
        stats = _format_pob_calculated_stats(loaded_build.get("pob_stats"), loaded_build.get("pob_config"))
        if stats:
            parts.append("\n".join(stats).strip())

    if precomputed_blocks:
        parts.append("## PRECOMPUTED DETERMINISTIC DATA\n" + "\n\n".join(precomputed_blocks))

    parts.append(latest_user_text)
    parts.append(f"{_today_line()} {_language_directive(latest_user_text)}")
    return "\n\n---\n\n".join(parts)


async def _run_ai_turn(
    model: str,
    prompt: str,
    timeout_seconds: int,
    image_paths: list[str] | None = None,
    system_instruction: str | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Delegate one chat turn to the shell-free Gemini + MCP stdio backend."""
    async for ev in stream_gemini_mcp_turn(
        model=model,
        prompt=prompt,
        timeout_seconds=timeout_seconds,
        image_paths=image_paths,
        system_instruction=system_instruction,
    ):
        yield ev


async def run_cli_oneshot(prompt: str, timeout_seconds: int = 90) -> str | None:
    """Single non-tool Gemini API request (used for item translation fallback)."""
    return await oneshot_gemini_text(prompt, timeout_seconds=timeout_seconds)


def _save_attached_images(
    images: list[str],
    base_dir: Path | None = None,
) -> tuple[Path | None, list[str]]:
    """Decode base64 data:image/ URLs into a workspace-local temp dir so all CLI providers can read them."""
    saved: list[str] = []
    upload_dir: Path | None = None
    root_dir = base_dir or TMP_UPLOADS_DIR

    for idx, data_url in enumerate(images, start=1):
        try:
            header, b64_data = data_url.split(",", 1)
            mime = header.split(";")[0].removeprefix("data:").strip().lower()
            ext = _IMAGE_EXT_BY_MIME.get(mime, ".png")
            raw = base64.b64decode(b64_data, validate=False)
        except (ValueError, IndexError):
            continue
        if not raw:
            continue
        if upload_dir is None:
            upload_dir = root_dir / uuid.uuid4().hex
            upload_dir.mkdir(parents=True, exist_ok=True)
        path = upload_dir / f"screenshot_{idx}{ext}"
        path.write_bytes(raw)
        saved.append(str(path))

    return upload_dir, saved


def _cleanup_temp_images(upload_dir: Path | None) -> None:
    if upload_dir is None:
        return
    try:
        shutil.rmtree(upload_dir, ignore_errors=True)
    except OSError:
        pass


def _parse_items_for_chat(raw_text: str) -> list[dict[str, Any]]:
    """Parse pasted items and attach English game text for non-English copies."""
    return parse_items_for_chat(raw_text)


def _extract_attached_pasted_items(
    attached_elements: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate Ctrl+C pasted item cards from dragged build elements and parse them deterministically."""
    return extract_attached_pasted_items(attached_elements)


def _pasted_item_texts(user_text: str, attached_elements: list[dict[str, Any]] | None) -> list[str]:
    """Raw text of every item pasted into the message or attached from the paste card."""
    return pasted_item_texts(user_text, attached_elements)


def _item_rune_summary(item: dict[str, Any]) -> dict[str, Any] | None:
    return item_rune_summary(item)


def _swap_for_prompt(comparison: dict[str, Any]) -> dict[str, Any]:
    """What the model needs of a comparison: the pasted item itself is already in the parser block."""
    return swap_for_prompt(comparison)


def _cards_to_store(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Comparison cards as saved with the answer: none may wait for a translation after a reload."""
    from app.overlay_state import overlay_hub

    stored = []
    for card in cards:
        comparison = card["comparison"]
        if comparison.get("character_pending"):
            latest = overlay_hub.latest_comparison
            if latest and overlay_hub.latest_comparison_raw == card["raw_text"] and not latest.get("character_pending"):
                comparison = latest
            else:
                comparison = {k: v for k, v in comparison.items() if k != "character_pending"}
                comparison["character_unavailable"] = character_unavailable(
                    "translation_failed", message="PoB2's result was not ready when this answer was saved."
                )
        stored.append({"raw_text": card["raw_text"], "comparison": comparison})
    return stored


def _format_not_calculated_block(item_texts: list[str]) -> str:
    """Names pasted gear without a comparison, so the model does not judge it by its mod lines."""
    return format_not_calculated_block(item_texts)


def _format_item_value_block(comparisons: list[dict[str, Any]]) -> str:
    """Pasted items in a chat without a build: nothing to swap, only their worth to other builds."""
    return format_item_value_block(comparisons)


def _format_swap_block(results: list[dict[str, Any]]) -> str:
    return format_swap_block(results)


def _format_overlay_compare_block(compares: list[dict[str, Any]]) -> str:
    """Prompt block for items the user Ctrl+C'd in game and compared against their equipped gear."""
    return format_overlay_compare_block(compares)


# "I equipped it" as a statement. A bare mention of the word is not enough: "what do I have
# equipped?", "should I have equipped it", "I haven't equipped it" and "taktım mı?" must not match.
_EQUIP_STATEMENT_RE = re.compile(
    r"\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+|now\s+)?equipp?ed\b"
    r"|\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+)?put\s+(?:it|that|this)\s+on\b"
    r"|\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+)?swapped\s+(?:it\s+in|to\s+it)\b"
    r"|\bi(?:['’]m|\s+am)\s+(?:now\s+)?wearing\s+it\b"
    r"|\b(?:takt[ıi]m|takm[ıi][sş][ıi]m|giydim|ku[sş]and[ıi]m|de[gğ]i[sş]tirdim)\b",
    re.IGNORECASE,
)
# The whole clause is the statement: "equipped", "equipped it", "put it on". Vaguer wording
# ("done, it's on") only counts while the overlay shows a comparison (see _equip_tool_wanted).
_EQUIP_BARE_RE = re.compile(
    r"(?:and\s+|just\s+|now\s+|already\s+)?"
    r"(?:equipp?ed(?:\s+(?:it|now|already))*|it(?:['’]s|\s+is)\s+equipped(?:\s+now)?|put\s+it\s+on)",
    re.IGNORECASE,
)
_EQUIP_NOT_A_STATEMENT_BEFORE_RE = re.compile(
    r"\b(?:what|which|should|shall|can|could|would|do|did|have|if|whether|how|why|when|not|never|"
    r"ne|neyi|hangi\w*)\b|n['’]t\b",
    re.IGNORECASE,
)
_TURKISH_QUESTION_PARTICLE_RE = re.compile(r"\s*m[ıiuü](?:y[ıiuü]m|y[ıiuü]z|s[ıiuü]n)?\b", re.IGNORECASE)


def _is_equip_statement(text: str) -> bool:
    """Whether the message states that the user has equipped something (English or Turkish)."""
    for clause in _CLAUSE_RE.findall((text or "").replace("İ", "i")):
        body = clause.rstrip(",;.!? \t")
        is_question = clause.rstrip().endswith("?")
        if not is_question and _EQUIP_BARE_RE.fullmatch(body.strip()):
            return True
        for match in _EQUIP_STATEMENT_RE.finditer(body):
            if _EQUIP_NOT_A_STATEMENT_BEFORE_RE.search(body[: match.start()]):
                continue
            rest = body[match.end() :]
            if _TURKISH_QUESTION_PARTICLE_RE.match(rest):
                continue
            # "I equipped it?" asks; "taktım dps ne kadar arttı?" states it and then asks something else.
            if is_question and len(rest.split()) <= 3:
                continue
            return True
    return False


def _equip_tool_wanted(session_id: str | None, latest_user_text: str) -> bool:
    """Offer the `equip-compared` tool when the user says they equipped something, or while the
    overlay shows a comparison for this session (so "done, it's on" in any wording still works)."""
    if not session_id:
        return False
    if _is_equip_statement(latest_user_text):
        return True
    try:
        from app.overlay_state import overlay_hub

        return bool(overlay_hub.latest_comparison) and overlay_hub.latest_comparison_meta.get("session_id") == session_id
    except Exception:  # noqa: BLE001 - the tool is optional
        return False


def _format_respec_tool_block(session_id: str) -> str:
    """Prompt block for the passive respec MCP tool, given with every loaded PoB2 build. The model decides, in any language."""
    return (
        "### PASSIVE RESPEC TOOL (measured by the user's Path of Building 2)\n"
        "Use it when the user asks where their next passive points should go for damage or survival, which passives are "
        "wasted or can be refunded, or how to respec. Not for questions about one named passive or a path to it, and "
        "do not mention it otherwise. Call once per goal (it can take around 20 seconds):\n"
        f'`poe2_passive_respec(session_id="{session_id}", goal="<no_loss|dps|ehp>", mode="<next|respec>", points=<1-{MAX_POINTS}>)`\n'
        "- `mode=\"next\"` spends N new points; `mode=\"respec\"` refunds up to N passives and spends those points again. "
        "`goal=\"no_loss\"`: neither DPS nor EHP may fall. Take `points` from the user's message, else 5. Pass "
        "`weapon_set=1` (2, 3) only for weapon set points.\n"
        "- Report only passives and numbers from the result: `remove`, `add` (in that order), DPS and EHP before and "
        "after, and what gets lower in `changes`. Say \"no DPS/EHP loss\", never that a passive is free or useless, and "
        "that this is the best result found, not a guaranteed optimum. Pass on `no_effect` (PoB2 sees no change, often "
        "because a condition is off in its Config) and `not_calculated`. `kept_condition_off` lists passives the tool did not "
        "refund because PoB2 shows less than they give in play: tell the user to keep them, unless the build never meets "
        "the condition in `stats`. With `rage_below_maximum` the reason is the Rage number in PoB2's Config (`now` of `maximum`): the "
        "passive gives its bonus once the character reaches more Rage than that. Never advise refunding a passive only because PoB2 shows no change.\n"
        "- The app marks the last result on its passive tree by itself and lists it there. Do not draw "
        "the tree or list node ids.\n"
        "- `ok: false`: relay `message` in the user's language and do not invent numbers.\n"
        f"- {_NO_WORKING_NOTES}"
    )


def _format_equip_tool_block(session_id: str) -> str:
    """Prompt block for the one MCP tool that changes the session build (see /api/overlay/equip-last-compared)."""
    return (
        "### \"I EQUIPPED IT\" TOOL (updates the session build)\n"
        "The user compares items on the in-game overlay or by pasting them into this chat. When, and ONLY when, the user's latest message "
        "plainly states that they have already equipped that compared item in game (for example \"I equipped "
        "it\", \"equipped\", \"taktım\", \"giydim\", \"kuşandım\"), call exactly:\n"
        f'`poe2_equip_compared(session_id="{session_id}")`\n'
        "- If the message already names the slot (\"in the left ring slot\", \"sağ yüzüğe taktım\"), pass "
        "`slot=\"left\"` or `slot=\"right\"` in that call right away.\n"
        "- It equips the item of the LAST comparison into this session's build, so the user does not "
        "have to re-import from PoB2. It never touches the PoB2 save file.\n"
        "- This block is attached automatically whenever there is a recent comparison, so its being "
        "here says nothing about the user's message. The tool is ONLY for that explicit statement. If the "
        "latest message is anything else (a question such as \"what do I have equipped?\", a request for "
        "advice, a negation such as \"takmadım\"), answer the message normally and do not mention this tool, "
        "this block, or the fact that you did not run it.\n"
        "- NEVER run it because you recommended the item, because the user asks whether to equip it, says "
        "they will or might equip it, or talks about another item. If the message is about equipping but you "
        "are not sure the item is already equipped, ask instead of running it. Run it at most once per message.\n"
        "- `ok: true`: tell the user what was equipped in which slot and what it replaced (`item`, "
        "`slot_label`, `replaced`), and that the build in this session is updated as a local change (Refresh "
        "PoB2 or Undo equipped above the chat input discards it).\n"
        "- `ok: false`: nothing was changed. Relay `message` in the user's language and do not retry, except "
        "for `error: slot_required`: ask the user which slot (e.g. left or right ring) and, once they answer, "
        "call `poe2_equip_compared` again with `slot=\"left\"` or `slot=\"right\"`.\n"
        f"- {_NO_WORKING_NOTES}"
    )


def _session_build_marker(session_id: str | None) -> tuple[Any, int] | None:
    if not session_id:
        return None
    session = session_store.get_session(session_id, include_messages=False, include_build=True)
    build = (session or {}).get("loaded_build") or {}
    return (build.get("pob_xml_path"), len(build.get("local_changes") or []))


async def stream_poe2_chat(
    history: list[dict[str, str]],
    mode: str = "auto",
    sources_mode: str = "wiki_only",
    session_id: str | None = None,
    attached_elements: list[dict[str, Any]] | None = None,
    loaded_build: dict[str, Any] | None = None,
    images: list[str] | None = None,
    api_base_url: str | None = None,
    compare_items: Callable[[list[str]], Awaitable[list[dict[str, Any]]]] | None = None,
    game_state: dict[str, Any] | None = None,
    squire_gear: dict[str, Any] | None = None,
    squire_skills: list[dict[str, Any]] | None = None,
    guide_block: str = "",
) -> AsyncGenerator[dict[str, Any], None]:
    """Answer one chat turn, saving the reply with the thinking steps shown above it."""
    # Filled as the events pass, so the reply saved at the end carries every step shown so far
    statuses: list[str] = []
    # aclosing: an aborted turn closes the inner one at once, so its cleanup (temp images) runs
    async with contextlib.aclosing(
        _answer_chat_turn(
            history, mode, sources_mode, session_id, attached_elements, loaded_build,
            images, api_base_url, compare_items, game_state,
            squire_gear=squire_gear, squire_skills=squire_skills, guide_block=guide_block, statuses=statuses,
        )
    ) as events:
        async for event in events:
            # The UI shows a label repeated back to back once: save it the same way
            if event.get("type") == "status" and (not statuses or statuses[-1] != event["label"]):
                statuses.append(event["label"])
            yield event


async def _answer_chat_turn(
    history: list[dict[str, str]],
    mode: str = "auto",
    sources_mode: str = "wiki_only",
    session_id: str | None = None,
    attached_elements: list[dict[str, Any]] | None = None,
    loaded_build: dict[str, Any] | None = None,
    images: list[str] | None = None,
    api_base_url: str | None = None,
    compare_items: Callable[[list[str]], Awaitable[list[dict[str, Any]]]] | None = None,
    game_state: dict[str, Any] | None = None,
    *,
    squire_gear: dict[str, Any] | None = None,
    squire_skills: list[dict[str, Any]] | None = None,
    guide_block: str = "",
    statuses: list[str],
) -> AsyncGenerator[dict[str, Any], None]:
    """Answer one chat turn via shell-free Google Gemini API + 17 PoE 2 MCP tools."""
    settings = get_settings()

    if not history:
        yield {"type": "error", "message": "Message history cannot be empty."}
        return

    latest_user_text = history[-1].get("content", "")
    if not str(latest_user_text or "").strip() and not images and not attached_elements:
        yield {"type": "error", "message": "The message is empty."}
        return

    active_session = (
        session_store.get_session(session_id, include_messages=False)
        if session_id
        else None
    )
    if session_id and not active_session:
        yield {"type": "error", "message": "Session not found. Start a new chat and try again."}
        return

    if not resolve_gemini_api_key():
        yield {
            "type": "error",
            "message": "GEMINI_API_KEY is not configured. Add your Google Gemini API key in Settings or backend/.env.",
        }
        return

    selected = settings.selected_models.get("gemini")
    if selected:
        model, route_reason = selected, "Manual"
    else:
        model, route_reason = select_model(latest_user_text, mode, sources_mode=sources_mode, provider="gemini")
    yield {"type": "meta", "model": model, "route_reason": route_reason}

    char_mem = active_session["character_memory"] if active_session else None
    precomputed_blocks: list[str] = []
    sources: list[dict[str, str]] = []

    comparison_cards: list[dict[str, Any]] = []
    item_texts = _pasted_item_texts(latest_user_text, attached_elements) if compare_items else []
    if item_texts:
        yield {"type": "status", "tool": "pob2", "label": (
            "Equipping the item in your PoB2 build..." if loaded_build else "Reading the item's mod tiers..."
        )}
        comparison_cards = await compare_items(item_texts)
        if comparison_cards:
            yield {
                "type": "comparisons",
                "comparisons": [{k: c[k] for k in ("raw_text", "comparison")} for c in comparison_cards],
            }
            precomputed_blocks.append(
                _format_swap_block(
                    [
                        _swap_for_prompt(comparison)
                        for card in comparison_cards
                        for comparison in [card["comparison"], *card.get("other_slots", [])]
                    ]
                )
                if loaded_build
                else _format_item_value_block([card["comparison"] for card in comparison_cards])
            )

        compared = {card["raw_text"] for card in comparison_cards}
        not_calculated = _format_not_calculated_block([text for text in item_texts if text not in compared])
        if not_calculated and loaded_build:
            precomputed_blocks.append(not_calculated)

    parsed_items: list[dict[str, Any]] = []
    if is_poe_item_text(latest_user_text):
        parsed_items.extend(_parse_items_for_chat(latest_user_text))

    attached_pasted_items, other_attached_elements = _extract_attached_pasted_items(attached_elements)
    if attached_pasted_items:
        parsed_items.extend(attached_pasted_items)

    if parsed_items:
        yield {
            "type": "status",
            "tool": "item_parser",
            "label": f"Computed exact DPS & stats for {len(parsed_items)} item(s)...",
        }
        precomputed_blocks.append(
            "### Deterministic PoE 2 Item Parser Output\n"
            + (_ENGLISH_ITEM_TEXT_NOTE if any(i.get("english_text") for i in parsed_items) else "")
            + "```json\n"
            + json.dumps(parsed_items, indent=2, ensure_ascii=False)
            + "\n```"
        )

    if game_state and game_state.get("zone"):
        where = {k: game_state[k] for k in ("zone", "area_level", "character_level") if game_state.get(k)}
        precomputed_blocks.append(
            "### WHERE THE PLAYER IS NOW (read from the game's Client.txt)\n"
            + json.dumps(where, ensure_ascii=False)
            + "\nUse it only when it matters to the question (levelling, zone, resistances for the area)."
        )

    plan_block = _passive_plan_block(latest_user_text, char_mem, loaded_build)
    if plan_block:
        tree = get_passive_tree()
        precomputed_blocks.append(plan_block)
        sources.append(
            {
                "title": f"PoE 2 Passive Skill Tree (v{tree.version})",
                "url": "https://www.poe2wiki.net/wiki/Passive_skill",
                "domain": "poe2wiki.net",
            }
        )

    overlay_compares = [
        el for el in other_attached_elements
        if isinstance(el.get("data"), dict) and el["data"].get("source") == "overlay_compare"
    ]
    other_attached_elements = [el for el in other_attached_elements if el not in overlay_compares]
    if overlay_compares:
        precomputed_blocks.append(_format_overlay_compare_block(overlay_compares))

    if other_attached_elements:
        precomputed_blocks.append(
            "### DRAGGED / SELECTED BUILD ELEMENTS THE USER IS ASKING ABOUT\n"
            "Answer what the user asks about them. Only if they ask nothing specific, explain why each selected "
            "item/skill/node is in this build, its synergies with the build's skills/passives, and the budget or "
            "endgame alternatives.\n"
            "```json\n"
            + json.dumps(other_attached_elements, indent=2, ensure_ascii=False)[:4500]
            + "\n```"
        )

    equip_tool_offered = bool(active_session) and _equip_tool_wanted(session_id, latest_user_text)
    build_marker_before = None
    if equip_tool_offered and session_id:
        precomputed_blocks.append(_format_equip_tool_block(session_id))
        build_marker_before = _session_build_marker(session_id)

    respec_tool_offered = bool(active_session and session_id and (loaded_build or {}).get("pob_xml_path"))
    if respec_tool_offered:
        precomputed_blocks.append(_format_respec_tool_block(session_id))
        take_chat_result(session_id)  # left over from an answer that was stopped

    upload_dir: Path | None = None
    saved_image_paths: list[str] = []
    if images:
        upload_dir, saved_image_paths = _save_attached_images(images)

    try:
        if loaded_build and loaded_build.get("url"):
            sources.append(
                {
                    "title": loaded_build.get("title") or "Loaded Build",
                    "url": loaded_build["url"],
                    "domain": (urlparse(loaded_build["url"]).hostname or "mobalytics.gg").replace("www.", ""),
                }
            )

        if session_id and active_session:
            session_store.append_message(session_id, "user", latest_user_text)
            build_ctx = loaded_build or {}
            mem_ctx = char_mem or {}
            stated_cls, stated_asc, stated_nodes = _stated_class_and_nodes(
                latest_user_text,
                fallback_class=(
                    build_ctx.get("class_name")
                    or build_ctx.get("ascendancy")
                    or mem_ctx.get("class_name")
                    or mem_ctx.get("ascendancy")
                    or ""
                ),
                fallback_ascendancy=build_ctx.get("ascendancy") or mem_ctx.get("ascendancy") or "",
            )
            owned_items = (
                parsed_items
                if parsed_items and not overlay_compares and _user_states_item_ownership(latest_user_text)
                else []
            )
            updated_session = session_store.merge_auto_memory(
                session_id,
                class_name=stated_cls,
                ascendancy=stated_asc,
                passive_nodes=stated_nodes,
                parsed_items=owned_items,
                user_text_for_title=latest_user_text,
            )
            if updated_session:
                char_mem = updated_session["character_memory"]
                yield {
                    "type": "session_updated",
                    "session": {
                        "id": updated_session["id"],
                        "title": updated_session["title"],
                        "env_key": updated_session["env_key"],
                        "env_title": updated_session["env_title"],
                        "has_build": updated_session["has_build"],
                        "character_memory": updated_session["character_memory"],
                        "updated_at": updated_session["updated_at"],
                    },
                }

        yield {
            "type": "status",
            "tool": "gemini",
            "label": (
                f"Inspecting {len(saved_image_paths)} screenshot(s) and PoE 2 build data..."
                if saved_image_paths
                else "Analyzing build data and live PoE 2 sources..."
            ),
        }

        system_prompt = _build_system_prompt(sources_mode, "gemini")
        prompt = _build_fresh_prompt(
            history,
            sources_mode=sources_mode,
            character_memory=char_mem,
            loaded_build=loaded_build,
            precomputed_blocks=precomputed_blocks,
            provider="gemini",
            squire_gear=squire_gear,
            squire_skills=squire_skills,
            guide_block=guide_block,
        )
        timeout_seconds = settings.cli_timeout_for("gemini")

        collected_tokens: list[str] = []
        usage_out = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
        full_resp_text = ""
        turn_ok = False
        turn_error = ""

        async for ev in _run_ai_turn(
            model=model,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
            image_paths=saved_image_paths or None,
            system_instruction=system_prompt,
        ):
            etype = ev.get("type")
            if etype == "token":
                t_val = str(ev.get("text") or "")
                if t_val:
                    collected_tokens.append(t_val)
                    yield {"type": "token", "text": t_val}
            elif etype == "status":
                yield ev
            elif etype == "_turn_result":
                turn_ok = True
                full_resp_text = str(ev.get("response") or "")
                u = ev.get("usage")
                if isinstance(u, dict):
                    usage_out["input_tokens"] = int(u.get("input_tokens") or 0)
                    usage_out["output_tokens"] = int(u.get("output_tokens") or 0)
                    usage_out["cache_read_input_tokens"] = int(u.get("cache_read_tokens") or 0)
                _note_answered_request("gemini", model)
                if not ev.get("streamed_any_delta") and full_resp_text:
                    collected_tokens.append(full_resp_text)
                    yield {"type": "token", "text": full_resp_text}
            elif etype == "_turn_error":
                turn_error = str(ev.get("message") or "Gemini API error.")

        if not turn_ok:
            yield {"type": "error", "message": turn_error or "Gemini API error."}
            return

        bad_trade_urls = _malformed_trade_urls("".join(collected_tokens))
        if bad_trade_urls:
            note = _malformed_trade_link_note(len(bad_trade_urls), ui_language())
            collected_tokens.append(note)
            yield {"type": "token", "text": note}
        sources.extend(_extract_urls_from_text(full_resp_text or "".join(collected_tokens)))
    finally:
        _cleanup_temp_images(upload_dir)
    sources = _dedupe_sources(sources)
    final_answer = "".join(collected_tokens).strip()
    passive_plan = take_chat_result(session_id) if respec_tool_offered else None
    if passive_plan and not (passive_plan["remove"] or passive_plan["add"]):
        passive_plan = None
    if session_id and active_session and final_answer:
        session_store.append_message(
            session_id,
            "assistant",
            final_answer,
            sources=sources,
            comparisons=_cards_to_store(comparison_cards),
            statuses=statuses,
            passive_plan=passive_plan,
        )
    if passive_plan:
        yield {"type": "passive_plan", "plan": passive_plan}

    if equip_tool_offered and session_id and _session_build_marker(session_id) != build_marker_before:
        updated = session_store.get_session(session_id, include_messages=False, include_build=True)
        if updated and updated.get("loaded_build"):
            yield {
                "type": "build_updated",
                "session_id": session_id,
                "loaded_build": updated["loaded_build"],
                "character_memory": updated["character_memory"],
            }

    if sources:
        yield {"type": "citations", "sources": sources}
    yield {"type": "done", "usage": usage_out}


__all__ = [
    "_build_fresh_prompt",
    "_build_resumed_prompt",
    "_build_system_prompt",
    "_compute_context_hash",
    "run_cli_oneshot",
    "select_model",
    "stream_poe2_chat",
]
