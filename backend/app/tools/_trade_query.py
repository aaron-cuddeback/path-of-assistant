"""Pure trade query builder helpers decomposed from ``build_trade_query``."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from urllib.parse import quote

from app.tools._trade_stats import first_number, is_stat_id, resolve_stat, split_mod_suffix
from app.tools._trade_types import (
    Number,
    QueryState,
    as_str_dict,
    clean_num,
    has_non_ascii_letter,
    is_finite_number,
    is_obj_list,
    is_obj_tuple,
    put_query_filter,
    to_dict_list,
    to_obj_list,
    to_range,
)

TRADE_SITE = "https://www.pathofexile.com"
TRADE_SEARCH_URL = TRADE_SITE + "/trade2/search/poe2/{league}"

CATEGORY_ALIASES: dict[str, str] = {
    "2h sword": "weapon.twosword",
    "two handed sword": "weapon.twosword",
    "two-handed sword": "weapon.twosword",
    "greatsword": "weapon.twosword",
    "1h sword": "weapon.onesword",
    "one handed sword": "weapon.onesword",
    "one-handed sword": "weapon.onesword",
    "2h axe": "weapon.twoaxe",
    "2h mace": "weapon.twomace",
    "1h axe": "weapon.oneaxe",
    "1h mace": "weapon.onemace",
    "staves": "weapon.staff",
    "quarterstaves": "weapon.warstaff",
    "foci": "armour.focus",
    "helm": "armour.helmet",
    "helmet": "armour.helmet",
    "body armour": "armour.chest",
    "body armor": "armour.chest",
    "chest": "armour.chest",
    "gloves": "armour.gloves",
    "boots": "armour.boots",
    "shield": "armour.shield",
    "amulet": "accessory.amulet",
    "ring": "accessory.ring",
    "belt": "accessory.belt",
    "charm": "flask.charm",
    "life flask": "flask.life",
    "mana flask": "flask.mana",
    "jewel": "jewel",
    "waystone": "map.waystone",
}

EQUIPMENT_FILTERS: dict[str, str] = {
    "pdps": "pdps",
    "edps": "edps",
    "dps": "dps",
    "aps": "aps",
    "crit": "crit",
    "armour": "ar",
    "evasion": "ev",
    "energy_shield": "es",
    "spirit": "spirit",
    "block": "block",
    "rune_sockets": "rune_sockets",
}

STATUS_OPTIONS: frozenset[str] = frozenset({"available", "securable", "onlineleague", "online", "any"})
PRICE_CURRENCIES: frozenset[str] = frozenset(
    {
        "exalted_divine",
        "aug",
        "transmute",
        "exalted",
        "regal",
        "chaos",
        "vaal",
        "alch",
        "divine",
        "annul",
        "mirror",
    }
)
CURRENCY_ALIASES: dict[str, str] = {
    "ex": "exalted",
    "exalt": "exalted",
    "exalts": "exalted",
    "exalted orb": "exalted",
    "div": "divine",
    "divines": "divine",
    "divine orb": "divine",
    "c": "chaos",
    "chaos orb": "chaos",
}
_VALID_RARITIES: frozenset[str] = frozenset({"normal", "magic", "rare", "unique", "nonunique"})
_FALSE_STRINGS: frozenset[str] = frozenset({"", "false", "no", "0"})
_EXCLUDED_LEAGUES: frozenset[str] = frozenset({"Standard", "Hardcore"})
_WEAPON_ARMOUR_CLASSES: frozenset[str] = frozenset({"weapon", "armour"})
_NON_CAT_RE = re.compile(r"[^a-z0-9.]")

TranslateNameFn = Callable[[str, str], str | None]
TranslateModFn = Callable[[str], str | None]


def _base_group_class(group_id: str) -> str:
    gid = group_id.lower()
    if gid.startswith("weapon"):
        return "weapon"
    if gid.startswith("armour"):
        return "armour"
    return "other"


def _find_base_class(items_data: object, wanted: str) -> str | None:
    for group in to_dict_list(items_data):
        gid = str(group.get("id", ""))
        for entry in to_dict_list(group.get("entries")):
            if str(entry.get("type", "")).lower() == wanted:
                return _base_group_class(gid)
    return None


def _category_item_class(cat: str) -> str:
    head = cat.split(".", maxsplit=1)[0]
    if head in _WEAPON_ARMOUR_CLASSES and cat != "armour.quiver":
        return head
    return "other"


def _clean_lower(value: str | None) -> str:
    return (value or "").strip().lower()


def item_class(category: str | None, base_type: str | None, items_data: object) -> str | None:
    """'weapon', 'armour' or 'other' for the searched item; None when nothing identifies it."""
    cat = _clean_lower(category)
    if cat:
        return _category_item_class(cat)
    wanted = _clean_lower(base_type)
    return _find_base_class(items_data, wanted) if wanted else None


def _cat_key(text: str) -> str:
    return _NON_CAT_RE.sub("", text.lower()).replace("handed", "hand")


def _collect_category_options(filters_data: object) -> dict[str, str]:
    options: dict[str, str] = {}
    for group in to_dict_list(filters_data):
        for flt in to_dict_list(group.get("filters")):
            if flt.get("id") != "category":
                continue
            _add_filter_options(options, flt.get("option"))
    return options


def _add_filter_options(options: dict[str, str], option_obj: object) -> None:
    option = as_str_dict(option_obj)
    if option is None:
        return
    for opt in to_dict_list(option.get("options")):
        opt_id = opt.get("id")
        if opt_id:
            sid = str(opt_id)
            options[_cat_key(sid)] = sid
            options[_cat_key(str(opt.get("text", "")))] = sid


def _add_category_aliases(options: dict[str, str]) -> None:
    official = frozenset(options.values())
    for alias, cat in CATEGORY_ALIASES.items():
        if cat in official:
            options.setdefault(_cat_key(alias), cat)


def _lookup_category(options: dict[str, str], wanted: str) -> str | None:
    for candidate in (wanted, wanted.rstrip("s")):
        if candidate in options:
            return options[candidate]
    return None


def resolve_category(category: str, filters_data: object) -> str | None:
    """Map 'Two Hand Sword', '2h sword' or 'weapon.twosword' to a trade category option."""
    wanted = _cat_key(category or "")
    if not wanted:
        return None
    options = _collect_category_options(filters_data)
    _add_category_aliases(options)
    return _lookup_category(options, wanted)


def _format_item_match(uniques: list[dict[str, str]], bases: list[str]) -> dict[str, object]:
    if uniques:
        return {"kind": "unique", "name": uniques[0]["name"], "types": [u["type"] for u in uniques]}
    if bases:
        return {"kind": "base", "type": bases[0]}
    return {"kind": "unknown"}


def resolve_item_name(name: str, items_data: object) -> dict[str, object]:
    """Look up a unique name ('Greentusk') or base type ('Corroded Blade') in trade item data."""
    wanted = (name or "").strip().lower()
    uniques: list[dict[str, str]] = []
    bases: list[str] = []
    for group in to_dict_list(items_data):
        _collect_item_matches(group, wanted, uniques, bases)
    return _format_item_match(uniques, bases)


def _match_item_entry(
    entry: dict[str, object],
    wanted: str,
    uniques: list[dict[str, str]],
    bases: list[str],
) -> None:
    raw_name = entry.get("name")
    entry_type = str(entry.get("type", ""))
    if raw_name:
        if str(raw_name).lower() == wanted:
            uniques.append({"name": str(raw_name), "type": entry_type})
        return
    if entry_type.lower() == wanted:
        bases.append(entry_type)


def _collect_item_matches(
    group: dict[str, object],
    wanted: str,
    uniques: list[dict[str, str]],
    bases: list[str],
) -> None:
    for entry in to_dict_list(group.get("entries")):
        _match_item_entry(entry, wanted, uniques, bases)


def _is_excluded_league_name(lid: str) -> bool:
    low = lid.lower()
    if lid in _EXCLUDED_LEAGUES or low.startswith("hc "):
        return True
    return "hardcore" in low or "ssf" in low


def _is_softcore_trade_league(league: dict[str, object]) -> str | None:
    if league.get("realm", "poe2") != "poe2":
        return None
    lid = str(league.get("id", ""))
    return None if _is_excluded_league_name(lid) else lid


def pick_default_league(leagues_data: object) -> str:
    """Current softcore trade league (e.g. 'Conquerors of Wraeclast'), else Standard."""
    for league in to_dict_list(leagues_data):
        picked = _is_softcore_trade_league(league)
        if picked is not None:
            return picked
    return "Standard"


def _valid_league_ids(leagues_data: list[dict[str, object]]) -> set[str]:
    return {str(lg["id"]) for lg in leagues_data if lg.get("id")}


def _record_league_warning(state: QueryState, league: str, message: str) -> None:
    state.warnings.append(message)
    state.unresolved.append(f"league: {league}")


def _warn_league_issue(state: QueryState, league: str, valid_leagues: set[str], requested: str) -> None:
    if valid_leagues:
        if league not in valid_leagues:
            _record_league_warning(
                state,
                league,
                f"League '{league}' is not an active trade league; valid: {sorted(valid_leagues)}.",
            )
        return
    if requested:
        _record_league_warning(
            state,
            league,
            f"League '{league}' could not be checked: the trade league list is not available.",
        )


def resolve_league(state: QueryState) -> str:
    leagues_data = to_dict_list(state.data.get("leagues"))
    requested = state.text_field("league")
    league = requested or pick_default_league(leagues_data)
    valid_leagues = _valid_league_ids(leagues_data)
    lower_map = {lid.lower(): lid for lid in sorted(valid_leagues)}
    league = lower_map.get(league.lower(), league)
    _warn_league_issue(state, league, valid_leagues, requested)
    return league


def _find_item_with_translation(state: QueryState, name: str, translate_name: TranslateNameFn) -> dict[str, object]:
    items_data = state.data.get("items")
    found = resolve_item_name(name, items_data)
    if found["kind"] != "unknown":
        return found
    english = translate_name(name, "item")
    if not english:
        return found
    translated = resolve_item_name(english, items_data)
    if translated["kind"] != "unknown":
        state.translations.append({"from": name, "to": english})
        return translated
    return found


def _requested_base_lower(base_type: str, translate_name: TranslateNameFn) -> str:
    if not base_type:
        return ""
    return (translate_name(base_type, "item") or base_type).lower()


def _pick_unique_base(state: QueryState, name: str, types: list[str], base_type: str, *, base_lower: str) -> None:
    by_lower = {t.lower(): t for t in types}
    if base_lower and base_lower in by_lower:
        state.query["type"] = by_lower[base_lower]
    else:
        _pick_default_unique_base(state, name, types, base_type)


def _apply_unique_item(
    state: QueryState,
    found: dict[str, object],
    base_type: str,
    translate_name: TranslateNameFn,
) -> None:
    name = str(found["name"])
    types = [str(t) for t in to_obj_list(found.get("types"))]
    state.query["name"] = name
    base_lower = _requested_base_lower(base_type, translate_name)
    _pick_unique_base(state, name, types, base_type, base_lower=base_lower)
    _force_unique_rarity(state, name)


def _pick_default_unique_base(state: QueryState, name: str, types: list[str], base_type: str) -> None:
    if base_type:
        state.warnings.append(f"'{name}' does not exist on base '{base_type}'; bases: {types}.")
    state.query["type"] = types[0]
    if len(types) > 1:
        state.warnings.append(
            f"'{name}' exists on several bases {types}; using '{types[0]}'. Pass base_type to pick another."
        )


def _force_unique_rarity(state: QueryState, name: str) -> None:
    raw_rarity = state.spec.get("rarity")
    if raw_rarity and str(raw_rarity).lower() != "unique":
        state.warnings.append(f"'{name}' is a unique; rarity '{raw_rarity}' was replaced with 'unique'.")
    state.spec = {**state.spec, "rarity": "unique"}


def _apply_base_only(state: QueryState, base_type: str, translate_name: TranslateNameFn) -> None:
    found = _find_item_with_translation(state, base_type, translate_name)
    if found["kind"] == "base":
        state.query["type"] = str(found["type"])
    else:
        state.warnings.append(f"Base type '{base_type}' was not found in trade item data; ignored.")
        state.unresolved.append(f"base_type: {base_type}")


def apply_item_filters(state: QueryState, translate_name: TranslateNameFn) -> None:
    item_name = state.text_field("item_name")
    base_type = state.text_field("base_type")
    base_used = False
    if item_name:
        base_used = _apply_named_item(state, item_name, base_type, translate_name)
    if base_type and not base_used:
        _apply_base_only(state, base_type, translate_name)


def _apply_named_base(state: QueryState, item_name: str, found: dict[str, object], base_type: str) -> None:
    matched_type = str(found["type"])
    state.query["type"] = matched_type
    if base_type and base_type.lower() != matched_type.lower():
        state.warnings.append(f"item_name '{item_name}' is itself a base type; base_type '{base_type}' ignored.")
        state.unresolved.append(f"base_type: {base_type}")


def _apply_named_item(
    state: QueryState,
    item_name: str,
    base_type: str,
    translate_name: TranslateNameFn,
) -> bool:
    found = _find_item_with_translation(state, item_name, translate_name)
    kind = found["kind"]
    if kind == "unique":
        _apply_unique_item(state, found, base_type, translate_name)
        return True
    if kind == "base":
        _apply_named_base(state, item_name, found, base_type)
        return True
    state.warnings.append(f"Item '{item_name}' was not found in trade item data; ignored.")
    state.unresolved.append(f"item_name: {item_name}")
    return False


def _resolve_category_with_translation(
    state: QueryState,
    category: str,
    translate_name: TranslateNameFn,
) -> str | None:
    filters_data = state.data.get("filters")
    cat = resolve_category(category, filters_data)
    if cat:
        return cat
    english = translate_name(category, "category")
    if not english:
        return None
    translated = resolve_category(english, filters_data)
    if translated:
        state.translations.append({"from": category, "to": english})
    return translated


def _apply_category_filter(state: QueryState, translate_name: TranslateNameFn) -> None:
    category = state.text_field("category")
    if not category:
        return
    cat = _resolve_category_with_translation(state, category, translate_name)
    if cat:
        put_query_filter(state.filters, "type_filters", "category", {"option": cat})
    else:
        state.warnings.append(f"Unknown item category '{category}'; ignored.")
        state.unresolved.append(f"category: {category}")


def _apply_rarity_and_ilvl(state: QueryState) -> None:
    raw_rarity = state.spec.get("rarity")
    if raw_rarity:
        rarity = str(raw_rarity).lower()
        if rarity in _VALID_RARITIES:
            put_query_filter(state.filters, "type_filters", "rarity", {"option": rarity})
        else:
            state.warnings.append(f"Unknown rarity '{raw_rarity}'; ignored.")
            state.unresolved.append(f"rarity: {raw_rarity}")
    min_ilvl = state.amount("min_item_level")
    if min_ilvl is not None:
        put_query_filter(state.filters, "type_filters", "ilvl", {"min": min_ilvl})


def _apply_corrupted_filter(state: QueryState) -> None:
    corrupted = state.spec.get("corrupted")
    if corrupted is None:
        return
    flag = corrupted.strip().lower() not in _FALSE_STRINGS if isinstance(corrupted, str) else bool(corrupted)
    put_query_filter(state.filters, "misc_filters", "corrupted", {"option": "true" if flag else "false"})


def _normalize_price_currency(state: QueryState) -> str:
    raw = str(state.spec.get("price_currency") or "exalted").lower()
    currency = CURRENCY_ALIASES.get(raw, raw)
    if currency in PRICE_CURRENCIES:
        return currency
    state.warnings.append(f"Unknown currency '{currency}'; using exalted.")
    state.unresolved.append(f"price_currency: {currency}")
    return "exalted"


def _apply_corrupted_and_price(state: QueryState) -> None:
    _apply_corrupted_filter(state)
    max_price = state.amount("max_price", "a price cannot be negative")
    if max_price is None:
        return
    put_query_filter(state.filters, "trade_filters", "price", {"max": max_price, "option": _normalize_price_currency(state)})


def apply_type_and_misc_filters(state: QueryState, translate_name: TranslateNameFn) -> None:
    _apply_category_filter(state, translate_name)
    _apply_rarity_and_ilvl(state)
    for key, trade_key in EQUIPMENT_FILTERS.items():
        rng = to_range(state.amount(f"min_{key}"), state.amount(f"max_{key}"))
        if rng:
            put_query_filter(state.filters, "equipment_filters", trade_key, rng)
    max_level = state.amount("max_level")
    if max_level is not None:
        put_query_filter(state.filters, "req_filters", "lvl", {"max": max_level})
    _apply_corrupted_and_price(state)


def _nested_category_option(type_filters: dict[str, object] | None) -> str:
    if type_filters is None:
        return ""
    inner = as_str_dict(type_filters.get("filters"))
    cat_obj = as_str_dict(inner.get("category")) if inner is not None else None
    return str(cat_obj.get("option", "")) if cat_obj is not None else ""


def _searched_item_class(state: QueryState) -> str | None:
    category_opt = _nested_category_option(state.filters.get("type_filters"))
    raw_type = state.query.get("type")
    base_type = str(raw_type) if raw_type is not None else None
    return item_class(category_opt, base_type, state.data.get("items"))


def _wrap_raw_stats(raw_stats: object) -> list[object] | None:
    if isinstance(raw_stats, (str, dict)):
        return [raw_stats]
    if is_obj_list(raw_stats) or is_obj_tuple(raw_stats):
        return list(raw_stats)
    return None


def _extract_raw_stats(state: QueryState) -> list[object]:
    raw_stats = state.spec.get("stats")
    if raw_stats is None:
        return []
    wrapped = _wrap_raw_stats(raw_stats)
    if wrapped is not None:
        return wrapped
    state.reject("stats", raw_stats, "expected a list of mod lines")
    return []


def _coerce_stat_dict(state: QueryState, raw: object) -> dict[str, object] | None:
    if isinstance(raw, str):
        return {"text": raw}
    parsed = as_str_dict(raw)
    if parsed is None:
        state.reject("stat", raw, "expected mod text or an object")
    return parsed


def _is_empty_stat_value(value: object) -> bool:
    return value is None or value == ""


def _strip_or_none(text: str) -> str | None:
    stripped = text.strip()
    return stripped if stripped else None


def _read_stat_text(state: QueryState, item: dict[str, object]) -> str | None:
    raw_text = item.get("text") or item.get("id")
    if _is_empty_stat_value(raw_text):
        return None
    if not isinstance(raw_text, str):
        state.reject("stat", raw_text, "expected mod text")
        return None
    return _strip_or_none(raw_text)


def _parse_stat_entry(state: QueryState, raw: object) -> tuple[str, str | None, dict[str, object]] | None:
    item = _coerce_stat_dict(state, raw)
    if item is None:
        return None
    text = _read_stat_text(state, item)
    if text is None:
        return None
    return text, _read_stat_type(state, text, item), item


def _read_stat_type(state: QueryState, text: str, item: dict[str, object]) -> str | None:
    stat_type = item.get("type")
    if stat_type is not None and not isinstance(stat_type, str):
        state.warnings.append(f"Stat type {stat_type!r} for '{text}' is not text; ignored.")
        return None
    return stat_type


def _translated_beats_original(hit: dict[str, object], translated: dict[str, object]) -> bool:
    if "error" not in translated:
        return True
    return bool(translated.get("candidates")) and "error" in hit


def _is_exact_hit(hit: dict[str, object]) -> bool:
    return "error" not in hit and bool(hit.get("exact"))


def _resolve_with_translation(
    lookup: str,
    stats_data: object,
    stat_type: str | None,
    searched_class: str | None,
    *,
    translate_mod: TranslateModFn,
) -> tuple[dict[str, object], str | None]:
    hit = resolve_stat(lookup, stats_data, stat_type, item_class=searched_class)
    if _is_exact_hit(hit):
        return hit, None
    english = translate_mod(lookup)
    if not english:
        return hit, None
    translated = resolve_stat(english, stats_data, stat_type, item_class=searched_class)
    return (translated, english) if _translated_beats_original(hit, translated) else (hit, None)


def _record_stat_error(
    state: QueryState,
    text: str,
    hit: dict[str, object],
    english: str | None,
) -> None:
    state.warnings.append(str(hit["error"]))
    state.unresolved.append(f"stat: {text}")
    candidates = to_dict_list(hit.get("candidates"))
    if not candidates:
        return
    entry: dict[str, object] = {"requested": text, "candidates": candidates}
    if english:
        entry["translated"] = english
    state.stat_candidates.append(entry)
    shown = "; ".join(f"'{c['text']}' ({c['id']})" for c in candidates)
    state.warnings.append(f"Candidates for '{text}': {shown}.")


def _inferred_stat_min(text: str, by_id: bool, mod_text: str, hit_text: str) -> Number | None:
    if by_id:
        return first_number(text.partition(" ")[2])
    return first_number(mod_text, hit_text)


def _scale_min_value(min_value: Number | None, roll_share: float) -> Number | None:
    if roll_share != 1 and min_value is not None and min_value > 0:
        return clean_num(round(min_value * roll_share, 1))
    return min_value


def _compute_stat_range(
    state: QueryState,
    text: str,
    item: dict[str, object],
    lookup_info: tuple[bool, str, str, float],
) -> dict[str, Number] | None:
    by_id, mod_text, hit_text, roll_share = lookup_info
    min_value = state.number(item.get("min"), f"stat min ({text})")
    max_value = state.number(item.get("max"), f"stat max ({text})")
    if min_value is None and "max" not in item:
        min_value = _inferred_stat_min(text, by_id, mod_text, hit_text)
    return to_range(_scale_min_value(min_value, roll_share), max_value)


def _extract_hit_ids(hit: dict[str, object]) -> list[str]:
    raw_ids = to_obj_list(hit.get("ids"))
    return [str(sid) for sid in raw_ids] if raw_ids else [str(hit["id"])]


def _append_stat_members(state: QueryState, members: list[dict[str, object]]) -> None:
    if len(members) == 1:
        state.and_filters.append(members[0])
    else:
        state.either_groups.append({"type": "count", "value": {"min": 1}, "filters": members, "disabled": False})


def _append_resolved_stat(
    state: QueryState,
    text: str,
    hit: dict[str, object],
    value: dict[str, Number] | None,
    *,
    english: str | None,
) -> None:
    ids = _extract_hit_ids(hit)
    _append_stat_members(state, _build_stat_members(ids, value))
    state.resolved_stats.append(_format_resolved_entry(text, hit, ids, value, english=english))
    if not hit.get("exact"):
        state.warnings.append(
            f"'{text}' is not exact stat text; it was matched to '{hit['text']}' ({hit['id']}), "
            "the only trade stat it can mean. Check that this is the mod that is meant."
        )


def _build_stat_members(ids: list[str], value: dict[str, Number] | None) -> list[dict[str, object]]:
    members: list[dict[str, object]] = []
    for sid in ids:
        member: dict[str, object] = {"id": sid, "disabled": False}
        if value:
            member["value"] = value
        members.append(member)
    return members


def _attach_entry_extras(entry: dict[str, object], hit: dict[str, object], ids: list[str]) -> None:
    alts = hit.get("alternatives")
    if alts and not hit.get("exact"):
        entry["alternatives"] = alts
    if len(ids) > 1:
        entry["ids"] = ids
        entry["same_text_stats"] = len(ids)
        entry["note"] = (
            f"The trade site lists {len(ids)} stats with exactly this text; the filter "
            "matches an item that has any one of them."
        )


def _format_resolved_entry(
    text: str,
    hit: dict[str, object],
    ids: list[str],
    value: dict[str, Number] | None,
    *,
    english: str | None,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "requested": text,
        "matched": hit["text"],
        "id": hit["id"],
        "type": hit["type"],
        "exact": hit["exact"],
    }
    if english:
        entry["translated"] = english
    if value:
        entry["value"] = value
    _attach_entry_extras(entry, hit, ids)
    return entry


def _resolve_stat_hit(
    lookup: str,
    stats_data: object,
    effective_type: str | None,
    searched_class: str | None,
    *,
    by_id: bool,
    translate_mod: TranslateModFn,
) -> tuple[dict[str, object], str | None]:
    if by_id:
        return resolve_stat(lookup, stats_data, effective_type, item_class=searched_class), None
    return _resolve_with_translation(
        lookup, stats_data, effective_type, searched_class, translate_mod=translate_mod
    )


def _finalize_stat_hit(
    state: QueryState,
    text: str,
    lookup_meta: tuple[bool, str, float],
    hit: dict[str, object],
    *,
    item: dict[str, object],
    english: str | None,
) -> None:
    by_id, lookup, roll_share = lookup_meta
    if _is_untranslated_foreign(hit, english, lookup):
        hit = {"error": f"'{text}' is not English mod text and has no known translation."}
    if "error" in hit:
        _record_stat_error(state, text, hit, english)
        return
    lookup_info = (by_id, english or lookup, str(hit["text"]), roll_share)
    value = _compute_stat_range(state, text, item, lookup_info)
    _append_resolved_stat(state, text, hit, value, english=english)


def _process_one_stat(
    state: QueryState,
    raw: object,
    searched_class: str | None,
    roll_share: float,
    *,
    translate_mod: TranslateModFn,
) -> None:
    parsed = _parse_stat_entry(state, raw)
    if parsed is None:
        return
    text, stat_type, item = parsed
    by_id = is_stat_id(text)
    lookup, suffix_type = (text, None) if by_id else split_mod_suffix(text)
    hit, english = _resolve_stat_hit(
        lookup,
        state.data.get("stats"),
        stat_type or suffix_type,
        searched_class,
        by_id=by_id,
        translate_mod=translate_mod,
    )
    _finalize_stat_hit(state, text, (by_id, lookup, roll_share), hit, item=item, english=english)


def _is_untranslated_foreign(hit: dict[str, object], english: str | None, lookup: str) -> bool:
    if "error" in hit or hit.get("exact") or english:
        return False
    return has_non_ascii_letter(lookup)


def _parse_roll_share(raw_share: object) -> float:
    if is_finite_number(raw_share) and raw_share != 0:
        return float(raw_share)
    return 1.0


def _collect_stat_groups(state: QueryState) -> list[dict[str, object]]:
    stat_groups: list[dict[str, object]] = []
    if state.and_filters:
        stat_groups.append({"type": "and", "filters": state.and_filters, "disabled": False})
    stat_groups.extend(state.either_groups)
    return stat_groups


def apply_stat_filters(state: QueryState, translate_mod: TranslateModFn) -> None:
    searched_class = _searched_item_class(state)
    min_matches = state.amount("min_matches")
    roll_share = _parse_roll_share(state.spec.get("roll_share"))
    for raw in _extract_raw_stats(state):
        _process_one_stat(state, raw, searched_class, roll_share, translate_mod=translate_mod)
    state.query["stats"] = _apply_min_matches(_collect_stat_groups(state), min_matches, len(state.resolved_stats))


def _apply_min_matches(
    stat_groups: list[dict[str, object]],
    min_matches: Number | None,
    resolved_count: int,
) -> list[dict[str, object]]:
    if not min_matches or resolved_count <= min_matches:
        return stat_groups
    members: list[object] = []
    for group in stat_groups:
        members.extend(to_obj_list(group.get("filters")))
    return [{"type": "count", "value": {"min": max(1, int(min_matches))}, "filters": members, "disabled": False}]


def _known_stat_ids(stats_data: object) -> frozenset[str]:
    ids: set[str] = set()
    for group in to_dict_list(stats_data):
        for entry in to_dict_list(group.get("entries")):
            sid = entry.get("id")
            if sid is not None:
                ids.add(str(sid))
    return frozenset(ids)


def _format_weight_entry(mod: dict[str, object], known: frozenset[str]) -> dict[str, object] | None:
    mod_id = str(mod.get("id", ""))
    mod_weight = mod.get("weight")
    if known and mod_id not in known:
        return None
    if not is_finite_number(mod_weight):
        return None
    return {"id": mod_id, "text": str(mod.get("text", "")), "weight": float(f"{mod_weight:.3g}")}


def _select_weights(
    weighted_sum: dict[str, object],
    stats_data: object,
    used_filter_count: int,
) -> list[dict[str, object]]:
    known = _known_stat_ids(stats_data)
    raw_max = weighted_sum.get("max_filters")
    max_filters = int(raw_max) if is_finite_number(raw_max) else 0
    room = max(0, max_filters - used_filter_count)
    weights: list[dict[str, object]] = []
    for mod in to_dict_list(weighted_sum.get("mods")):
        formatted = _format_weight_entry(mod, known)
        if formatted is not None:
            weights.append(formatted)
    return weights[:room]


def _weight_filter(weight_entry: dict[str, object]) -> dict[str, object]:
    raw_weight = weight_entry.get("weight")
    val: Number = clean_num(float(raw_weight)) if is_finite_number(raw_weight) else 0
    return {"id": weight_entry["id"], "value": {"weight": val}}


def _weight_min_value(weighted_sum: dict[str, object]) -> Number:
    raw_min = weighted_sum.get("min")
    return clean_num(round(float(raw_min), 1)) if is_finite_number(raw_min) else 0


def _count_group_filters(stat_groups: list[dict[str, object]]) -> int:
    total = 0
    for group in stat_groups:
        total += len(to_obj_list(group.get("filters")))
    return total


def apply_weighted_sum(state: QueryState) -> list[dict[str, object]]:
    weighted_sum = as_str_dict(state.spec.get("weighted_sum"))
    if weighted_sum is None:
        return []
    stat_groups = to_dict_list(state.query.get("stats"))
    weights = _select_weights(weighted_sum, state.data.get("stats"), _count_group_filters(stat_groups))
    if not weights:
        return []
    weight_filters = [_weight_filter(w) for w in weights]
    stat_groups.insert(0, {"type": "weight", "value": {"min": _weight_min_value(weighted_sum)}, "filters": weight_filters})
    state.query["stats"] = stat_groups
    put_query_filter(state.filters, "misc_filters", "mirrored", {"option": "false"})
    return weights


def _warn_if_stale(state: QueryState) -> dict[str, object] | None:
    stale = as_str_dict(state.data.get("stale_data"))
    if stale:
        age = stale.get("age_hours", "?")
        state.warnings.append(
            "pathofexile.com could not be reached, so this link was built from saved trade data "
            f"about {age} h old; a mod or league added since then may be missing."
        )
    return stale


def _attach_optional_result_fields(
    result: dict[str, object],
    state: QueryState,
    weights: list[dict[str, object]],
    stale: dict[str, object] | None,
) -> None:
    if weights:
        result["weights"] = weights
    if state.stat_candidates:
        result["stat_candidates"] = state.stat_candidates
    if stale:
        result["stale_data"] = stale


def finalize_result(state: QueryState, league: str, weights: list[dict[str, object]]) -> dict[str, object]:
    if not state.filters:
        state.query.pop("filters", None)
    stale = _warn_if_stale(state)
    sort_spec = {"statgroup.0": "desc"} if weights else {"price": "asc"}
    payload: dict[str, object] = {"query": state.query, "sort": sort_spec}
    encoded = quote(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
    url = TRADE_SEARCH_URL.format(league=quote(league, safe="")) + "?q=" + encoded
    result: dict[str, object] = {
        "url": url,
        "league": league,
        "query": payload,
        "resolved_stats": state.resolved_stats,
        "translations": state.translations,
        "unresolved": state.unresolved,
        "warnings": state.warnings,
        "note": _result_note(bool(weights)),
    }
    _attach_optional_result_fields(result, state, weights, stale)
    return result


def _result_note(weighted: bool) -> str:
    prefix = "Open the URL in a browser; the trade site applies every filter on load. "
    if weighted:
        return (
            prefix
            + "Results are sorted by the PoB2-weighted sum (the most helpful items for this build first). "
            "The player must be logged in on the trade site: without a login it refuses a weighted search "
            "as too complex."
        )
    return prefix + "Results are sorted by price (cheapest first)."
