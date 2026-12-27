from __future__ import annotations

import itertools
import json
import re
from collections.abc import Mapping, Sequence
from urllib.parse import parse_qs, unquote, urlparse

from app import passive_tree as _passive_tree_mod
from app._agent_build_format import item_rune_summary
from app._agent_types import (
    DictList,
    ObjDict,
    ObjMap,
    StrDict,
    StrList,
    as_obj_dict,
    as_obj_list,
    dict_str,
    is_obj_dict,
    is_obj_mapping,
)
from app.item_compare import apply_english_metrics, infer_candidate_slots
from app.item_parser import (
    ITEM_CLASS_PREFIXES,
    RARITY_PREFIXES,
    is_poe_item_text,
    parse_poe2_items,
    parse_poe2_items_with_text,
    split_typed_text,
)
from app.item_translate import english_text_for_metrics, translate_item_offline
from app.passive_tree import PassiveTreeEngine

# Map common Turkish class words to PoE 2 English classes
_TR_CLASS_MAP: StrDict = {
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

CLAUSE_RE = re.compile(r"[^,;.!?\n]+[,;.!?]*")
NEGATION_RE = re.compile(r"\b(?:not|never|no longer)\b|n['’]t\b", re.IGNORECASE)
QUESTION_RE = re.compile(
    r"\b(?:what|which|how|why|whether|if|do i|did i|have i|am i|can|could|would|"
    r"want|wanna|need|plan|planning|going to|gonna|thinking|path|"
    r"m[ıiuü](?:y[ıiuü]m|y[ıiuü]z|s[ıiuü]n)?|ne|neyi|hangi\w*|nas[ıi]l|neden|niye|ka[cç]|"
    r"istiyorum|laz[ıi]m|d[uü][sş][uü]n[uü]yorum)\b",
    re.IGNORECASE,
)
CANDIDATE_RE = re.compile(
    r"\b(?:should|shall|worth|instead|replace\w*|upgrade\w*|swap\w*|better|compare\w*|buy\w*|vs|versus|"
    r"yerine|de[gğ]i[sş]\w*|alsam|alay[ıi]m|takay[ıi]m|taksam|takmal[ıi]\w*|almal[ıi]\w*|"
    r"kar[sş][ıi]la[sş]t[ıi]r\w*|daha iyi)\b",
    re.IGNORECASE,
)
OWNS_ITEM_RE = re.compile(
    r"\bi(?:['’]m|\s+am)\s+(?:currently\s+|now\s+)?(?:wearing|using|wielding)\b"
    r"|\bi\s+(?:currently\s+|now\s+|just\s+|already\s+)?(?:wear|use|wield|own|equipp?ed)\b"
    r"|\bi(?:['’]ve|\s+have)\s+(?:just\s+|already\s+)?equipp?ed\b"
    r"|\bi\s+have\s+(?:this|it|that|these)\s+equipped\b"
    r"|\b(?:this|here)\s+is\s+my\b|\bhere['’]s\s+my\b|\bthese\s+are\s+my\b"
    r"|\b(?:tak[ıi]yorum|kullan[ıi]yorum|giyiyorum|ku[sş]an[ıi]yorum|takt[ıi]m|giydim|ku[sş]and[ıi]m|"
    r"[uü]zerimde(?:ki)?|elimde(?:ki)?|bende\s+var|tak[ıi]l[ıi])\b",
    re.IGNORECASE,
)
OWNS_PASSIVE_RE = re.compile(
    r"\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+)?"
    r"(?:took|taken|picked|allocated|specced|grabbed|got|have(?!\s+to\b))\b"
    r"|\bi(?:['’]m|\s+am)\s+(?:using|running)\b|\bi\s+(?:use|run)\b"
    r"|\bmy\s+(?:build|tree|character)\s+(?:has|uses|includes)\b"
    r"|\b(?:ald[ıi]m|a[cç]t[ıi]m|se[cç]tim|kullan[ıi]yorum|bende\s+var|var\s+bende)\b",
    re.IGNORECASE,
)
OWNS_CLASS_RE = re.compile(
    r"\bi(?:['’]m|\s+am)\s+(?:an?|playing|levell?ing)\b|\bi\s+play\b"
    r"|\bmy\s+(?:character|class|ascendancy|build)\s+is\b"
    r"|\b(?:oynuyorum|oynuyom|karakterim|s[ıi]n[ıi]f[ıi]m|class[ıi]m)\b",
    re.IGNORECASE,
)

EQUIP_STATEMENT_RE = re.compile(
    r"\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+|now\s+)?equipp?ed\b"
    r"|\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+)?put\s+(?:it|that|this)\s+on\b"
    r"|\bi(?:['’]ve|\s+have)?\s+(?:just\s+|already\s+)?swapped\s+(?:it\s+in|to\s+it)\b"
    r"|\bi(?:['’]m|\s+am)\s+(?:now\s+)?wearing\s+it\b"
    r"|\b(?:takt[ıi]m|takm[ıi][sş][ıi]m|giydim|ku[sş]and[ıi]m|de[gğ]i[sş]tirdim)\b",
    re.IGNORECASE,
)
EQUIP_BARE_RE = re.compile(
    r"(?:and\s+|just\s+|now\s+|already\s+)?"
    r"(?:equipp?ed(?:\s+(?:it|now|already))*|it(?:['’]s|\s+is)\s+equipped(?:\s+now)?|put\s+it\s+on)",
    re.IGNORECASE,
)
EQUIP_NOT_A_STATEMENT_BEFORE_RE = re.compile(
    r"\b(?:what|which|should|shall|can|could|would|do|did|have|if|whether|how|why|when|not|never|"
    r"ne|neyi|hangi\w*)\b|n['’]t\b",
    re.IGNORECASE,
)
TURKISH_QUESTION_PARTICLE_RE = re.compile(r"\s*m[ıiuü](?:y[ıiuü]m|y[ıiuü]z|s[ıiuü]n)?\b", re.IGNORECASE)

URL_IN_TEXT_RE = re.compile(r"https?://[^\s\)\]>\"']+")
TRADE_PATH_RE = re.compile(r"^/trade2(?:/|$)")
_ALLOWED_SOURCE_DOMAINS = ("poe2wiki.net", "pathofexile.com", "mobalytics.gg", "poe2db.tw")
_SWAP_KEEP_KEYS = (
    "verdict",
    "summary",
    "deltas",
    "resistance_impact",
    "warnings",
    "character_unavailable",
    "character_pending",
    "item_value",
)

CHARACTER_RESULT_NOTE = (
    "`deltas.character` is the final result: the user's own PoB2 equipped the item and recalculated the "
    "whole character (skills, supports, passives, global mods). Quote its before/after numbers as the "
    "answer. Never say a PoB2 result is missing or still has to be confirmed when it is present. "
    "Mods in its `unsupported` list are not in those numbers. With `dps_after_without_barrage` present, PoB2 counted "
    "Barrage on every shot and ignored its cooldown: sustained DPS lies between the two, so give both numbers.\n"
)
ITEM_VALUE_NOTE = (
    "`item_value` is about OTHER builds: `tier` comes from PoB2's mod data (1 is best), while `verdict` and `fits` "
    "are a rule of thumb, not a price. Use it when the user asks whether to keep or sell the item. "
)
ENGLISH_ITEM_TEXT_NOTE = (
    "`english_text` is the same item in English, as the game words it. Take the base type and "
    "mods from it and treat them as confirmed: do not say the base could not be read from the user's "
    "client language. A rare item's random name can stay in that language; use it as is. "
    "Only `untranslated_lines` (if present) are not covered by it.\n"
)


def _match_ascendancy(tree: PassiveTreeEngine, lower: str) -> tuple[str | None, str | None]:
    for asc, base_cls in tree.ascendancy_to_class.items():
        if re.search(rf"\b{re.escape(asc)}\b", lower):
            return base_cls.title(), asc.title()
    return None, None


def _match_english_class(tree: PassiveTreeEngine, lower: str) -> str | None:
    for cls_name in tree.class_start_ids:
        if re.search(rf"\b{re.escape(cls_name)}\b", lower):
            return cls_name.title()
    return None


def _match_turkish_class(lower: str) -> str | None:
    for tr_word, eng_cls in _TR_CLASS_MAP.items():
        if tr_word in lower:
            return eng_cls
    return None


def _match_base_class(tree: PassiveTreeEngine, lower: str) -> str | None:
    return _match_english_class(tree, lower) or _match_turkish_class(lower)


def _is_eligible_passive_node(raw_node: ObjMap) -> bool:
    if raw_node.get("isOnlyImage"):
        return False
    return bool(raw_node.get("isKeystone") or raw_node.get("isNotable"))


def _is_new_candidate_name(name_lower: str, seen_names: set[str]) -> bool:
    if len(name_lower) < 5 or name_lower in seen_names:
        return False
    seen_names.add(name_lower)
    return True


def _candidate_passive_name(raw_node: ObjMap, seen_names: set[str]) -> str | None:
    name = str(raw_node.get("name") or "").strip()
    if not _is_new_candidate_name(name.lower(), seen_names):
        return None
    return name if _is_eligible_passive_node(raw_node) else None


def _append_if_mentioned(matched: StrList, name: str | None, lower: str) -> None:
    if name is not None and name.lower() in lower:
        matched.append(name)


def _match_tree_nodes(tree: PassiveTreeEngine, lower: str) -> StrList:
    """Match up to 6 keystones/notables mentioned in text using public tree.nodes."""
    matched: StrList = []
    seen_names: set[str] = set()
    for raw_node in tree.nodes.values():
        _append_if_mentioned(matched, _candidate_passive_name(raw_node, seen_names), lower)
        if len(matched) >= 6:
            break
    return matched


def detect_class_and_nodes(
    text: str,
    fallback_class: str = "",
    fallback_ascendancy: str = "",
) -> tuple[str | None, str | None, StrList]:
    tree = _passive_tree_mod.get_passive_tree()
    lower = text.lower()
    detected_class, detected_asc = _match_ascendancy(tree, lower)
    if not detected_class:
        detected_class = _match_base_class(tree, lower)
    view = tree.for_character(detected_class or fallback_class, detected_asc or fallback_ascendancy)
    return detected_class, detected_asc, _match_tree_nodes(view, lower)


def _first_item_header_index(lines: StrList) -> int:
    headers = ITEM_CLASS_PREFIXES + RARITY_PREFIXES
    for idx, line in enumerate(lines):
        if line.strip().startswith(headers):
            return idx
    return len(lines)


def user_prose(text: str) -> str:
    """The user's own words in a message, without any pasted Ctrl+C item block."""
    normalized = (text or "").replace("\r\n", "\n")
    if not is_poe_item_text(normalized):
        return normalized
    lines = normalized.split("\n")
    first = _first_item_header_index(lines)
    _item, after = split_typed_text("\n".join(lines[first:]))
    return "\n".join([*lines[:first], after])


def _is_statement_clause(clause: str) -> bool:
    if clause.rstrip().endswith("?"):
        return False
    return not (NEGATION_RE.search(clause) or QUESTION_RE.search(clause) or CANDIDATE_RE.search(clause))


def statement_clauses(prose: str) -> StrList:
    """Clauses that state something: no question, no negation, nothing being weighed."""
    return [clause for clause in CLAUSE_RE.findall(prose or "") if _is_statement_clause(clause)]


def user_states_item_ownership(text: str) -> bool:
    """True when the message plainly says the pasted item is one the user has on."""
    prose = user_prose(text)
    if CANDIDATE_RE.search(prose):
        return False
    return any(OWNS_ITEM_RE.search(clause) for clause in statement_clauses(prose))


def _matches_owned_name(clause: str, name: str | None) -> bool:
    if not name:
        return False
    pattern = rf"\bmy\s+(?:\w+\s+)?{re.escape(name)}\b|\b{re.escape(name)}['’]?y?[ıiuü]m\b"
    return bool(re.search(pattern, clause, re.IGNORECASE))


def _clause_owns_class(clause: str, found_cls: str | None, found_asc: str | None) -> bool:
    if OWNS_CLASS_RE.search(clause):
        return True
    return _matches_owned_name(clause, found_cls) or _matches_owned_name(clause, found_asc)


def _merge_stated_nodes(nodes: StrList, found_nodes: StrList) -> None:
    nodes.extend(n for n in found_nodes if n not in nodes)


def _resolve_owned_class(
    clause: str,
    current: tuple[str | None, str | None],
    found: tuple[str | None, str | None],
) -> tuple[str | None, str | None]:
    if not _clause_owns_class(clause, found[0], found[1]):
        return current
    return current[0] or found[0], current[1] or found[1]


def _apply_stated_clause(
    clause: str,
    cls: str | None,
    asc: str | None,
    nodes: StrList,
    *,
    fallback_class: str,
    fallback_ascendancy: str,
) -> tuple[str | None, str | None]:
    owns_passive = bool(OWNS_PASSIVE_RE.search(clause))
    found_cls, found_asc, found_nodes = detect_class_and_nodes(
        clause,
        cls or fallback_class,
        asc or fallback_ascendancy,
    )
    if owns_passive:
        _merge_stated_nodes(nodes, found_nodes)
    return _resolve_owned_class(clause, (cls, asc), (found_cls, found_asc))


def stated_class_and_nodes(
    text: str,
    fallback_class: str = "",
    fallback_ascendancy: str = "",
) -> tuple[str | None, str | None, StrList]:
    """Class, ascendancy and passives the message states as the user's own (not merely mentions)."""
    cls: str | None = None
    asc: str | None = None
    nodes: StrList = []
    for clause in statement_clauses(user_prose(text)):
        cls, asc = _apply_stated_clause(
            clause,
            cls,
            asc,
            nodes,
            fallback_class=fallback_class,
            fallback_ascendancy=fallback_ascendancy,
        )
    return cls, asc, nodes


def dedupe_sources(sources: Sequence[Mapping[str, str]]) -> list[StrDict]:
    seen: set[str] = set()
    out: list[StrDict] = []
    for src in sources:
        url = src.get("url", "").strip()
        if url and url not in seen:
            seen.add(url)
            out.append(dict(src))
    return out


def _trim_history_entry(msg: Mapping[str, str], max_turn_chars: int) -> str:
    role = "USER" if msg.get("role") == "user" else "ASSISTANT"
    content = str(msg.get("content") or "").strip()
    if len(content) > max_turn_chars:
        content = content[: max_turn_chars - 16].rstrip() + " ... [trimmed]"
    return f"[{role}]\n{content}"


def _exceeds_history_budget(used_chars: int, entry_len: int, max_total_chars: int, *, has_selected: bool) -> bool:
    return has_selected and used_chars + entry_len > max_total_chars


def _collect_recent_entries(
    prior: Sequence[Mapping[str, str]],
    max_prior_turns: int,
    max_turn_chars: int,
    *,
    max_total_chars: int,
) -> StrList:
    selected: StrList = []
    used_chars = 0
    for msg in reversed(prior[-max_prior_turns:]):
        entry = _trim_history_entry(msg, max_turn_chars)
        if _exceeds_history_budget(used_chars, len(entry), max_total_chars, has_selected=bool(selected)):
            break
        selected.append(entry)
        used_chars += len(entry)
    selected.reverse()
    return selected


def format_recent_history(
    history: Sequence[Mapping[str, str]],
    max_prior_turns: int = 6,
    max_turn_chars: int = 1200,
    max_total_chars: int = 6000,
) -> str:
    """Format prior conversation turns (excluding the latest user message) within a strict budget."""
    prior = history[:-1]
    if not prior:
        return ""
    selected = _collect_recent_entries(prior, max_prior_turns, max_turn_chars, max_total_chars=max_total_chars)
    return "\n\n".join(selected)


def urls_in_text(text: str) -> StrList:
    return [url.rstrip(".,;)") for url in URL_IN_TEXT_RE.findall(text or "")]


def is_trade_url(url: str) -> bool:
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    is_poe_host = host == "pathofexile.com" or host.endswith(".pathofexile.com")
    return is_poe_host and bool(TRADE_PATH_RE.match(parts.path))


def _is_valid_trade_payload(payload: object) -> bool:
    if not is_obj_dict(payload):
        return False
    data = as_obj_dict(payload)
    if set(data) != {"query", "sort"}:
        return False
    if not is_obj_dict(data.get("query")):
        return False
    return data.get("sort") in ({"price": "asc"}, {"statgroup.0": "desc"})


def trade_url_is_tool_shaped(url: str) -> bool:
    """Whether a trade link can be one the `trade-link` tool returned."""
    query = parse_qs(urlparse(url).query, keep_blank_values=True)
    if "q" not in query:
        return True
    try:
        raw_payload: object = json.loads(query["q"][0])
    except (ValueError, IndexError):
        return False
    return _is_valid_trade_payload(raw_payload)


def _is_malformed_trade_url(url: str) -> bool:
    return is_trade_url(url) and not trade_url_is_tool_shaped(url)


def malformed_trade_urls(text: str) -> StrList:
    """Trade links in an answer that cannot have come from the trade tool unchanged."""
    out: StrList = []
    for url in urls_in_text(text):
        if _is_malformed_trade_url(url) and url not in out:
            out.append(url)
    return out


def _trade_source_title(segments: StrList) -> str:
    league = ""
    if "poe2" in segments:
        idx = segments.index("poe2")
        league = " ".join(segments[idx + 1 : idx + 2]).strip()
    return f"Trade search: {league[:60]}" if league else "Trade search"


def _slug_source_title(segments: StrList, host: str) -> str:
    slug = " ".join(segments[-1].replace("_", " ").replace("-", " ").split()) if segments else ""
    return slug[:50].title() if slug else host


def source_title(url: str, host: str) -> str:
    """Readable citation title: the league for a trade search, else the decoded last path segment."""
    segments = [unquote(seg) for seg in urlparse(url).path.split("/") if seg]
    if is_trade_url(url):
        return _trade_source_title(segments)
    return _slug_source_title(segments, host)


def _is_allowed_source_host(host: str) -> bool:
    return any(dom in host for dom in _ALLOWED_SOURCE_DOMAINS)


def _source_entry_from_url(clean_url: str) -> StrDict | None:
    host = (urlparse(clean_url).hostname or "").replace("www.", "").lower()
    if not _is_allowed_source_host(host):
        return None
    if _is_malformed_trade_url(clean_url):
        return None  # a retyped trade link is not a source to send the user to
    return {"title": source_title(clean_url, host), "url": clean_url, "domain": host}


def extract_urls_from_text(text: str) -> list[StrDict]:
    found: list[StrDict] = []
    for clean_url in urls_in_text(text):
        entry = _source_entry_from_url(clean_url)
        if entry is not None:
            found.append(entry)
    return found


def has_own_words(user_text: str) -> bool:
    """False when a message is nothing but pasted items and links."""
    prose = user_prose(user_text).strip()
    if is_poe_item_text(user_text) and re.fullmatch(r"[^:：\n?]{1,40}[:：][^\n?]*", prose):
        return False
    return any(ch.isalpha() for ch in re.sub(r"https?://\S+", "", prose))


def _resolve_english_text(text: str, offline: ObjMap) -> str:
    if offline.get("ok"):
        return dict_str(offline, "text")
    return english_text_for_metrics(text) or ""


def _missing_translated_lines(offline: ObjMap, english: str) -> StrList:
    return [str(line) for line in as_obj_list(offline.get("unknown")) if str(line) in english]


def _apply_translation_metadata(item: ObjDict, offline: ObjMap, english: str) -> None:
    note = offline.get("note")
    if note:
        item["translation_note"] = note
    missing = _missing_translated_lines(offline, english)
    if missing:
        item["untranslated_lines"] = missing


def _enrich_item_translation(text: str, item: ObjDict) -> None:
    offline = as_obj_dict(translate_item_offline(text))
    if offline.get("source") == "english":
        return
    english = _resolve_english_text(text, offline)
    if not english:
        return
    apply_english_metrics(item, english)
    item["english_text"] = english
    _apply_translation_metadata(item, offline, english)


def _parse_and_enrich_pair(pair: tuple[str, Mapping[str, object]]) -> ObjDict:
    text, raw_item = pair
    item = as_obj_dict(raw_item)
    _enrich_item_translation(text, item)
    return item


def parse_items_for_chat(raw_text: str) -> DictList:
    """Parse pasted items and attach English game text for non-English copies."""
    return list(map(_parse_and_enrich_pair, parse_poe2_items_with_text(raw_text)))


def _optional_mapping(val: object) -> ObjDict | None:
    return as_obj_dict(val) if is_obj_mapping(val) else None


def _pasted_raw_text(el: ObjMap) -> tuple[bool, str, ObjDict | None]:
    data_dict = _optional_mapping(el.get("data"))
    if data_dict is None or data_dict.get("source") != "pasted_item":
        return False, "", None
    raw_text = str(data_dict.get("raw_text") or "").strip()
    return True, raw_text, _optional_mapping(data_dict.get("parsed"))


def _append_pasted_item(raw_text: str, parsed: ObjDict | None, pasted_parsed: DictList) -> None:
    if raw_text and is_poe_item_text(raw_text):
        pasted_parsed.extend(parse_items_for_chat(raw_text))
    elif parsed is not None:
        pasted_parsed.append(parsed)


def _extract_one_attached_pasted(el: ObjMap, pasted_parsed: DictList, remaining: DictList) -> None:
    is_pasted, raw_text, parsed = _pasted_raw_text(el)
    if not is_pasted:
        remaining.append(dict(el))
        return
    _append_pasted_item(raw_text, parsed, pasted_parsed)


def extract_attached_pasted_items(
    attached_elements: Sequence[ObjMap] | None,
) -> tuple[DictList, DictList]:
    """Separate Ctrl+C pasted item cards from dragged build elements and parse them."""
    pasted_parsed: DictList = []
    remaining: DictList = []
    for el in attached_elements or ():
        _extract_one_attached_pasted(el, pasted_parsed, remaining)
    return pasted_parsed, remaining


def _attached_raw_text_if_item(el: ObjMap) -> str | None:
    is_pasted, raw_text, _parsed = _pasted_raw_text(el)
    if is_pasted and raw_text and is_poe_item_text(raw_text):
        return raw_text
    return None


def _attached_raw_item_texts(attached_elements: Sequence[ObjMap] | None) -> StrList:
    out: StrList = []
    for el in attached_elements or ():
        raw_text = _attached_raw_text_if_item(el)
        if raw_text is not None:
            out.append(raw_text)
    return out


def _first_text(pair: tuple[str, Mapping[str, object]]) -> str:
    return pair[0]


def _texts_from_raw(raw: str) -> StrList:
    return list(map(_first_text, parse_poe2_items_with_text(raw)))


def pasted_item_texts(user_text: str, attached_elements: Sequence[ObjMap] | None) -> StrList:
    """Raw text of every item pasted into the message or attached from the paste card."""
    raw_texts: StrList = [user_text] if is_poe_item_text(user_text) else []
    raw_texts.extend(_attached_raw_item_texts(attached_elements))
    return list(itertools.chain.from_iterable(map(_texts_from_raw, raw_texts)))


def _attach_rune_summary(out: ObjDict, key: str, item: ObjMap) -> None:
    runes = item_rune_summary(item)
    if runes:
        out[key] = runes


def _swap_keep_fields(comparison: ObjMap) -> ObjDict:
    return {k: comparison[k] for k in _SWAP_KEEP_KEYS if comparison.get(k)}


def _swap_base_dict(comparison: ObjMap, candidate: ObjMap, equipped: ObjMap) -> ObjDict:
    return {
        "item": candidate.get("name") or candidate.get("base_type"),
        "slot": comparison.get("matched_slot_label"),
        "replaces": equipped.get("name") or equipped.get("base_type"),
        **_swap_keep_fields(comparison),
    }


def swap_for_prompt(comparison: ObjMap) -> ObjDict:
    """What the model needs of a comparison: the pasted item itself is already in the parser block."""
    candidate = as_obj_dict(comparison.get("candidate"))
    equipped = as_obj_dict(comparison.get("equipped"))
    out = _swap_base_dict(comparison, candidate, equipped)
    _attach_rune_summary(out, "candidate_runes", candidate)
    _attach_rune_summary(out, "equipped_runes", equipped)
    return out


def _uncalculated_item_name(text: str) -> str | None:
    parsed = parse_poe2_items(text)
    if not parsed:
        return None
    item = as_obj_dict(parsed[0])
    if not infer_candidate_slots(item):
        return None
    return dict_str(item, "name") or dict_str(item, "base_type", "unknown item")


def format_not_calculated_block(item_texts: Sequence[str]) -> str:
    """Names pasted gear without a comparison, so the model does not judge it by its mod lines."""
    resolved = tuple(map(_uncalculated_item_name, item_texts))
    names = [name for name in resolved if name]
    if not names:
        return ""
    return (
        "### PASTED BUT NOT CALCULATED IN PoB2\n"
        f"PoB2 has no result for: {', '.join(names)}. Give no verdict on these from their mods. Say in one sentence that "
        "they were not calculated and that the user can paste them again on their own."
    )


def format_item_value_block(comparisons: Sequence[ObjMap]) -> str:
    """Pasted items in a chat without a build: nothing to swap, only their worth to other builds."""
    items: DictList = []
    for comp in comparisons:
        cand = as_obj_dict(comp.get("candidate"))
        items.append({"item": cand.get("name") or cand.get("base_type"), "item_value": comp.get("item_value")})
    return (
        "### PASTED ITEM FOR OTHER BUILDS (tiers read from PoB2 just now)\n"
        "No build is loaded, so nothing was compared with a character. " + ITEM_VALUE_NOTE
        + "The user sees this on a card above your answer.\n```json\n"
        + json.dumps(items, indent=2, ensure_ascii=False)
        + "\n```"
    )


def format_swap_block(results: Sequence[ObjMap]) -> str:
    return (
        "### PASTED ITEM SWAPPED INTO THE BUILD (deterministic, calculated just now)\n"
        "Each entry puts the pasted item in `slot` in place of `replaces`. "
        + CHARACTER_RESULT_NOTE
        + "`deltas.dps` is only the two weapons' tooltip DPS. Where `character_unavailable` is present, "
        "PoB2's result is missing for the reason it gives: say that reason in one sentence. With "
        "`character_pending` the item is still being translated: say the card updates itself when PoB2 is done. "
        + ITEM_VALUE_NOTE
        + "The user sees these numbers on a card above your answer, with an Equipped button, so give the verdict "
        "and the reasons instead of repeating every number.\n"
        "```json\n"
        + json.dumps(list(results), indent=2, ensure_ascii=False)
        + "\n```"
    )


def format_overlay_compare_block(compares: Sequence[ObjMap]) -> str:
    """Prompt block for items the user Ctrl+C'd in game and compared against their equipped gear."""
    payload: DictList = []
    for el in compares:
        data = as_obj_dict(el.get("data"))
        data.pop("source", None)
        payload.append(data)
    if all(as_obj_dict(d.get("deltas")).get("character") for d in payload):
        return (
            "### IN-GAME ITEM SWAP COMPARISON (deterministic)\n"
            "The user copied `candidate` in game and wants to know whether to swap it in for `equipped`. "
            + CHARACTER_RESULT_NOTE
            + "`deltas.dps` (if present) is only the two weapons' tooltip DPS.\n"
            "```json\n"
            + json.dumps(payload, indent=2, ensure_ascii=False)
            + "\n```"
        )
    return (
        "### IN-GAME ITEM SWAP COMPARISON (deterministic, from the Item Parser)\n"
        "The user copied `candidate` in game and wants to know whether to swap it in for `equipped`. "
        "`deltas.dps` compares the two items' weapon DPS (the tooltip DPS: base damage, local mods, "
        "quality and attack speed), and `equipped.metrics.dps` is the equipped weapon's DPS. "
        "Trust these numbers and quote them. They do not include the character's skills, supports, "
        "passives or global mods (e.g. `increased Elemental Damage with Attacks`, `+1 to Level of all "
        "Projectile Skills`), so weigh those in your own reasoning against the loaded build and say "
        "the final character DPS needs PoB2 to confirm. Never claim a DPS value is missing when "
        "`deltas.dps` or `equipped.metrics.dps` is present.\n"
        "```json\n"
        + json.dumps(payload, indent=2, ensure_ascii=False)
        + "\n```"
    )


def _is_equip_match_valid(body: str, match: re.Match[str], *, is_question: bool) -> bool:
    if EQUIP_NOT_A_STATEMENT_BEFORE_RE.search(body[: match.start()]):
        return False
    rest = body[match.end() :]
    if TURKISH_QUESTION_PARTICLE_RE.match(rest):
        return False
    # "I equipped it?" asks; "taktım dps ne kadar arttı?" states it and then asks something else.
    return not (is_question and len(rest.split()) <= 3)


def _match_equip_in_body(body: str, *, is_question: bool) -> bool:
    return any(
        _is_equip_match_valid(body, match, is_question=is_question)
        for match in EQUIP_STATEMENT_RE.finditer(body)
    )


def _clause_is_equip_statement(clause: str) -> bool:
    body = clause.rstrip(",;.!? \t")
    is_question = clause.rstrip().endswith("?")
    if not is_question and EQUIP_BARE_RE.fullmatch(body.strip()):
        return True
    return _match_equip_in_body(body, is_question=is_question)


def is_equip_statement(text: str) -> bool:
    """Whether the message states that the user has equipped something (English or Turkish)."""
    return any(_clause_is_equip_statement(clause) for clause in CLAUSE_RE.findall((text or "").replace("İ", "i")))
