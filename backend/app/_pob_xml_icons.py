"""Pure helpers for PoE 2 wiki icon name candidates, payload parsing, and icon reuse."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app._pob_xml_types import as_dict, as_dict_list, as_mutable_dict_list, as_str, first_dict_item

_STRIP_OF_RE = re.compile(r"\s+of\s+.*$", flags=re.I)
_STRIP_TIER_PREFIX_RE = re.compile(r"^(?:Advanced|Expert|Superior|Exceptional)\s+", flags=re.I)
_STRIP_ROMAN_RE = re.compile(r"\s+(?:I|II|III|IV|V)$")
_ICON_BATCH_SIZE = 45
_MAX_SQL_NAMES = 120


@dataclass(frozen=True)
class IconQuerySpec:
    table: str
    name_field: str
    icon_field: str
    names: set[str]
    limit: int


def _append_unique(out: list[str], value: str) -> None:
    if value and value not in out:
        out.append(value)


def candidate_wiki_names(name: str) -> list[str]:
    """Generate clean lookup variants for PoE 2 items/gems (Magic affixes, tier prefixes & Roman numerals)."""
    clean = " ".join(name.strip().split())
    if not clean:
        return []
    out: list[str] = [clean]
    no_of = _STRIP_OF_RE.sub("", clean).strip()
    _append_unique(out, no_of)
    for base in list(out):
        _append_unique(out, _STRIP_TIER_PREFIX_RE.sub("", base).strip())
    words = no_of.split()
    if len(words) >= 3:
        for drop in (1, 2):
            if len(words) - drop >= 2:
                _append_unique(out, " ".join(words[drop:]))
    _append_unique(out, _STRIP_ROMAN_RE.sub("", clean))
    return list(dict.fromkeys(out))


def sql_in_clause(names: set[str]) -> str:
    escaped = [n.replace("\\", "\\\\").replace("'", "\\'") for n in list(names)[:_MAX_SQL_NAMES]]
    return ",".join(f"'{n}'" for n in escaped)


def build_cargo_params(spec: IconQuerySpec) -> dict[str, str]:
    return {
        "action": "cargoquery",
        "tables": spec.table,
        "fields": f"{spec.name_field},{spec.icon_field}",
        "where": f"{spec.name_field} IN ({sql_in_clause(spec.names)})",
        "limit": str(spec.limit),
    }


def parse_cargo_icon_files(answer: Mapping[str, object], name_field: str, icon_field: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for row in as_dict_list(answer.get("cargoquery")):
        raw_title = as_dict(row.get("title"))
        # Cargo answers with HTML entities (Beira&#039;s Anguish) and spaces in the field names
        title = {k.replace(" ", "_"): html.unescape(as_str(v)) for k, v in raw_title.items()}
        name_val = title.get(name_field)
        icon_val = title.get(icon_field)
        if name_val and icon_val:
            files[name_val.lower()] = icon_val
    return files


def chunk_file_titles(all_files: Sequence[str]) -> list[list[str]]:
    return [list(all_files[i : i + _ICON_BATCH_SIZE]) for i in range(0, len(all_files), _ICON_BATCH_SIZE)]


def parse_imageinfo_urls(answer: Mapping[str, object]) -> dict[str, str]:
    urls: dict[str, str] = {}
    pages = as_dict(as_dict(answer.get("query")).get("pages"))
    for page_obj in pages.values():
        page = as_dict(page_obj)
        title = as_str(page.get("title"))
        first_info = first_dict_item(page.get("imageinfo"))
        url = as_str(first_info.get("url"))
        if title and url:
            urls[title] = url
    return urls


def collect_variant_items(variant: Mapping[str, object]) -> list[dict[str, object]]:
    return [
        *as_mutable_dict_list(variant.get("items")),
        *as_mutable_dict_list(variant.get("swap_items")),
        *as_mutable_dict_list(variant.get("squire_items")),
    ]


def _add_lookup_names(target: set[str], raw_name: str) -> None:
    target.update(candidate_wiki_names(raw_name))


def collect_lookup_names(
    items: Sequence[Mapping[str, object]],
    skills: Sequence[Mapping[str, object]],
) -> tuple[set[str], set[str]]:
    item_names: set[str] = set()
    skill_names: set[str] = set()
    for it in items:
        _add_lookup_names(item_names, as_str(it.get("name")))
        _add_lookup_names(item_names, as_str(it.get("item_class")))
    for sk in skills:
        sk_name = as_str(sk.get("name"))
        _add_lookup_names(item_names, sk_name)
        _add_lookup_names(skill_names, sk_name)
        for sub in as_dict_list(sk.get("supports")):
            _add_lookup_names(item_names, as_str(sub.get("name")))
    return item_names, skill_names


def _resolve_icon_url(
    name_list: Sequence[str],
    mapping: Mapping[str, str],
    file_to_url: Mapping[str, str],
) -> str:
    for raw_nm in name_list:
        for cand in candidate_wiki_names(raw_nm):
            fname = mapping.get(cand.lower())
            if fname and fname in file_to_url:
                return file_to_url[fname]
    return ""


def _apply_item_icons(
    items: Sequence[dict[str, object]],
    item_files: Mapping[str, str],
    file_to_url: Mapping[str, str],
) -> None:
    for it in items:
        name = as_str(it.get("name"))
        item_class = as_str(it.get("item_class"))
        # For Unique items match by name first; for Rare items match by base_type (item_class)
        order = (name, item_class) if it.get("is_unique") else (item_class, name)
        url = _resolve_icon_url(order, item_files, file_to_url)
        if url:
            it["icon_url"] = url


def _apply_support_icons(
    supports: Sequence[dict[str, object]],
    item_files: Mapping[str, str],
    file_to_url: Mapping[str, str],
) -> None:
    for sub in supports:
        sub_url = _resolve_icon_url((as_str(sub.get("name")),), item_files, file_to_url)
        if sub_url:
            sub["icon_url"] = sub_url


def apply_resolved_icons(
    items: Sequence[dict[str, object]],
    skills: Sequence[dict[str, object]],
    mappings: tuple[Mapping[str, str], Mapping[str, str]],
    file_to_url: Mapping[str, str],
) -> None:
    item_files, skill_files = mappings
    _apply_item_icons(items, item_files, file_to_url)
    for sk in skills:
        sname = as_str(sk.get("name"))
        surl = _resolve_icon_url((sname,), skill_files, file_to_url) or _resolve_icon_url(
            (sname,), item_files, file_to_url
        )
        if surl:
            sk["icon_url"] = surl
        _apply_support_icons(as_mutable_dict_list(sk.get("supports")), item_files, file_to_url)


def _index_previous_icons(
    old_variant: Mapping[str, object],
) -> tuple[dict[str, str], dict[str, dict[str, object]]]:
    old_items = collect_variant_items(old_variant)
    item_icons = {as_str(it.get("name")): as_str(it.get("icon_url")) for it in old_items if it.get("icon_url")}
    skill_icons: dict[str, dict[str, object]] = {}
    for sk in as_dict_list(old_variant.get("skills")):
        skill_icons[as_str(sk.get("name"))] = sk
        for sub in as_dict_list(sk.get("supports")):
            skill_icons.setdefault(as_str(sub.get("name")), sub)
    return item_icons, skill_icons


def _fill_skill_icons(
    skills: Sequence[dict[str, object]],
    skill_icons: Mapping[str, Mapping[str, object]],
) -> None:
    for sk in skills:
        known = skill_icons.get(as_str(sk.get("name"))) or {}
        for key in ("icon_url", "gem_icon_url"):
            sk[key] = as_str(sk.get(key)) or as_str(known.get(key))
        for sub in as_mutable_dict_list(sk.get("supports")):
            known_sub = skill_icons.get(as_str(sub.get("name"))) or {}
            sub["icon_url"] = as_str(sub.get("icon_url")) or as_str(known_sub.get("icon_url"))


def reuse_icons(build: Mapping[str, object], previous: Mapping[str, object] | None) -> list[dict[str, object]]:
    """Fill empty pictures from another build that has them, matched by name. Returns the items still without one."""
    old_v0 = first_dict_item((previous or {}).get("variants"))
    item_icons, skill_icons = _index_previous_icons(old_v0)
    v0 = first_dict_item(build.get("variants"))
    missing: list[dict[str, object]] = []
    for it in collect_variant_items(v0):
        if not it.get("icon_url"):
            it["icon_url"] = item_icons.get(as_str(it.get("name")), "")
        if not it.get("icon_url"):
            missing.append(it)
    _fill_skill_icons(as_mutable_dict_list(v0.get("skills")), skill_icons)
    return missing
