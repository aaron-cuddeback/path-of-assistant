from __future__ import annotations

import base64
import collections
import contextlib
import functools
import hashlib
import json
import logging
import re
import shutil
import sys
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from app.ai.mcp_chat import oneshot_gemini_text, resolve_gemini_api_key, stream_gemini_mcp_turn
from app.config import get_settings
from app.item_compare import apply_english_metrics, character_unavailable
from app.item_parser import (
    ITEM_CLASS_PREFIXES,
    RARITY_PREFIXES,
    is_poe_item_text,
    parse_poe2_items,
    parse_poe2_items_with_text,
    split_typed_text,
)
from app.item_translate import english_text_for_metrics, translate_item_offline
from app.passive_tree import get_passive_tree
from app.sessions import session_store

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


def _resolve_python_exe() -> str:
    win_py = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
    if win_py.exists():
        return str(win_py)
    unix_py = BACKEND_DIR / ".venv" / "bin" / "python"
    if unix_py.exists():
        return str(unix_py)
    return sys.executable


PYTHON_EXE = _resolve_python_exe()


def _python_for_shell() -> str:
    """The interpreter path for commands the model runs: Bash (Claude on Windows) drops backslashes."""
    return PYTHON_EXE.replace("\\", "/")


_NO_WORKING_NOTES = (
    "Write only the answer for the player. Say nothing before or between tool calls, and never mention "
    "commands, file paths, shells, failed attempts or retries."
)

BASE_SYSTEM_PROMPT = """You are an expert Path of Exile 2 (PoE 2) build strategist, mechanics specialist, and gear advisor.

## Your Live PoE 2 MCP Tools (Use Them Autonomously!)
You have FULL multi-turn access to deterministic PoE 2 MCP tools — NEVER guess or say "I don't have data" without calling them first!

1. **Passive Skill Tree Tools (`tree-*` tools via MCP)**:
   - `poe2_tree_search`: Search all 5,422 PoE 2 v1.0 passive nodes with exact stats and point distance.
   - `poe2_tree_path` (passive `tree-path`): Exact shortest ordered route from the character's allocated tree (`--allocated` / `allocated` node ids copied from the `Allocated node ids` line of LOADED BUILD CONTEXT) to target nodes.
   - `poe2_tree_nearby`: Closest Keystones and Notables not yet allocated within N points.

2. **Wiki, Gems, Build & Trade MCP Tools**:
   - `poe2_wiki_search` / `poe2_wiki_page`: Official `poe2wiki.net` MediaWiki API.
   - `poe2_query_items` / `poe2_query_skills`: `poe2wiki.net` Cargo structured item and skill DB.
   - `poe2_search_gems`: Every skill and support gem from installed Path of Building 2.
   - `poe2_parse_items`: Deterministic Ctrl+C clipboard item DPS and resistance parser.
   - `poe2_pob_build_section`: Read raw PoB2 sections (`Items`, `Skills`, `Tree`, `Config`, `Build`).
   - `poe2_trade_search_link`: Ready-to-open `pathofexile.com/trade2` search URL. Copy that `url` value character for character from the tool output (never retype or hand-write URLs/stat IDs). Give exactly ONE link per search you ran; to change filters, run the tool again. When a result has `stat_candidates`, run the tool once more with the exact `text` of the candidate the user meant (ask the user only if two candidates are equally plausible). Never present a link as complete while its `unresolved` is non-empty: say which filter was left out. When a trade tool returns `warnings`, pass each of its `warnings` on to the user in one line. Do not add filters the user did not ask for.
   - `poe2_trade_price`: Live price check (opt-in, off by default). If it returns `error: price_check_disabled`, tell the user it can be turned on in Settings ("Live price check"), do NOT offer to turn it on or mention config files, and run `poe2_trade_search_link` instead.
   - `poe2_equip_compared`: Updates the session build ONLY when the user plainly states they already equipped the last compared item.
   - Prefer authoritative sources: `poe2wiki.net`, `pathofexile.com`, `poe2db.tw`{mobalytics_hint}.

## Strict Rules
- You have NO shell, command-line, or arbitrary file-write access. Only query data through the provided PoE 2 MCP tools.
- Never confuse PoE 1 with PoE 2 mechanics.
- When a `LOADED BUILD CONTEXT` is present it already holds the character's complete allocated passive tree (every node, small ones counted and summed), the runes in each item and each gem's level. Use them and never say you cannot see the allocated passives, runes or skills; only for a node's neighbours, pathing or point costs use the `tree-*` tools, always with `allocated` set to its `Allocated node ids`.
- Trust deterministic DPS numbers and passive path point totals from the MCP tools and Item Parser — never redo weapon DPS math mentally.
- Always respond in the **same language as the user's latest message** (Spanish if they write in Spanish, Turkish if they write in Turkish, English if in English), keeping official PoE 2 item, skill, ascendancy, passive node, and league names in English.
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


def _format_character_memory(mem: dict[str, Any] | None, max_chars: int = 4000) -> str:
    if not mem:
        return ""
    has_any = any(
        [
            mem.get("class_name"),
            mem.get("ascendancy"),
            mem.get("level_or_stage"),
            mem.get("main_skills"),
            mem.get("equipped_items"),
            mem.get("passive_nodes"),
            mem.get("notes"),
        ]
    )
    if not has_any:
        return ""

    lines: list[str] = ["## PINNED CHARACTER & BUILD MEMORY (ALWAYS REMEMBER THIS CHARACTER)"]
    identity_parts = [
        p
        for p in [
            mem.get("class_name"),
            mem.get("ascendancy"),
            mem.get("level_or_stage"),
        ]
        if p
    ]
    if identity_parts:
        lines.append("- **Character:** " + " / ".join(str(p) for p in identity_parts))

    skills = mem.get("main_skills") or []
    if skills:
        lines.append("- **Main Skills:** " + ", ".join(str(s) for s in skills[:12]))

    passives = mem.get("passive_nodes") or []
    if passives:
        lines.append("- **Notable/Keystone Passives:** " + ", ".join(str(n) for n in passives[:25]))

    items = mem.get("equipped_items") or []
    if items:
        lines.append("- **Equipped Items:**")
        for it in items[:15]:
            if isinstance(it, dict):
                name = it.get("name") or it.get("base_type") or "Item"
                rarity = it.get("rarity") or ""
                dps = it.get("dps")
                dps_str = (
                    f" [DPS: {dps.get('total_dps')}]"
                    if isinstance(dps, dict) and dps.get("total_dps")
                    else ""
                )
                mods = [str(m) for m in (it.get("mods") or [])[:5]]
                mods_str = (" — " + "; ".join(mods)) if mods else ""
                lines.append(f"  - {name} ({rarity}){dps_str}{mods_str}")
            else:
                lines.append(f"  - {it}")

    notes = str(mem.get("notes") or "").strip()
    if notes:
        lines.append(f"- **Notes:** {notes[:800]}")

    block = "\n".join(lines)
    if len(block) > max_chars:
        block = block[: max_chars - 20].rstrip() + "\n... [memory trimmed]"
    return block


def _format_pob_calculated_stats(
    pob_stats: dict[str, Any] | None,
    pob_config: dict[str, Any] | None,
) -> list[str]:
    if not pob_stats and not pob_config:
        return []

    lines: list[str] = [
        "\n### PoB2 Calculated Stats (Authoritative — datamined & computed by Path of Building 2; use these directly instead of manually summing resistances/DPS)"
    ]

    if pob_stats:
        off = pob_stats.get("offence") or {}
        defn = pob_stats.get("defence") or {}
        res = pob_stats.get("resistances") or {}
        attrs = pob_stats.get("attributes") or {}

        off_parts: list[str] = []
        if off.get("dps") is not None:
            src = f" ({off['dps_source']})" if off.get("dps_source") else ""
            off_parts.append(f"DPS: {off['dps']:,.1f}{src}" if isinstance(off["dps"], float) else f"DPS: {off['dps']:,}{src}")
        if off.get("speed") is not None:
            off_parts.append(f"Rate: {off['speed']}/s")
        if off.get("crit_chance") is not None:
            off_parts.append(f"Crit: {off['crit_chance']}%")
        crit_multi = off.get("crit_multiplier")
        if isinstance(crit_multi, (int, float)) and not isinstance(crit_multi, bool):
            # PoB2 stores the multiplier itself: 2 means a critical hit deals 200% (+100% Critical Damage Bonus)
            percent = crit_multi * 100 if crit_multi < 20 else crit_multi
            off_parts.append(f"Crit Damage: {percent:g}% of a hit (+{percent - 100:g}% Critical Damage Bonus)")
        if off.get("hit_chance") is not None:
            off_parts.append(f"Hit: {off['hit_chance']}%")
        if off_parts:
            lines.append("- **Offence:** " + " | ".join(off_parts))

        def_parts: list[str] = []
        for label, key in (
            ("Life", "life"),
            ("ES", "energy_shield"),
            ("Mana", "mana"),
            ("Spirit", "spirit"),
            ("Armour", "armour"),
            ("Evasion", "evasion"),
            ("Block", "block_chance"),
            ("EHP", "ehp"),
        ):
            val = defn.get(key)
            if val is not None and val != 0:
                suffix = "%" if key == "block_chance" else ""
                fmt = f"{val:,.0f}" if isinstance(val, (int, float)) and val >= 1000 else f"{val}"
                def_parts.append(f"{label}: {fmt}{suffix}")
        if def_parts:
            lines.append("- **Defence & Pools:** " + " | ".join(def_parts))

        res_parts: list[str] = []
        for label, key, oc_key in (
            ("Fire", "fire", "fire_overcap"),
            ("Cold", "cold", "cold_overcap"),
            ("Lightning", "lightning", "lightning_overcap"),
            ("Chaos", "chaos", "chaos_overcap"),
        ):
            val = res.get(key)
            if val is not None:
                oc = res.get(oc_key)
                if oc is not None and oc > 0:
                    res_parts.append(f"{label}: {val}% (+{oc}% overcap)")
                else:
                    res_parts.append(f"{label}: {val}%")
        if res_parts:
            lines.append("- **Resistances (incl. PoB2 Act penalty):** " + " | ".join(res_parts))

        attr_parts = [
            f"{label}: {attrs[key]}"
            for label, key in (("Str", "str"), ("Dex", "dex"), ("Int", "int"))
            if attrs.get(key) is not None
        ]
        if attr_parts:
            lines.append("- **Attributes:** " + " | ".join(attr_parts))

    if pob_config:
        cfg_parts: list[str] = []
        if pob_config.get("resistance_penalty") is not None:
            cfg_parts.append(f"Res Penalty: {pob_config['resistance_penalty']}%")
        if pob_config.get("enemy_level") is not None:
            cfg_parts.append(f"Enemy Lv: {pob_config['enemy_level']}")
        if pob_config.get("enemy_is_boss"):
            cfg_parts.append(f"Boss: {pob_config['enemy_is_boss']}")
        extra_flags = [
            k
            for k, v in (pob_config.get("inputs") or {}).items()
            if v is True and k not in {"resistancePenalty", "enemyLevel", "enemyIsBoss"}
        ][:8]
        if extra_flags:
            cfg_parts.append("Flags: " + ", ".join(extra_flags))
        if cfg_parts:
            lines.append("- **PoB2 Config:** " + " | ".join(cfg_parts))

    return lines


def _flatten_loaded_build(loaded_build: dict[str, Any]) -> dict[str, Any]:
    """Accept both build shapes a client can send.

    The web UI sends the active variant flattened (top-level ``items`` / ``skills`` / ``passives``);
    the build stored on a session keeps them under ``variants[n]``. Without this a client that
    sends the stored build would silently lose its gear and skills.
    """
    if any(loaded_build.get(key) for key in ("items", "skills", "passives")):
        return loaded_build
    variants = [v for v in (loaded_build.get("variants") or []) if isinstance(v, dict)]
    if not variants:
        return loaded_build

    active = None
    for key in ("active_variant_idx", "active_variant_index", "activeVariantIdx"):
        idx = loaded_build.get(key)
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(variants):
            active = variants[idx]
            break
    if active is None:
        wanted_id = loaded_build.get("active_variant_id")
        wanted_title = loaded_build.get("active_variant_title")
        active = next((v for v in variants if wanted_id and v.get("id") == wanted_id), None) or next(
            (v for v in variants if wanted_title and v.get("title") == wanted_title), None
        )
    if active is None:
        active = variants[0]

    return {
        **loaded_build,
        "active_variant_title": loaded_build.get("active_variant_title") or active.get("title") or "",
        "items": active.get("items") or [],
        "skills": active.get("skills") or [],
        "passives": active.get("passives") or {},
        "swap_items": active.get("swap_items") or [],
    }


def _gem_label(gem: dict[str, Any], fallback: str) -> str:
    """'Lightning Arrow (Lv 7, 12% quality)'. Level 1 with no quality adds nothing, so it is left out."""
    name = _skill_name(gem.get("name")) or fallback
    bits: list[str] = []
    level = gem.get("level")
    if isinstance(level, (int, float)) and not isinstance(level, bool) and level > 1:
        bits.append(f"Lv {int(level)}")
    quality = gem.get("quality")
    if isinstance(quality, (int, float)) and not isinstance(quality, bool) and quality > 0:
        bits.append(f"{int(quality)}% quality")
    return f"{name} ({', '.join(bits)})" if bits else name


# PoB2's own pseudo-skills (how it calculates Thorns damage), not skills the character has
_INTERNAL_SKILL_IDS = {"ThornsPlayer"}
_INTERNAL_SKILL_ID_RE = re.compile(r"^[A-Z][A-Za-z0-9]*Player$")


def _skill_name(raw: Any) -> str:
    """A skill's display name; builds stored before the import named granted skills hold ids like 'ManaDrainPlayer'."""
    name = str(raw or "").strip()[:80]
    if _INTERNAL_SKILL_ID_RE.match(name):
        name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name[: -len("Player")]).strip() or name
    return name


def _format_skills(skills: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for sk in skills:
        if not isinstance(sk, dict) or str(sk.get("name") or "") in _INTERNAL_SKILL_IDS:
            continue
        if len(out) >= 14:
            break
        label = _gem_label(sk, "Skill")
        source = str(sk.get("source") or "")
        if source.startswith("Item:"):
            label += f" (granted by {source.rsplit(':', 1)[-1][:60]})"
        supports = [
            _gem_label(sub, "") for sub in (sk.get("supports") or [])[:8] if isinstance(sub, dict) and sub.get("name")
        ]
        out.append(f"- **{label}**: {', '.join(supports)}" if supports else f"- **{label}**")
    return ["\n### Skills & Supports (gem level shown when above 1)", *out] if out else []


def _main_tree_node_ids(selected_ids: list[Any] | None) -> list[str]:
    """The allocated ids a passive route can start from (main tree, known to the local tree data)."""
    ids = [str(n) for n in (selected_ids or [])]
    if not ids:
        return []
    try:
        from app.passive_tree import get_passive_tree

        tree = get_passive_tree()
    except Exception as exc:  # tree data missing or unreadable
        logger.warning("Passive tree unavailable: %s", exc)
        return []
    canonical_ids = [tree.canonical_id(nid) for nid in ids]
    return [nid for nid in dict.fromkeys(canonical_ids) if tree._is_traversable_main(nid)]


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
    """Every allocated passive: named nodes with their stats, small nodes counted and summed.

    Worked out from the stored node ids at prompt time, so sessions imported before this existed
    get the full tree too. Without ids the local tree knows (a build can lack them) only the stored
    keystone / notable names are listed and the model is told the list is partial.
    """
    selected_ids = [str(n) for n in (passives.get("selected_ids") or [])]
    summary: dict[str, Any] | None = None
    if selected_ids:
        try:
            from app.passive_tree import get_passive_tree

            summary = (
                get_passive_tree()
                .for_character(class_name or "", ascendancy or "")
                .summarize_allocated(selected_ids, passives.get("attribute_overrides") or {})
            )
        except Exception as exc:  # tree data missing or unreadable: fall back to the stored names
            logger.warning("Passive tree summary failed: %s", exc)
        if summary is not None and summary["unknown"] >= summary["total"]:
            summary = None  # ids from another tree version: nothing to say about them

    def named(nodes: list[dict[str, Any]], limit: int) -> str:
        parts: list[str] = []
        for node in nodes[:limit]:
            name = str(node.get("name") or "")[:80]
            stats = "; ".join(str(st)[:160] for st in (node.get("stats") or [])[:5])
            parts.append(f"{name} [{stats}]" if stats else name)
        if len(nodes) > limit:
            parts.append(f"(+{len(nodes) - limit} more)")
        return " | ".join(parts)

    out: list[str] = []
    if summary is None:
        keystones = [k for k in (passives.get("keystones") or []) if isinstance(k, dict) and k.get("name")]
        notables = [n for n in (passives.get("notables") or []) if isinstance(n, dict) and n.get("name")]
        if not keystones and not notables:
            return out
        out.append("\n### Passive Tree (partial: only keystones and notables are known for this build)")
        if keystones:
            out.append("- **Keystones:** " + named(keystones, 12))
        if notables:
            out.append("- **Notables:** " + named(notables, 40))
        return out

    points = int(summary.get("passive_points") or 0)
    asc_points = int(summary.get("ascendancy_points") or 0)
    spent = f"{points} passive point{'' if points == 1 else 's'}"
    if asc_points:
        spent += f" + {asc_points} ascendancy point{'' if asc_points == 1 else 's'}"
    out.append(
        f"\n### Passive Tree ({spent} spent; the free class and ascendancy start nodes are not counted. "
        "This is the complete list, anything not listed here is NOT allocated)"
    )
    if summary["ascendancy"]:
        asc_name = next((n.get("ascendancy") for n in summary["ascendancy"] if n.get("ascendancy")), "")
        out.append(f"- **Ascendancy{' (' + asc_name + ')' if asc_name else ''}:** " + named(summary["ascendancy"], 16))
    if summary["keystones"]:
        out.append("- **Keystones:** " + named(summary["keystones"], 12))
    if summary["notables"]:
        out.append("- **Notables:** " + named(summary["notables"], 60))
    if summary["small"]:
        small = ", ".join(
            f"{e['name']} x{e['count']}" if e["count"] > 1 else str(e["name"]) for e in summary["small"][:40]
        )
        out.append("- **Small passives:** " + small)
    if summary["small_totals"]:
        out.append("- **Small passives add up to:** " + "; ".join(summary["small_totals"][:40]))
    if summary["jewel_sockets"]:
        socketed = len([j for j in (passives.get("jewels") or []) if isinstance(j, dict)])
        filled = f" ({socketed} with a jewel, listed under Gear)" if socketed else ""
        out.append(f"- **Jewel sockets allocated:** {summary['jewel_sockets']}{filled}")
    main_ids = _main_tree_node_ids(selected_ids)
    if main_ids:
        out.append(
            "- **Allocated node ids** (main tree; pass as they are to `tree-path --allocated` / "
            "`tree-nearby --allocated`): " + ",".join(main_ids)
        )
    if summary["unknown"]:
        out.append(f"- ({summary['unknown']} allocated node ids are not in the local tree data; update the tree data to see them)")
    return out


def _split_item_mods(item: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """An item's own mods, the names of its runes and what the runes grant.

    Rune mods are also among ``modifiers`` (the DPS maths needs them there); builds stored before
    runes were read keep a ``Rune: <name>`` line per rune among the mods instead.
    """
    mods = [str(m) for m in (item.get("modifiers") or [])]
    legacy_runes = [m.split(":", 1)[1].strip() for m in mods if m.startswith("Rune:")]
    runes = [str(r) for r in (item.get("runes") or []) if r] or [
        r for r in legacy_runes if r and r.lower() != "none"
    ]
    rune_mods = [str(m) for m in (item.get("rune_mods") or [])]
    left = collections.Counter(rune_mods)
    own: list[str] = []
    for mod in mods:
        if mod.startswith("Rune:"):
            continue
        if left[mod] > 0:
            left[mod] -= 1  # the same text can also be one of the item's own mods: drop one per rune mod
        else:
            own.append(mod)
    return own, runes, rune_mods


def _format_gear_line(item: dict[str, Any], mod_limit: int, rune_mod_limit: int) -> str:
    slot = item.get("slot_label") or item.get("slot") or "Slot"
    if item.get("node_id"):
        slot = f"{slot} (tree socket {item['node_id']})"
    name = str(item.get("name") or "Unknown")[:80]
    rarity = item.get("rarity") or ""
    own, runes, rune_mods = _split_item_mods(item)
    details = [str(st)[:120] for st in (item.get("stats") or [])[:3]]
    details.extend(m[:200] for m in own[:mod_limit])
    if len(own) > mod_limit:
        details.append(f"(+{len(own) - mod_limit} more mods)")
    if runes or rune_mods:
        rune_text = ", ".join(r[:60] for r in runes[:6]) if runes else "socketed"
        if rune_mods and rune_mod_limit:
            rune_text += " -> " + "; ".join(m[:200] for m in rune_mods[:rune_mod_limit])
        details.append(f"Runes: {rune_text}")
    elif item.get("sockets"):
        details.append(f"Rune sockets: {item.get('sockets')} (empty)")
    detail_str = (" | " + "; ".join(details)) if details else ""
    return f"- **{slot}**: {name}" + (f" ({rarity})" if rarity else "") + detail_str


@functools.lru_cache(maxsize=8)
def _parse_snapshot(path: str, mtime_ns: int, size: int) -> dict[str, Any] | None:
    """The first variant of a snapshotted PoB2 build, re-read with the current parser. Never mutate it."""
    from app.pob_parser import parse_pob_xml

    try:
        xml_text = Path(path).read_text(encoding="utf-8", errors="replace")
        return (parse_pob_xml(xml_text).get("variants") or [None])[0]
    except Exception as exc:  # noqa: BLE001 - the prompt is still built from the stored build
        logger.warning("PoB2 snapshot %s could not be re-read: %s", path, exc)
        return None


def _snapshot_path(path_value: Any) -> Path | None:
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


def _snapshot_variant(path_value: Any) -> dict[str, Any] | None:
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
    """Runes, gem levels, attribute choices and jewels for a build stored before the import read them.

    Read from the build's PoB2 XML snapshot for the prompt only; the stored build is not changed.
    A build imported since carries all of it and is returned as it is.
    """
    items = [it for it in (build.get("items") or []) if isinstance(it, dict)]
    skills = [sk for sk in (build.get("skills") or []) if isinstance(sk, dict)]
    if not build.get("pob_xml_path") or not (
        any("rune_mods" not in it for it in items) or any("level" not in sk for sk in skills)
    ):
        return build
    snap = _snapshot_variant(build.get("pob_xml_path"))
    if not snap:
        return build

    # The player's own spelling of an item name replaces PoB2's after an equip from the overlay
    local_names = build.get("local_item_names") if isinstance(build.get("local_item_names"), dict) else {}
    snap_items = {str(it.get("slot")): it for it in snap.get("items") or []}
    new_items: list[Any] = []
    for it in build.get("items") or []:
        fresh = snap_items.get(str(it.get("slot"))) if isinstance(it, dict) and "rune_mods" not in it else None
        if fresh:
            pob_name = (local_names.get(str(it.get("slot"))) or {}).get("pob_name")
            same = fresh.get("name") in (it.get("name"), pob_name) or (
                fresh.get("base_type") and fresh.get("base_type") == (it.get("base_type") or it.get("item_class"))
            )
            if same:
                it = {**it, **{k: fresh.get(k) for k in ("modifiers", "runes", "rune_mods", "sockets")}}
        new_items.append(it)

    snap_skills: dict[str, list[dict[str, Any]]] = {}
    for sk in snap.get("skills") or []:
        snap_skills.setdefault(str(sk.get("name")), []).append(sk)
    new_skills: list[Any] = []
    for sk in build.get("skills") or []:
        queue = snap_skills.get(str(sk.get("name"))) if isinstance(sk, dict) and "level" not in sk else None
        if queue:
            fresh = queue.pop(0)
            fresh_supports = {str(sub.get("name")): sub for sub in fresh.get("supports") or []}
            supports = [
                {**sub, **{k: fresh_supports[str(sub.get("name"))].get(k) for k in ("level", "quality")}}
                if isinstance(sub, dict) and str(sub.get("name")) in fresh_supports
                else sub
                for sub in sk.get("supports") or []
            ]
            sk = {**sk, "level": fresh.get("level"), "quality": fresh.get("quality"), "supports": supports}
        new_skills.append(sk)

    passives = build.get("passives") if isinstance(build.get("passives"), dict) else {}
    snap_passives = snap.get("passives") or {}
    if list(passives.get("selected_ids") or []) == list(snap_passives.get("selected_ids") or []):
        passives = {
            **passives,
            **{k: snap_passives.get(k) for k in ("attribute_overrides", "jewels") if k not in passives},
        }
    out = {**build, "items": new_items, "skills": new_skills, "passives": passives}
    if not build.get("swap_items"):
        out["swap_items"] = snap.get("swap_items") or []
    return out


# How much of the gear and the guide notes is written, from everything down to item names only:
# (own mods per item, rune mods per item, guide note characters). The first step that fits is used.
_BUILD_DETAIL_STEPS: tuple[tuple[int, int, int], ...] = (
    (10, 6, 1200),
    (10, 6, 400),
    (8, 6, 400),
    (6, 4, 0),
    (4, 3, 0),
    (2, 2, 0),
    (0, 0, 0),
)


def _format_pob_details(loaded_build: dict[str, Any]) -> str:
    """All further PoB2 data of a build that has its XML snapshot (see ``app.pob_details``)."""
    from app.pob_details import build_details

    path = _snapshot_path(loaded_build.get("pob_xml_path"))
    if path is None:
        return ""
    try:
        xml_text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return build_details(xml_text, loaded_build.get("pob_skill_details"), path.stem)


def _format_compact_build(loaded_build: dict[str, Any] | None, max_chars: int = 30000) -> str:
    """The loaded build as the chat model reads it.

    Over ``max_chars`` the guide notes and then the gear mod lists are shortened (each item says how
    many mods were left out). Skills and the passive tree are never cut: a model that sees half a
    tree answers as if the rest were not allocated. The rest of the PoB2 data follows on top of that.
    """
    if not loaded_build:
        return ""
    loaded_build = _fill_from_snapshot(_flatten_loaded_build(loaded_build))

    head: list[str] = ["## LOADED BUILD CONTEXT"]
    title = loaded_build.get("title") or "Loaded Build"
    variant = loaded_build.get("active_variant_title") or ""
    url = loaded_build.get("url") or ""
    tags = loaded_build.get("tags") or []

    header = f"**{title}**" + (f" ({variant})" if variant else "")
    head.append(header)
    if url:
        head.append(f"- **Source:** {url}")
    if tags:
        head.append("- **Tags:** " + ", ".join(str(t) for t in tags[:10]))

    head.extend(
        _format_pob_calculated_stats(
            loaded_build.get("pob_stats"),
            loaded_build.get("pob_config"),
        )
    )

    passives = loaded_build.get("passives") if isinstance(loaded_build.get("passives"), dict) else {}
    gear = [it for it in (loaded_build.get("items") or []) if isinstance(it, dict)][:18]
    gear += [it for it in (loaded_build.get("swap_items") or []) if isinstance(it, dict)][:4]
    gear += [it for it in (passives.get("jewels") or []) if isinstance(it, dict)][:12]
    protected = _format_skills(loaded_build.get("skills") or []) + _format_passive_tree(
        passives,
        class_name=loaded_build.get("class_name") or "",
        ascendancy=loaded_build.get("ascendancy") or "",
    )
    guide_notes = str(loaded_build.get("guide_notes") or "").strip()
    details = _format_pob_details(loaded_build)
    if "### Notes written in PoB2" in details:
        guide_notes = ""  # the same notes, there in full

    block = ""
    for mod_limit, rune_mod_limit, notes_limit in _BUILD_DETAIL_STEPS:
        lines = list(head)
        if gear:
            lines.append("\n### Gear")
            lines.extend(_format_gear_line(item, mod_limit, rune_mod_limit) for item in gear)
        lines.extend(protected)
        if guide_notes and notes_limit:
            cut = " ... [notes trimmed]" if len(guide_notes) > notes_limit else ""
            lines.append(f"\n### Guide Notes\n{guide_notes[:notes_limit]}{cut}")
        block = "\n".join(lines)
        if len(block) <= max_chars:
            break
    return f"{block}\n\n{details}" if details else block


def _compute_context_hash(
    character_memory: dict[str, Any] | None,
    loaded_build: dict[str, Any] | None,
    sources_mode: str,
) -> str:
    payload = {
        "sources_mode": sources_mode,
        "memory": _format_character_memory(character_memory),
        "build": _format_compact_build(loaded_build),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _format_recent_history(
    history: list[dict[str, str]],
    max_prior_turns: int = 6,
    max_turn_chars: int = 1200,
    max_total_chars: int = 6000,
) -> str:
    """Format prior conversation turns (excluding the latest user message) within a strict budget."""
    prior = history[:-1]
    if not prior:
        return ""

    selected: list[str] = []
    used_chars = 0
    for msg in reversed(prior[-max_prior_turns:]):
        role = "USER" if msg.get("role") == "user" else "ASSISTANT"
        content = str(msg.get("content") or "").strip()
        if len(content) > max_turn_chars:
            content = content[: max_turn_chars - 16].rstrip() + " ... [trimmed]"
        entry = f"[{role}]\n{content}"
        if used_chars + len(entry) > max_total_chars and selected:
            break
        selected.append(entry)
        used_chars += len(entry)

    selected.reverse()
    return "\n\n".join(selected)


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
    ``{"query": {...}, "sort": {"price": "asc"}}``. A link the model retyped tends to break that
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
        and payload["sort"] == {"price": "asc"}
    )


def _malformed_trade_urls(text: str) -> list[str]:
    """Trade links in an answer that cannot have come from the trade tool unchanged."""
    out: list[str] = []
    for url in _urls_in_text(text):
        if _is_trade_url(url) and not _trade_url_is_tool_shaped(url) and url not in out:
            out.append(url)
    return out


def _malformed_trade_link_note(count: int, turkish: bool) -> str:
    if turkish:
        return (
            "\n\n> **Not:** Yukarıdaki ticaret bağlantılarından "
            f"{count} tanesi ticaret aracının ürettiği biçimde değil (elle yazılmış ya da değiştirilmiş) "
            "ve yanlış bir arama açabilir. Diğer bağlantıyı kullan ya da bağlantıyı yeniden iste."
        )
    return (
        f"\n\n> **Note:** {count} trade link{'s' if count != 1 else ''} above "
        f"{'are' if count != 1 else 'is'} not in the form the trade tool produces (retyped or edited) "
        "and may open the wrong search. Use the other link, or ask for the link again."
    )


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


_TURKISH_CHARS_RE = re.compile(r"[çğışöüÇĞİŞÖÜ]")
_TURKISH_WORDS_RE = re.compile(
    r"\b(ne|bu|şu|nasıl|nasil|neden|niye|mı|mi|mu|mü|var|yok|bi|bir|diye|için|icin|ile|ve|ama|"
    r"hangi|nerde|nerede|kaç|kac|iyi|olur|yap|yapayım|seçeyim|lazım|lazim|bunu|şunu|oyun|build)\b",
    re.IGNORECASE,
)


def _looks_turkish(text: str) -> bool:
    text = text or ""
    if _TURKISH_CHARS_RE.search(text):
        return True
    # Distinct words: one repeated word proves nothing, and "build" is as much English as Turkish
    words = {w.lower() for w in _TURKISH_WORDS_RE.findall(text)} - {"build"}
    return len(words) >= 2


# Only Spanish-specific characters take the single-character fast path: áéíóú also appear in
# English loanwords ('café') and other languages, where the word list below is the safer route.
_SPANISH_CHARS_RE = re.compile(r"[ñ¿¡Ñ]")
_SPANISH_WORDS_RE = re.compile(
    r"\b(qu[eé]|c[oó]mo|cu[aá]l|d[oó]nde|gracias|hola|quiero|necesito|puedo|tengo|mejor|vida|"
    r"da[nñ]o|resistencia|objeto|ítem|arma|casco|botas|guantes|anillo|amuleto|cintur[oó]n|"
    r"gema|pasiva|ascendencia|da[nñ]ado|escudo|varita|arco|br[uú]jula)\b",
    re.IGNORECASE,
)


# CJK Unified Ideographs without Japanese Kana reliably indicates Chinese; Kana indicates Japanese.
_CJK_CHARS_RE = re.compile(r"[\u4e00-\u9fff]")
_KANA_CHARS_RE = re.compile(r"[\u3040-\u30ff]")
_PORTUGUESE_CHARS_RE = re.compile(r"[ãõÃÕ]")
_PORTUGUESE_WORDS_RE = re.compile(
    r"\b(ol[aá]|obrigado|obrigada|voc[eê]|quais|preciso|quero|posso|tenho|melhor|dano|"
    r"resist[eê]ncia|elmo|luvas|anel|cinto|evas[aã]o|esp[ií]rito|passiva|ascend[eê]ncia|"
    r"varinha|cajado|machado|equipamento|muito|mais|isso|esse|essa|minha|meu)\b",
    re.IGNORECASE,
)
_FRENCH_CHARS_RE = re.compile(r"[œŒ]")
_FRENCH_WORDS_RE = re.compile(
    r"\b(bonjour|salut|merci|comment|pourquoi|quel|quelle|quels|quelles|vous|avec|pour|dans|"
    r"sur|mais|tr[eè]s|mieux|meilleur|meilleure|objet|arme|casque|bottes|gants|bague|amulette|"
    r"ceinture|bouclier|vie|d[eé]g[aâ]ts|r[eé]sistance|gemme|passif|ascendance|armure|esquive|"
    r"b[aâ]ton|baguette)\b",
    re.IGNORECASE,
)


def _looks_japanese(text: str) -> bool:
    return bool(_KANA_CHARS_RE.search(text or ""))


def _looks_chinese(text: str) -> bool:
    text = text or ""
    return bool(_CJK_CHARS_RE.search(text)) and not bool(_KANA_CHARS_RE.search(text))


def _looks_portuguese(text: str) -> bool:
    text = text or ""
    if _PORTUGUESE_CHARS_RE.search(text):
        return True
    words = {w.lower() for w in _PORTUGUESE_WORDS_RE.findall(text)}
    return len(words) >= 2


def _looks_french(text: str) -> bool:
    text = text or ""
    if _FRENCH_CHARS_RE.search(text):
        return True
    words = {w.lower() for w in _FRENCH_WORDS_RE.findall(text)}
    return len(words) >= 2


def _looks_spanish(text: str) -> bool:
    text = text or ""
    if _SPANISH_CHARS_RE.search(text):
        return True
    # Distinct words: one repeated word proves nothing, and "build" is as much English as Spanish
    words = {w.lower() for w in _SPANISH_WORDS_RE.findall(text)}
    return len(words) >= 2


def _language_directive(latest_user_text: str) -> str:
    """Closing reminder placed after the user's message, where every CLI's model honours it."""
    if _looks_japanese(latest_user_text):
        return (
            "IMPORTANT: The user wrote in Japanese. Write your entire answer in Japanese. "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    if _looks_chinese(latest_user_text):
        return (
            "IMPORTANT: The user wrote in Chinese. Write your entire answer in Chinese "
            "(matching Traditional or Simplified Chinese as used by the user). "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    if _looks_portuguese(latest_user_text):
        return (
            "IMPORTANT: The user wrote in Portuguese. Write your entire answer in Portuguese. "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    if _looks_spanish(latest_user_text):
        return (
            "IMPORTANT: The user wrote in Spanish. Write your entire answer in Spanish. "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    if _looks_french(latest_user_text):
        return (
            "IMPORTANT: The user wrote in French. Write your entire answer in French. "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    if _looks_turkish(latest_user_text):
        return (
            "IMPORTANT: The user wrote in Turkish. Write your entire answer in Turkish. "
            "Keep official PoE 2 item, skill, ascendancy, passive node and league names in English."
        )
    return "Answer in the same language as the user's latest message."


def _build_system_prompt(sources_mode: str, _provider: str = "gemini") -> str:
    mobalytics_hint = (
        ", and especially `site:mobalytics.gg/poe-2/builds` since **+ Mobalytics** mode is ACTIVE (compare against Mobalytics meta builds!)"
        if sources_mode == "full"
        else " (do NOT search mobalytics.gg unless explicitly asked, since Wiki Only mode is active)"
    )
    return BASE_SYSTEM_PROMPT.format(
        no_working_notes=_NO_WORKING_NOTES,
        mobalytics_hint=mobalytics_hint,
    ).strip()


def _build_fresh_prompt(
    history: list[dict[str, str]],
    sources_mode: str,
    character_memory: dict[str, Any] | None = None,
    loaded_build: dict[str, Any] | None = None,
    precomputed_blocks: list[str] | None = None,
    provider: str = "agy",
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
    character_memory: dict[str, Any] | None = None,
    loaded_build: dict[str, Any] | None = None,
    precomputed_blocks: list[str] | None = None,
) -> str:
    """Build a lightweight follow-up prompt for a resumed CLI conversation.

    The full build goes along only when it changed, but PoB2's few stat lines go with every message:
    a CLI that summarizes a long conversation can lose single numbers.
    """
    parts: list[str] = []

    if context_changed:
        delta_sections: list[str] = []
        mem_block = _format_character_memory(character_memory)
        if mem_block:
            delta_sections.append(mem_block)
        build_block = _format_compact_build(loaded_build)
        if build_block:
            delta_sections.append(build_block)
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
    parts.append(_language_directive(latest_user_text))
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
    """Parse pasted items; a non-English one also gets its English text, so the model need not guess it.

    ``english_text`` comes from the game's own text table (or an AI translation the overlay already
    cached). Lines neither knows stay as copied and are listed in ``untranslated_lines``.
    """
    items: list[dict[str, Any]] = []
    for text, item in parse_poe2_items_with_text(raw_text):
        items.append(item)
        offline = translate_item_offline(text)
        if offline.get("source") == "english":
            continue
        english = offline["text"] if offline.get("ok") else english_text_for_metrics(text)
        if not english:
            continue
        apply_english_metrics(item, english)
        item["english_text"] = english
        if offline.get("note"):
            item["translation_note"] = offline["note"]
        missing = [line for line in offline.get("unknown") or [] if line in english]
        if missing:
            item["untranslated_lines"] = missing
    return items


_ENGLISH_ITEM_TEXT_NOTE = (
    "`english_text` is the same item in English, as the game words it. Take the base type and "
    "mods from it and treat them as confirmed: do not say the base could not be read from the user's "
    "client language. A rare item's random name can stay in that language; use it as is. "
    "Only `untranslated_lines` (if present) are not covered by it.\n"
)


def _extract_attached_pasted_items(
    attached_elements: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate Ctrl+C pasted item cards from dragged build elements and parse them deterministically."""
    pasted_parsed: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    for el in attached_elements or []:
        data = el.get("data") if isinstance(el, dict) else None
        if isinstance(data, dict) and data.get("source") == "pasted_item":
            raw_text = str(data.get("raw_text") or "").strip()
            if raw_text and is_poe_item_text(raw_text):
                pasted_parsed.extend(_parse_items_for_chat(raw_text))
            elif isinstance(data.get("parsed"), dict):
                pasted_parsed.append(data["parsed"])
        else:
            remaining.append(el)
    return pasted_parsed, remaining


def _pasted_item_texts(user_text: str, attached_elements: list[dict[str, Any]] | None) -> list[str]:
    """Raw text of every item pasted into the message or attached from the paste card."""
    raw_texts = [user_text] if is_poe_item_text(user_text) else []
    for el in attached_elements or []:
        data = el.get("data") if isinstance(el, dict) else None
        if isinstance(data, dict) and data.get("source") == "pasted_item":
            raw = str(data.get("raw_text") or "").strip()
            if raw and is_poe_item_text(raw):
                raw_texts.append(raw)
    return [text for raw in raw_texts for text, _ in parse_poe2_items_with_text(raw)]


def _item_rune_summary(item: dict[str, Any]) -> dict[str, Any] | None:
    runes = [str(r) for r in (item.get("runes") or []) if r]
    rune_mods = [str(m) for m in (item.get("rune_mods") or []) if m]
    sockets = int(item.get("sockets") or 0)
    filled = len(runes) if runes else len(rune_mods)
    total = max(sockets, filled)
    if total <= 0:
        return None
    out: dict[str, Any] = {"sockets": total, "empty_sockets": max(0, total - filled)}
    if runes:
        out["runes"] = runes
    if rune_mods:
        out["rune_mods"] = rune_mods
    return out


def _swap_for_prompt(comparison: dict[str, Any]) -> dict[str, Any]:
    """What the model needs of a comparison: the pasted item itself is already in the parser block."""
    candidate = comparison.get("candidate") or {}
    equipped = comparison.get("equipped") or {}
    keep = ("verdict", "summary", "deltas", "resistance_impact", "warnings", "character_unavailable", "character_pending")
    out: dict[str, Any] = {
        "item": candidate.get("name") or candidate.get("base_type"),
        "slot": comparison.get("matched_slot_label"),
        "replaces": equipped.get("name") or equipped.get("base_type"),
        **{k: comparison[k] for k in keep if comparison.get(k)},
    }
    cand_runes = _item_rune_summary(candidate)
    if cand_runes:
        out["candidate_runes"] = cand_runes
    eq_runes = _item_rune_summary(equipped)
    if eq_runes:
        out["equipped_runes"] = eq_runes
    return out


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


_CHARACTER_RESULT_NOTE = (
    "`deltas.character` is the final result: the user's own PoB2 equipped the item and recalculated the "
    "whole character (skills, supports, passives, global mods). Quote its before/after numbers as the "
    "answer. Never say a PoB2 result is missing or still has to be confirmed when it is present. "
    "Mods in its `unsupported` list are not in those numbers.\n"
)


def _format_swap_block(results: list[dict[str, Any]]) -> str:
    return (
        "### PASTED ITEM SWAPPED INTO THE BUILD (deterministic, calculated just now)\n"
        "Each entry puts the pasted item in `slot` in place of `replaces`. "
        + _CHARACTER_RESULT_NOTE
        + "`deltas.dps` is only the two weapons' tooltip DPS. Where `character_unavailable` is present, "
        "PoB2's result is missing for the reason it gives: say that reason in one sentence. With "
        "`character_pending` the item is still being translated: say the card updates itself when PoB2 is done. "
        "The user sees these numbers on a card above your answer, with an Equipped button, so give the verdict "
        "and the reasons instead of repeating every number.\n"
        "```json\n"
        + json.dumps(results, indent=2, ensure_ascii=False)
        + "\n```"
    )


def _format_overlay_compare_block(compares: list[dict[str, Any]]) -> str:
    """Prompt block for items the user Ctrl+C'd in game and compared against their equipped gear."""
    payload = []
    for el in compares:
        data = dict(el.get("data") or {})
        data.pop("source", None)
        payload.append(data)
    if all((data.get("deltas") or {}).get("character") for data in payload):
        return (
            "### IN-GAME ITEM SWAP COMPARISON (deterministic)\n"
            "The user copied `candidate` in game and wants to know whether to swap it in for `equipped`. "
            + _CHARACTER_RESULT_NOTE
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


def _format_equip_tool_block(session_id: str, api_base_url: str | None) -> str:
    """Prompt block for the one tool that changes the session build (see /api/overlay/equip-last-compared)."""
    command = f"{_python_for_shell()} scripts/poe2_tool.py equip-compared --session {session_id}"
    if api_base_url:
        command += f" --api {api_base_url}"
    return (
        "### \"I EQUIPPED IT\" TOOL (updates the session build)\n"
        "The user compares items on the in-game overlay or by pasting them into this chat. When, and ONLY when, the user's latest message "
        "plainly states that they have already equipped that compared item in game (for example \"I equipped "
        "it\", \"equipped\", \"taktım\", \"giydim\", \"kuşandım\"), run exactly:\n"
        f"`{command}`\n"
        "- If the message already names the slot (\"in the left ring slot\", \"sağ yüzüğe taktım\"), add "
        "`--slot left` or `--slot right` to that command right away.\n"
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
        "run it again with `--slot left` or `--slot right`.\n"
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
) -> AsyncGenerator[dict[str, Any], None]:
    """Answer one chat turn, saving the reply with the thinking steps shown above it."""
    # Filled as the events pass, so the reply saved at the end carries every step shown so far
    statuses: list[str] = []
    # aclosing: an aborted turn closes the inner one at once, so its cleanup (temp images) runs
    async with contextlib.aclosing(
        _answer_chat_turn(
            history, mode, sources_mode, session_id, attached_elements, loaded_build,
            images, api_base_url, compare_items, game_state, statuses=statuses,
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
    item_texts = _pasted_item_texts(latest_user_text, attached_elements) if loaded_build and compare_items else []
    if item_texts:
        yield {"type": "status", "tool": "pob2", "label": "Equipping the item in your PoB2 build..."}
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
            )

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
            "Explain specifically WHY each selected item/skill/node is in this build, "
            "what synergies it has with the build's skills/passives, and what budget or endgame alternatives exist.\n"
            "```json\n"
            + json.dumps(other_attached_elements, indent=2, ensure_ascii=False)[:4500]
            + "\n```"
        )

    equip_tool_offered = bool(active_session) and _equip_tool_wanted(session_id, latest_user_text)
    build_marker_before = None
    if equip_tool_offered and session_id:
        precomputed_blocks.append(_format_equip_tool_block(session_id, api_base_url))
        build_marker_before = _session_build_marker(session_id)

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
            note = _malformed_trade_link_note(len(bad_trade_urls), _looks_turkish(latest_user_text))
            collected_tokens.append(note)
            yield {"type": "token", "text": note}
        sources.extend(_extract_urls_from_text(full_resp_text or "".join(collected_tokens)))
    finally:
        _cleanup_temp_images(upload_dir)

    sources = _dedupe_sources(sources)
    final_answer = "".join(collected_tokens).strip()
    if session_id and active_session and final_answer:
        session_store.append_message(
            session_id,
            "assistant",
            final_answer,
            sources=sources,
            comparisons=_cards_to_store(comparison_cards),
            statuses=statuses,
        )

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
