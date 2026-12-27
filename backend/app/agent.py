from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sized
from pathlib import Path
from typing import Any

from app._agent_build_format import (
    fill_from_snapshot,
    flatten_loaded_build,
    format_character_memory,
    format_compact_build,
    format_passive_tree,
    format_pob_calculated_stats,
    main_skill_note,
    main_tree_node_ids,
)
from app._agent_prompt import (
    PromptContextSections,
    build_fresh_prompt,
    build_resumed_prompt,
    detect_class_and_nodes,
    is_equip_statement,
    passive_plan_block,
    stated_class_and_nodes,
)
from app._agent_text import (
    ENGLISH_ITEM_TEXT_NOTE as _ENGLISH_ITEM_TEXT_NOTE,
)
from app._agent_text import (
    extract_attached_pasted_items,
    extract_urls_from_text,
    format_not_calculated_block,
    format_overlay_compare_block,
    format_recent_history,
    malformed_trade_urls,
    parse_items_for_chat,
    swap_for_prompt,
    trade_url_is_tool_shaped,
)
from app._agent_turn import TurnPorts, TurnRequest, run_chat_turn
from app._agent_types import as_obj_dict, is_obj_list, is_obj_mapping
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
from app.item_translate import translate_item_offline as translate_item_offline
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
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        logger.warning("Could not record CLI usage", exc_info=True)


def _detect_class_and_nodes(
    text: str, fallback_class: str = "", fallback_ascendancy: str = ""
) -> tuple[str | None, str | None, list[str]]:
    return detect_class_and_nodes(
        text,
        fallback_class,
        fallback_ascendancy,
        tree_loader=get_passive_tree,
    )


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


def _stated_class_and_nodes(
    text: str, fallback_class: str = "", fallback_ascendancy: str = ""
) -> tuple[str | None, str | None, list[str]]:
    """Class, ascendancy and passives the message states as the user's own (not merely mentions)."""
    return stated_class_and_nodes(
        text,
        fallback_class,
        fallback_ascendancy,
        tree_loader=get_passive_tree,
    )


def _format_character_memory(mem: dict[str, Any] | None, max_chars: int = 5200) -> str:
    return format_character_memory(mem, max_chars=max_chars)


_main_skill_note = main_skill_note


def _format_pob_calculated_stats(
    pob_stats: dict[str, Any] | None,
    pob_config: dict[str, Any] | None,
) -> list[str]:
    return format_pob_calculated_stats(pob_stats, pob_config)


def _flatten_loaded_build(loaded_build: dict[str, Any]) -> dict[str, Any]:
    """Accept both build shapes a client can send (flattened or variants[n])."""
    return flatten_loaded_build(loaded_build)


def _main_tree_node_ids(selected_ids: object) -> list[str]:
    """The allocated ids a passive route can start from (main tree, known to the local tree data)."""
    return main_tree_node_ids(selected_ids)


def _allocated_node_ids(loaded_build: Mapping[str, object] | None) -> list[str]:
    """Main-tree node ids the loaded build has allocated; empty without a build or without ids."""
    if not loaded_build:
        return []
    build = _fill_from_snapshot(_flatten_loaded_build(dict(loaded_build)))
    raw_passives: object = build.get("passives")
    passives = as_obj_dict(raw_passives) if is_obj_mapping(raw_passives) else {}
    raw_ids = passives.get("selected_ids")
    return _main_tree_node_ids(raw_ids)


def _passive_plan_block(
    latest_user_text: str,
    character_memory: dict[str, Any] | None,
    loaded_build: dict[str, Any] | None,
) -> str | None:
    """Precomputed route to the keystones / notables the message names.

    With a loaded build the route starts from the character's allocated nodes, so the cost is what
    is still to spend; without one it starts from the class start as before.
    """
    return passive_plan_block(
        latest_user_text,
        character_memory,
        loaded_build,
        tree_loader=get_passive_tree,
        allocated_ids_fn=_allocated_node_ids,
    )


_format_passive_tree = format_passive_tree


@functools.lru_cache(maxsize=8)
def _parse_snapshot(path: str, mtime_ns: int, size: int) -> dict[str, Any] | None:
    """The first variant of a snapshotted PoB2 build, re-read with the current parser. Never mutate it."""
    from app.pob_parser import parse_pob_xml

    try:
        xml_text = Path(path).read_text(encoding="utf-8", errors="replace")
        build = parse_pob_xml(xml_text)
        raw_variants = build.get("variants")
        first: object = raw_variants[0] if is_obj_list(raw_variants) and raw_variants else None
        variant = as_obj_dict(first) if is_obj_mapping(first) else None
        if variant is None:
            return None
        raw_stats = build.get("pob_stats")
        pob_stats = as_obj_dict(raw_stats) if is_obj_mapping(raw_stats) else {}
        return {**variant, "pob_stats": pob_stats}
    except (OSError, ValueError, KeyError, TypeError, LookupError, RuntimeError, ET.ParseError) as exc:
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


_trade_url_is_tool_shaped = trade_url_is_tool_shaped


_malformed_trade_urls = malformed_trade_urls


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


_extract_urls_from_text = extract_urls_from_text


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
    sections = PromptContextSections(
        memory=_format_character_memory(character_memory),
        build=_format_compact_build(loaded_build),
        squire=format_squire_context(squire_gear, loaded_build, squire_skills),
        guide=guide_block,
    )
    return build_fresh_prompt(
        history,
        system_prompt=_build_system_prompt(sources_mode, provider),
        sections=sections,
        prior_history=_format_recent_history(history),
        precomputed_blocks=precomputed_blocks,
        language_directive=_language_directive(latest_user_text),
    )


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
    sections = (
        PromptContextSections(
            memory=_format_character_memory(character_memory),
            build=_format_compact_build(loaded_build),
            squire=format_squire_context(squire_gear, loaded_build, squire_skills),
            guide=guide_block,
        )
        if context_changed
        else PromptContextSections()
    )
    stats_lines = (
        _format_pob_calculated_stats(loaded_build.get("pob_stats"), loaded_build.get("pob_config"))
        if (not context_changed and loaded_build)
        else []
    )
    return build_resumed_prompt(
        latest_user_text,
        context_changed=context_changed,
        sources_rule=_sources_rule(sources_mode),
        new_instructions=new_instructions,
        sections=sections,
        stats_lines=stats_lines,
        precomputed_blocks=precomputed_blocks,
        closing_line=f"{_today_line()} {_language_directive(latest_user_text)}",
    )


async def _run_ai_turn(
    model: str,
    prompt: str,
    timeout_seconds: int,
    image_paths: list[str] | None = None,
    system_instruction: str | None = None,
) -> AsyncGenerator[dict[str, object], None]:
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


def _decode_attached_images(images: list[str]) -> list[tuple[int, str, bytes]]:
    decoded: list[tuple[int, str, bytes]] = []
    for idx, data_url in enumerate(images, start=1):
        try:
            header, b64_data = data_url.split(",", 1)
            mime = header.split(";")[0].removeprefix("data:").strip().lower()
            ext = _IMAGE_EXT_BY_MIME.get(mime, ".png")
            raw = base64.b64decode(b64_data, validate=False)
        except (ValueError, IndexError):
            continue
        if raw:
            decoded.append((idx, ext, raw))
    return decoded


def _write_image_file(upload_dir: Path, entry: tuple[int, str, bytes]) -> str:
    idx, ext, raw = entry
    path = upload_dir / f"screenshot_{idx}{ext}"
    path.write_bytes(raw)
    return str(path)


def _save_attached_images(
    images: list[str],
    base_dir: Path | None = None,
) -> tuple[Path | None, list[str]]:
    """Decode base64 data:image/ URLs into a workspace-local temp dir so all CLI providers can read them."""
    decoded = _decode_attached_images(images)
    if not decoded:
        return None, []
    root_dir = base_dir or TMP_UPLOADS_DIR
    upload_dir = root_dir / uuid.uuid4().hex
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved = [_write_image_file(upload_dir, entry) for entry in decoded]
    return upload_dir, saved


def _cleanup_temp_images(upload_dir: Path | None) -> None:
    if upload_dir is None:
        return
    shutil.rmtree(upload_dir, ignore_errors=True)


_parse_items_for_chat = parse_items_for_chat
_extract_attached_pasted_items = extract_attached_pasted_items
_swap_for_prompt = swap_for_prompt


def _cards_to_store(cards: list[dict[str, Any]]) -> list[dict[str, object]]:
    """Comparison cards as saved with the answer: none may wait for a translation after a reload."""
    from app.overlay_state import overlay_hub

    stored: list[dict[str, object]] = []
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


_format_not_calculated_block = format_not_calculated_block
_format_overlay_compare_block = format_overlay_compare_block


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
    return is_equip_statement(text)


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
    except (ImportError, AttributeError, RuntimeError):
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


def _session_build_marker(session_id: str | None) -> tuple[object, int] | None:
    if not session_id:
        return None
    session = session_store.get_session(session_id, include_messages=False, include_build=True)
    raw_build = session.get("loaded_build") if isinstance(session, Mapping) else None
    build = as_obj_dict(raw_build) if is_obj_mapping(raw_build) else {}
    changes = build.get("local_changes")
    return (build.get("pob_xml_path"), len(changes) if isinstance(changes, Sized) else 0)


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


def _build_turn_ports() -> TurnPorts:
    return TurnPorts(
        settings=get_settings(),
        session_store=session_store,
        resolve_api_key=resolve_gemini_api_key,
        select_model=select_model,
        run_ai_turn=_run_ai_turn,
        get_passive_tree=get_passive_tree,
        record_usage=_note_answered_request,
        ui_language=ui_language,
        save_images=_save_attached_images,
        cleanup_images=_cleanup_temp_images,
        cards_to_store=_cards_to_store,
        equip_tool_wanted=_equip_tool_wanted,
        session_build_marker=_session_build_marker,
        take_chat_result=take_chat_result,
        build_system_prompt=_build_system_prompt,
        build_fresh_prompt=_build_fresh_prompt,
        format_equip_tool_block=_format_equip_tool_block,
        format_respec_tool_block=_format_respec_tool_block,
        malformed_trade_link_note=_malformed_trade_link_note,
        passive_plan_block=_passive_plan_block,
        stated_class_and_nodes=_stated_class_and_nodes,
        english_item_text_note=_ENGLISH_ITEM_TEXT_NOTE,
    )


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
    request = TurnRequest(
        history=history,
        mode=mode,
        sources_mode=sources_mode,
        session_id=session_id,
        attached_elements=attached_elements,
        loaded_build=loaded_build,
        images=images,
        api_base_url=api_base_url,
        compare_items=compare_items,
        game_state=game_state,
        squire_gear=squire_gear,
        squire_skills=squire_skills,
        guide_block=guide_block,
        statuses=statuses,
    )
    async with contextlib.aclosing(run_chat_turn(request, _build_turn_ports())) as events:
        async for ev in events:
            yield ev


__all__ = [
    "_build_fresh_prompt",
    "_build_resumed_prompt",
    "_build_system_prompt",
    "_compute_context_hash",
    "_detect_class_and_nodes",
    "_instructions_hash",
    "run_cli_oneshot",
    "select_model",
    "stream_poe2_chat",
]
