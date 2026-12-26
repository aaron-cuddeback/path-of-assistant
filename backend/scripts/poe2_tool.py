"""Deterministic PoE 2 CLI tools exposed to Gemini 4 Neon via agy CLI.

Usage (from backend/):
  python scripts/poe2_tool.py wiki-search "<query>"
  python scripts/poe2_tool.py wiki-page "<exact title>"
  python scripts/poe2_tool.py items [--name ...] [--item-class ...] [--rarity ...] [--stat ...]
  python scripts/poe2_tool.py skills [--name ...] [--weapon ...] [--stat ...]
  python scripts/poe2_tool.py gems [--name ...] [--for-skill "<skill>"] [--query "<words>"] [--type all|skill|support]
      Every gem with its effect text from the installed Path of Building 2. --for-skill lists the supports that fit.
  python scripts/poe2_tool.py support-gems --id <build id> [--skill "<skill>"] [--max-tier 1-5]
      Which supports raise a skill's damage: each one that fits is put into the skill in Path of Building 2.
      Without --skill the three skills with the most damage. --max-tier is the level of the uncut support gem.
  python scripts/poe2_tool.py runes --id <build id> [--slot "Weapon 1"] [--try "Weapon 1=<rune>, <rune>" ...]
      Runes measured in Path of Building 2 without socketing them: the best ones for each equipped item, or with --try
      the build with exactly those runes (name the rune of every socket of that item; None = empty).
  python scripts/poe2_tool.py pob-build --id <build id> [--section Items|Skills|Tree|Config|Build|...]
      The raw PoB2 file of a loaded build; without --section the list of its parts.
  python scripts/poe2_tool.py tree-search [--query ...] [--type all|keystone|notable|ascendancy|small] [--class ...] [--ascendancy ...]
  python scripts/poe2_tool.py tree-path (--allocated "id,id,..." | --start <ClassOrNode>) --targets <Node1> [Node2 ...] [--class ...] [--ascendancy ...]
      --allocated takes the character's allocated node ids: the cost is then the NEW points from that tree
      (`new_points`) and `path` lists the new nodes in the order to take them. --start plans from a class start.
  python scripts/poe2_tool.py tree-nearby (--allocated "id,id,..." | --anchor <ClassOrNode>) [--max-distance 8] [--filter ...] [--class ...] [--ascendancy ...]
      With --allocated: Keystones / Notables not yet allocated, by new points needed from the allocated tree.
  python scripts/poe2_tool.py passive-respec (--session <session id> [--api ...] | --build <build id>)
                                         [--goal no_loss|dps|ehp] [--points 1-15] [--mode next|respec] [--weapon-set 0-3]
      Which passives to take next (--mode next: N new points) or to swap (respec: refund up to N and spend them again),
      measured with the installed Path of Building 2. --session asks the running app and shows it on the passive tree.
  python scripts/poe2_tool.py trade-link [--category ...] [--rarity ...] [--name ...] [--stat "+80 to maximum Life" ...]
                                         [--min-pdps N] [--max-pdps N] [--min-matches N] [--max-level N] [--max-price N --currency exalted] [--league ...]
      --stat takes exact mod text; a type prefix picks the mod source: "pseudo:+60 total maximum Life",
      "implicit:+30 to maximum Life", "rune:+12% to Fire Resistance" (also fractured, crafted, enchant, desecrated, sanctum, skill).
      Text that could mean several trade stats is left out of the link and listed in `stat_candidates`: run it again
      with the exact text of the candidate that is meant.
  python scripts/poe2_tool.py trade-link --id <build id> --slot "Ring 1" [any filter above]
      PoB2-weighted: the installed Path of Building 2 weighs every mod by how much it improves that build and the
      search ranks items by the sum. `link_type` is "pob2_weighted", or "mod_filters" when PoB2 could not do it
      (`weighted_unavailable` says why) and the link holds only the filters given here.
  python scripts/poe2_tool.py trade-price <same filters as trade-link>   (live price check; refuses near the API rate limit)
  python scripts/poe2_tool.py equip-compared --session <session id> [--slot left|right] [--api http://127.0.0.1:8765]

trade-price is opt-in and off by default: it uses the trade site's undocumented API (api/trade2), which
Grinding Gear Games has not approved. Set TRADE_PRICE_CHECK_ENABLED=true in backend/.env (or the
environment) to turn it on; until then it sends nothing and prints `error: price_check_disabled`.

equip-compared is the only command that changes anything: it asks the running Path of Assistant server
to put the item of the last overlay comparison into that session's build (the user said they equipped
it). It needs the server running and refuses (`ok: false` + `message`) when there is no recent
comparison for that session. It never writes to PoB2's own files.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.passive_tree import get_passive_tree
from app.pob_details import build_section
from app.pob_engine import pob_engine
from app.pob_gems import search_gems
from app.passive_respec import GOALS, MAX_POINTS, MODES
from app.tools.equip_compared import equip_last_compared
from app.tools.passive_respec_tool import respec_for_build, respec_for_session, stored_build_xml
from app.rune_advice import rune_advice, try_runes
from app.support_advice import MAX_TIER, support_advice
from app.tools.trade import EQUIPMENT_FILTERS, STAT_TYPE_ALIASES, STAT_TYPES, build_trade_search_link
from app.tools.trade_price import price_check
from app.tools.wiki import (
    get_poe2_wiki_page,
    query_poe2_items,
    query_poe2_skills,
    search_poe2_wiki,
)
from app.weighted_trade import build_trade_link


def split_stat_type(raw: str) -> dict[str, str] | str:
    """'pseudo:+60 total maximum Life' -> {"text": ..., "type": "pseudo"}; plain mod text is returned as is.

    Only a known stat type counts as a prefix, so 'Grants Skill: Level 10 Spark' stays one mod line.
    """
    prefix, sep, rest = raw.partition(":")
    key = prefix.strip().lower()
    if sep and rest.strip() and (key in STAT_TYPES or key in STAT_TYPE_ALIASES):
        return {"text": rest.strip(), "type": key}
    return raw


def split_node_ids(raw: str | None) -> list[str]:
    """'1, 2;3' -> ['1', '2', '3']: node ids as the build context lists them."""
    return [part for part in re.split(r"[,;\s]+", raw or "") if part]


def main() -> None:
    parser = argparse.ArgumentParser(description="PoE 2 deterministic data & graph tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ws = sub.add_parser("wiki-search")
    p_ws.add_argument("query")
    p_ws.add_argument("--limit", type=int, default=5)

    p_wp = sub.add_parser("wiki-page")
    p_wp.add_argument("title")

    p_it = sub.add_parser("items")
    p_it.add_argument("--name", default=None)
    p_it.add_argument("--item-class", default=None)
    p_it.add_argument("--rarity", default=None)
    p_it.add_argument("--stat", default=None)
    p_it.add_argument("--limit", type=int, default=8)

    p_sk = sub.add_parser("skills")
    p_sk.add_argument("--name", default=None)
    p_sk.add_argument("--weapon", default=None)
    p_sk.add_argument("--stat", default=None)
    p_sk.add_argument("--limit", type=int, default=8)

    p_gm = sub.add_parser("gems", help="Skill and support gems from the installed Path of Building 2")
    p_gm.add_argument("--name", default=None)
    p_gm.add_argument("--for-skill", default=None, help="Only the supports that fit this skill (a gem, or a skill from a weapon, item or the passive tree)")
    p_gm.add_argument("--query", default=None, help="Words that must all be in the gem's text")
    p_gm.add_argument("--type", default="all", choices=["all", "skill", "support"])
    p_gm.add_argument("--limit", type=int, default=40)

    p_su = sub.add_parser("support-gems", help="Support gem swaps for a loaded build, measured with the installed PoB2")
    p_su.add_argument("--id", required=True)
    p_su.add_argument("--skill", default=None, help="One skill of the build; without it the three with the most damage")
    p_su.add_argument("--max-tier", type=int, default=None, choices=range(1, MAX_TIER + 1), help="Level of the uncut support gem")

    p_ru = sub.add_parser("runes", help="Runes for a loaded build, measured with the installed PoB2")
    p_ru.add_argument("--id", required=True)
    p_ru.add_argument("--slot", default=None, help="One PoB2 slot, e.g. 'Weapon 1' or 'Body Armour'")
    p_ru.add_argument("--try", dest="tries", action="append", default=[], help='"<slot>=<rune>, <rune>", once per item')

    p_pb = sub.add_parser("pob-build", help="The raw PoB2 file of a loaded build, part by part")
    p_pb.add_argument("--id", required=True)
    p_pb.add_argument("--section", default=None)

    p_ts = sub.add_parser("tree-search")
    p_ts.add_argument("--query", default=None)
    p_ts.add_argument("--type", default="all", choices=["all", "keystone", "notable", "ascendancy", "small"])
    p_ts.add_argument("--class-origin", dest="class_origin", default=None)
    p_ts.add_argument("--ascendancy", default=None)
    p_ts.add_argument("--limit", type=int, default=12)

    p_tp = sub.add_parser("tree-path")
    p_tp.add_argument("--start", default=None, help="Class, ascendancy or node to plan from (a fresh character)")
    p_tp.add_argument(
        "--allocated",
        default=None,
        help="The character's allocated node ids, comma separated: plan from that tree instead of --start",
    )
    p_tp.add_argument("--targets", nargs="+", required=True)
    p_tp.add_argument("--class", dest="class_name", default=None, help="Character class for class-specific passives")
    p_tp.add_argument("--ascendancy", default=None, help="Character ascendancy for ascendancy-specific passives")

    p_tn = sub.add_parser("tree-nearby")
    p_tn.add_argument("--anchor", default=None)
    p_tn.add_argument(
        "--allocated",
        default=None,
        help="The character's allocated node ids, comma separated: list what is NOT allocated, nearest first",
    )
    p_tn.add_argument("--max-distance", type=int, default=8)
    p_tn.add_argument("--filter", dest="stat_filter", default=None)
    p_tn.add_argument("--limit", type=int, default=12)
    p_tn.add_argument("--class", dest="class_name", default=None, help="Character class for class-specific passives")
    p_tn.add_argument("--ascendancy", default=None, help="Character ascendancy for ascendancy-specific passives")

    p_pr = sub.add_parser("passive-respec", help="Next passive points or a respec, measured with the installed PoB2")
    p_source = p_pr.add_mutually_exclusive_group(required=True)
    p_source.add_argument("--session", default=None, help="Session id of the chat: calculated by the running app")
    p_source.add_argument("--build", default=None, help="PoB2 build id (40 characters): calculated here")
    p_pr.add_argument("--goal", default="no_loss", choices=GOALS, help="no_loss: neither DPS nor EHP may fall")
    p_pr.add_argument("--points", type=int, default=5, choices=range(1, MAX_POINTS + 1), metavar=f"1-{MAX_POINTS}")
    p_pr.add_argument("--mode", default="respec", choices=MODES, help="next: spend new points; respec: refund and spend again")
    p_pr.add_argument("--weapon-set", type=int, default=None, choices=range(4), help="0: shared passives only, 1-3: that set only")
    p_pr.add_argument("--api", default=None, help="Path of Assistant server address (default http://127.0.0.1:8765)")

    p_tr = sub.add_parser("trade-link", help="Build a pathofexile.com/trade2 search URL with filters applied")
    p_tp = sub.add_parser("trade-price", help="Live price check (opt-in: TRADE_PRICE_CHECK_ENABLED=true; uses the trade site's undocumented API, "
        "not approved by GGG): cheapest listing + median asking price for the same filters",
    )
    for p_trade in (p_tr, p_tp):
        p_trade.add_argument("--league", default=None, help="Trade league (default: current softcore league)")
        p_trade.add_argument("--category", default=None, help="e.g. 'Two-Handed Sword', 'ring', 'boots', 'weapon.onesword'")
        p_trade.add_argument("--rarity", default=None, choices=["normal", "magic", "rare", "unique", "nonunique"])
        p_trade.add_argument("--name", dest="item_name", default=None, help="Unique name or base type, e.g. 'Greentusk'")
        p_trade.add_argument("--base", dest="base_type", default=None, help="Base type, e.g. 'Runeforged Arced Blade'")
        p_trade.add_argument(
            "--stat",
            dest="stats",
            action="append",
            default=[],
            help="Exact mod text; its number becomes the minimum (e.g. '+80 to maximum Life'). Repeatable. "
            "Prefix with a stat type to pick the mod source: 'pseudo:+60 total maximum Life', "
            "'implicit:+30 to maximum Life', 'rune:+12%% to Fire Resistance' (also fractured, crafted, enchant, "
            "desecrated, sanctum, skill). Text that could mean several stats is left out and listed in "
            "`stat_candidates`; repeat it with the exact text of one candidate.",
        )
        for key in EQUIPMENT_FILTERS:
            p_trade.add_argument(f"--min-{key.replace('_', '-')}", dest=f"min_{key}", type=float, default=None)
            p_trade.add_argument(f"--max-{key.replace('_', '-')}", dest=f"max_{key}", type=float, default=None)
        p_trade.add_argument("--max-level", type=int, default=None, help="Max required character level")
        p_trade.add_argument("--min-item-level", type=int, default=None)
        p_trade.add_argument("--corrupted", choices=["yes", "no"], default=None)
        p_trade.add_argument("--min-matches", type=int, default=None, help="At least N of the --stat mods instead of all")
        p_trade.add_argument("--max-price", type=float, default=None)
        p_trade.add_argument("--currency", dest="price_currency", default=None, help="exalted (default), divine, chaos...")
        p_trade.add_argument(
            "--status", default=None, choices=["available", "securable", "onlineleague", "online", "any"],
            help="securable = instant buyout only; available (default) = buyout + in person",
        )

    p_tr.add_argument("--id", dest="build_id", default=None, help="PoB2 build id: weigh the mods of --slot for this build")
    p_tr.add_argument("--slot", default=None, help="PoB2 slot to improve, e.g. 'Ring 1', 'Weapon 2', 'Boots' (with --id)")

    p_eq = sub.add_parser(
        "equip-compared",
        help="The user equipped the item of the last overlay comparison: update that session's build",
    )
    p_eq.add_argument("--session", required=True, help="Session id of the chat")
    p_eq.add_argument("--slot", default=None, help="Only when the item fits two slots: left / right (ring)")
    p_eq.add_argument("--api", default=None, help="Path of Assistant server address (default http://127.0.0.1:8765)")

    args = parser.parse_args()

    if args.cmd == "wiki-search":
        out = asyncio.run(search_poe2_wiki(args.query, limit=args.limit))
    elif args.cmd == "wiki-page":
        out = asyncio.run(get_poe2_wiki_page(args.title))
    elif args.cmd == "items":
        out = asyncio.run(
            query_poe2_items(
                name=args.name,
                item_class=args.item_class,
                rarity=args.rarity,
                stat_contains=args.stat,
                limit=args.limit,
            )
        )
    elif args.cmd == "skills":
        out = asyncio.run(
            query_poe2_skills(
                name=args.name,
                item_class_restriction=args.weapon,
                stat_contains=args.stat,
                limit=args.limit,
            )
        )
    elif args.cmd == "gems":
        try:
            out = search_gems(args.name, args.for_skill, args.query, args.type, max(1, args.limit))
        finally:
            pob_engine.shutdown()
    elif args.cmd == "support-gems":
        out = stored_build_xml(args.id)
        if isinstance(out, str):
            try:
                out = support_advice(out, pob_engine, args.skill, args.max_tier)
            finally:
                pob_engine.shutdown()
    elif args.cmd == "runes":
        out = stored_build_xml(args.id)
        if isinstance(out, str):
            try:
                out = try_runes(out, pob_engine, args.tries) if args.tries else rune_advice(out, pob_engine, args.slot)
            finally:
                pob_engine.shutdown()
    elif args.cmd == "pob-build":
        out = build_section(args.id, args.section)
    elif args.cmd == "tree-search":
        tree = get_passive_tree()
        if args.class_origin and args.class_origin.strip() and not tree.resolve_start_id(args.class_origin)[0]:
            # It used to be ignored silently, and the results then carried no distances.
            classes = ", ".join(sorted(name.title() for name in tree.class_start_ids))
            out = {
                "error": (
                    f"Unknown class origin '{args.class_origin}'. Use a class ({classes}), an ascendancy "
                    "or an exact main-tree node name."
                )
            }
        else:
            out = tree.search_nodes(
                query=args.query,
                node_type=args.type,
                class_origin=args.class_origin,
                ascendancy=args.ascendancy,
                limit=args.limit,
            )
    elif args.cmd == "tree-path":
        allocated = split_node_ids(args.allocated)
        if allocated:
            out = get_passive_tree().plan_from_allocated(
                allocated, args.targets, class_name=args.class_name, ascendancy=args.ascendancy
            )
        elif args.start:
            out = get_passive_tree().for_character(args.class_name or "", args.ascendancy or "").plan_path(
                start=args.start, targets=args.targets
            )
        else:
            out = {"error": "Give --allocated \"id,id,...\" (the character's allocated node ids) or --start <Class>."}
    elif args.cmd == "tree-nearby":
        allocated = split_node_ids(args.allocated)
        if allocated:
            out = get_passive_tree().find_nearby_unallocated(
                allocated,
                max_distance=args.max_distance,
                stat_filter=args.stat_filter,
                limit=args.limit,
                class_name=args.class_name,
                ascendancy=args.ascendancy,
            )
        elif args.anchor:
            out = get_passive_tree().for_character(args.class_name or "", args.ascendancy or "").find_nearby_notables(
                anchor=args.anchor,
                max_distance=args.max_distance,
                stat_filter=args.stat_filter,
                limit=args.limit,
            )
        else:
            out = {"error": "Give --allocated \"id,id,...\" (the character's allocated node ids) or --anchor <Class>."}
    elif args.cmd in ("trade-link", "trade-price"):
        spec = {
            k: (int(v) if isinstance(v, float) and v.is_integer() else v)
            for k, v in vars(args).items()
            if k not in ("cmd", "build_id", "slot") and v is not None and v != []
        }
        if args.corrupted:
            spec["corrupted"] = args.corrupted == "yes"
        stats = [split_stat_type(raw) for raw in args.stats]
        if stats:
            spec["stats"] = stats
        if args.cmd == "trade-price":
            out = asyncio.run(price_check(spec))
        elif args.build_id and args.slot:
            try:
                out = asyncio.run(build_trade_link(args.build_id, args.slot, spec, build_trade_search_link))
            finally:
                pob_engine.shutdown()
        elif args.build_id or args.slot:
            out = {"error": "A PoB2-weighted link needs both --id <PoB2 build id> and --slot <PoB2 slot>."}
        else:
            out = asyncio.run(build_trade_search_link(spec))
    elif args.cmd == "passive-respec":
        options = {"goal": args.goal, "points": args.points, "mode": args.mode, "weapon_set": args.weapon_set}
        out = (
            respec_for_session(args.session, options, args.api) if args.session else respec_for_build(args.build or "", options)
        )
    elif args.cmd == "equip-compared":
        out = equip_last_compared(args.session, slot=args.slot, api_base=args.api)
    else:
        out = {"error": "Unknown command"}

    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
