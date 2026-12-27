"""Path of Assistant (PoE 2 Oracle) — Model Context Protocol (MCP) Server.

Exposes the deterministic Path of Exile 2 backend tools over MCP stdio so any
MCP-compatible client (Antigravity, Claude Desktop, Claude Code, Cursor, Codex,
OpenCode, etc.) can call them directly without running FastAPI or
the Next.js frontend.

Note: MCP mode exposes all deterministic data, calculation, and build-import
tools, but does NOT include the browser-based interactive UI (Passive Tree
Canvas, Equipment Paperdoll, Skills Grid, Mobalytics visual panel, drag-to-chat,
or Build Environments UI). See `mcp-setup.md` for details.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, overload

import httpx
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.item_parser import parse_poe2_items
from app.mobalytics_parser import MobalyticsBlockedError, fetch_and_parse_mobalytics_build
from app.passive_respec import MAX_POINTS
from app.passive_tree import get_passive_tree
from app.pob_details import build_section
from app.pob_engine import pob_engine
from app.pob_gems import search_gems
from app.pob_parser import (
    find_local_pob2_builds,
    import_local_pob2_xml,
    import_pob2_build,
)
from app.tools.equip_compared import equip_last_compared
from app.tools.passive_respec_tool import respec_for_build, respec_for_session
from app.tools.trade import EQUIPMENT_FILTERS, build_trade_search_link
from app.tools.trade_price import price_check
from app.tools.wiki import (
    get_poe2_wiki_page,
    query_poe2_items,
    query_poe2_skills,
    search_poe2_wiki,
)
from app.weighted_trade import build_trade_link

try:
    from mcp.server import mcpserver as _mcpserver_mod

    _create_mcp_server = _mcpserver_mod.MCPServer
except ModuleNotFoundError:
    from mcp.server import fastmcp as _fastmcp_mod

    _create_mcp_server = _fastmcp_mod.FastMCP

BACKEND_DIR = Path(__file__).resolve().parent

# Log strictly to stderr so stdout stays clean for MCP JSON-RPC frames.
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

_TOOL_RECOVERABLE_ERRORS = (
    ValueError,
    TypeError,
    LookupError,
    ArithmeticError,
    AttributeError,
    RuntimeError,
    OSError,
    httpx.HTTPError,
    MobalyticsBlockedError,
)

_OFFLINE_READONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

_NETWORK_READONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

# Changes the app's own session build (undoable there), so clients should ask before running it.
_LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=False,
)


_FAILURE_CODES: tuple[tuple[type[BaseException] | tuple[type[BaseException], ...], str], ...] = (
    (ValueError, "invalid_input"),
    (MobalyticsBlockedError, "upstream_blocked"),
    (httpx.HTTPStatusError, "upstream_http_error"),
    ((httpx.HTTPError, OSError), "network_error"),
)


def _failure_code(exc: Exception) -> str:
    for exc_type, code in _FAILURE_CODES:
        if isinstance(exc, exc_type):
            return code
    return "tool_failed"


def _failure(tool: str, exc: Exception) -> dict[str, object]:
    """A failed tool call as a result the client can read: MCP clients show only a bare
    'Error executing tool ...' for a raised exception, without its reason."""
    code = _failure_code(exc)
    reason = str(exc).strip() or type(exc).__name__
    logging.getLogger(__name__).warning("%s failed: %s", tool, reason)
    out: dict[str, object] = {"error": code, "message": reason, "tool": tool}
    if isinstance(exc, httpx.HTTPStatusError):
        out["status"] = exc.response.status_code
    return out


@overload
def _reports_errors[**P](fn: Callable[P, Awaitable[dict[str, object]]]) -> Callable[P, Awaitable[dict[str, object]]]: ...


@overload
def _reports_errors[**P](fn: Callable[P, dict[str, object]]) -> Callable[P, dict[str, object]]: ...


def _reports_errors[**P](
    fn: Callable[P, Awaitable[dict[str, object]]] | Callable[P, dict[str, object]],
) -> Callable[P, Awaitable[dict[str, object]]] | Callable[P, dict[str, object]]:
    """Return `{error, message, tool}` instead of raising, for every tool alike.

    `error` is `invalid_input` (the tool rejected an argument; `message` says why),
    `upstream_blocked` (the site refused automated requests), `upstream_http_error`
    (+ `status`), `network_error` or `tool_failed`.
    """
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def run_async(*args: P.args, **kwargs: P.kwargs) -> dict[str, object]:
            try:
                return await fn(*args, **kwargs)
            except _TOOL_RECOVERABLE_ERRORS as exc:
                return _failure(fn.__name__, exc)

        return run_async

    @functools.wraps(fn)
    def run(*args: P.args, **kwargs: P.kwargs) -> dict[str, object]:
        try:
            res = fn(*args, **kwargs)
            return res if isinstance(res, dict) else {"result": res}
        except _TOOL_RECOVERABLE_ERRORS as exc:
            return _failure(fn.__name__, exc)

    return run


def _build_id(build: str) -> str:
    """The id of a stored build from the `pob_xml_path` of an import result, or the id itself."""
    return PurePosixPath(build.strip().replace("\\", "/")).stem


def _unknown_class_origin(class_origin: str | None) -> dict[str, object] | None:
    """An error for a `class_origin` that names nothing on the tree (it used to be ignored silently)."""
    if not class_origin or not class_origin.strip():
        return None
    tree = get_passive_tree()
    if tree.resolve_start_id(class_origin)[0]:
        return None
    classes = ", ".join(sorted(name.title() for name in tree.class_start_ids))
    return {
        "error": (
            f"Unknown class origin '{class_origin}'. Use a class ({classes}), an ascendancy "
            "or an exact main-tree node name."
        )
    }


mcp = _create_mcp_server(
    "poe2-oracle",
    instructions=(
        "Deterministic Path of Exile 2 (PoE 2) build and mechanics server. Every tool is read-only except "
        "`poe2_equip_compared`. Tool groups: "
        "(1) Offline v1.0 Passive Skill Tree: `poe2_tree_search` (discover nodes/ascendancies), "
        "`poe2_tree_nearby` (explore clusters within N hops), `poe2_tree_path` (exact BFS route cost and summed stats). "
        "(2) Live poe2wiki.net API (12h cache): `poe2_query_items` and `poe2_query_skills` (structured Cargo queries), "
        "`poe2_wiki_search` (full-text mechanics/articles), `poe2_wiki_page` (full Markdown for an exact title). "
        "(3) Gear & Build Parsers: `poe2_parse_items` (Ctrl+C clipboard DPS/resistances), "
        "`poe2_import_pob` (PoB2 share codes or pobb.in/pastebin URLs), "
        "`poe2_list_local_pob_builds` + `poe2_import_local_pob` (local desktop PoB2 XMLs, local stdio only), "
        "`poe2_pob_build_section` (raw PoB2 XML of an imported build, part by part), "
        "`poe2_search_gems` (every skill and support gem, and the supports that fit a skill, from the installed PoB2) "
        "and `poe2_parse_mobalytics` (mobalytics.gg PoE 2 build guides). "
        "(4) Trade: `poe2_trade_search_link` builds a pathofexile.com/trade2 search URL with filters applied "
        "(resolves mod text to official trade stat IDs); `poe2_trade_price` runs that search live and returns the "
        "cheapest listing + median asking price. The price check is opt-in and off by default "
        "(TRADE_PRICE_CHECK_ENABLED=true turns it on): it uses the trade site's undocumented API, which Grinding "
        "Gear Games has not approved. While off it returns `error: price_check_disabled`; relay its `message`. "
        "It refuses with 'try again in N' instead of nearing GGG's rate limit. "
        "(5) Running Path of Assistant app: `poe2_equip_compared` puts the item of the last overlay comparison into the "
        "app's session build, only after the user said they equipped it."
    ),
)


@mcp.tool(
    title="Search PoE 2 Passive Skill Tree",
    description=(
        "Search the offline PoE 2 v1.0 Passive Skill Tree by name, stat text, tier, class origin, or ascendancy.\n"
        "Use when: discovering exact passive node names, inspecting Ascendancy nodes, or ranking candidates by point distance from a class start. "
        "Use `poe2_tree_path` for multi-node routing cost or `poe2_tree_nearby` for nodes within N hops of an anchor.\n"
        "Behavior: Read-only, offline, deterministic. Returns `tree_version`, `total_matches`, and `results` "
        "(`id`, `name`, `type`, `stats`, optional `points_from_start`/`ascendancy`). Pass main-tree `results[].name` to `poe2_tree_path`."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
def poe2_tree_search(
    query: Annotated[
        str | None,
        Field(
            description=(
                "Case-insensitive keywords matched against node names and stats (all 2+ char tokens must match; "
                "e.g. 'Chaos Inoculation', 'maximum energy shield', 'attack speed'). Omit to list top nodes matching other filters."
            )
        ),
    ] = None,
    node_type: Annotated[
        Literal["all", "keystone", "notable", "ascendancy", "small"],
        Field(
            description=(
                "Passive tier filter. Default 'all' searches main-tree nodes and major ascendancies while excluding "
                "small ascendancy travel nodes. Ignored when `ascendancy` is provided."
            )
        ),
    ] = "all",
    class_origin: Annotated[
        str | None,
        Field(
            description=(
                "Optional starting class, ascendancy, or main-tree node name used to compute `points_from_start` "
                "and sort ties by distance. Valid classes: Witch, Sorceress, Ranger, Huntress, Monk, Mercenary, "
                "Warrior, Marauder, Duelist, Shadow, Templar, Druid. A name that matches nothing returns `error`."
            )
        ),
    ] = None,
    ascendancy: Annotated[
        str | None,
        Field(
            description=(
                "Optional case-insensitive ascendancy substring filter (e.g. 'Deadeye', 'Stormweaver', 'Invoker', "
                "'Infernalist', 'Titan', 'Chronomancer'). Restricts results to matching ascendancy nodes."
            )
        ),
    ] = None,
    limit: Annotated[
        int,
        Field(
            ge=1,
            le=25,
            description="Maximum number of matching nodes to return (1-25, default 12).",
        ),
    ] = 12,
) -> dict[str, object]:
    unknown = _unknown_class_origin(class_origin)
    if unknown:
        return unknown
    return get_passive_tree().search_nodes(
        query=query,
        node_type=node_type,
        class_origin=class_origin,
        ascendancy=ascendancy,
        limit=limit,
    )


@mcp.tool(
    title="Plan Shortest PoE 2 Passive Tree Path",
    description=(
        "Compute the exact BFS shortest main-tree passive route, passive point cost, the ordered list of nodes to take, and summed stats "
        "to 1-8 target nodes, either from a character's already allocated nodes (`allocated`) or from a starting class or node (`start`).\n"
        "Use when: calculating exact passive point budgets, listing which nodes to take next in order, or aggregating travel and target stats. "
        "For an existing character always pass `allocated` (its allocated node ids): a route from the class start overstates the cost. "
        "Do not use for Ascendancy sub-tree nodes (`poe2_tree_search` with `ascendancy`) or open-ended discovery (`poe2_tree_search` / `poe2_tree_nearby`).\n"
        "Behavior: Read-only, offline, deterministic BFS (excludes free class start from `total_passive_points`). "
        "Returns `path` (the nodes to allocate in order, each with `id`, `name`, `type`, `stats`), `targets_reached`, `not_found`, "
        "`notables_and_keystones_on_path`, `jewel_sockets_on_path`, `aggregated_stats`, and the cost: `new_points` (points on top of "
        "the allocated tree) with `allocated`, `total_passive_points` with `start`. Returns `error` if unresolved or if neither "
        "`allocated` nor `start` is given."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
def poe2_tree_path(
    targets: Annotated[
        list[str],
        Field(
            min_length=1,
            max_length=8,
            description=(
                "1 to 8 target main-tree Keystone, Notable, or passive node names (e.g. ['Chaos Inoculation', 'Mind Over Matter']). "
                "Ascendancy sub-tree nodes are not reachable on the main graph."
            ),
        ),
    ],
    start: Annotated[
        str | None,
        Field(
            description=(
                "Starting class name (e.g. 'Witch', 'Ranger', 'Monk'), ascendancy name (mapped to its base class, "
                "e.g. 'Deadeye'), or exact main-tree node name. Ignored when `allocated` is given."
            ),
        ),
    ] = None,
    allocated: Annotated[
        list[str] | None,
        Field(
            description=(
                "The character's allocated passive node ids (e.g. PoB2's node list, or `passives.selected_ids` of an "
                "imported build). The route then starts from that whole tree and `new_points` counts only new nodes. "
                "Ascendancy and unknown ids are ignored."
            ),
        ),
    ] = None,
    class_name: Annotated[
        str | None,
        Field(
            description=(
                "Optional character class name (e.g. 'Shadow', 'Witch') used to resolve class-specific passive variants "
                "when routing from `allocated` or a node `start`."
            ),
        ),
    ] = None,
    ascendancy: Annotated[
        str | None,
        Field(
            description=(
                "Optional ascendancy name (e.g. 'Assassin', 'Abyssal Lich') used to resolve ascendancy-specific passive variants."
            ),
        ),
    ] = None,
) -> dict[str, object]:
    ids = [str(nid).strip() for nid in (allocated or []) if str(nid).strip()]
    if ids:
        return get_passive_tree().plan_from_allocated(ids, targets, class_name=class_name, ascendancy=ascendancy)
    if start and start.strip():
        return get_passive_tree().for_character(class_name or "", ascendancy or "").plan_path(
            start=start, targets=targets
        )
    return {"error": "Give `allocated` (the character's allocated node ids) or `start` (a class or node name)."}


_TreeAnchorParam = Annotated[
    str | None,
    Field(
        description=(
            "Anchor on the main tree: class name (e.g. 'Monk'), ascendancy name (e.g. 'Invoker'), "
            "or exact passive node name (e.g. 'Chaos Inoculation'). Ignored when `allocated` is given."
        ),
    ),
]
_TreeMaxDistParam = Annotated[
    int,
    Field(
        ge=1,
        le=20,
        description="Maximum BFS hop radius in passive points from `anchor` or `allocated` (1-20, default 8).",
    ),
]
_TreeStatFilterParam = Annotated[
    str | None,
    Field(
        description=(
            "Optional case-insensitive keywords required in node name or stats (e.g. 'crit', 'evasion', "
            "'lightning penetration'). Omit to list all nearby Keystones and Notables."
        )
    ),
]
_TreeLimitParam = Annotated[
    int,
    Field(
        ge=1,
        le=25,
        description="Maximum number of nearby nodes to return (1-25, default 12).",
    ),
]
_TreeAllocatedParam = Annotated[
    list[str] | None,
    Field(
        description=(
            "The character's allocated passive node ids. When given, lists unallocated Keystones and Notables "
            "nearest to the allocated tree instead of `anchor`."
        ),
    ),
]
_TreeClassParam = Annotated[
    str | None,
    Field(
        description=(
            "Optional character class name (e.g. 'Shadow', 'Witch') used to resolve class-specific passive variants "
            "when searching from `allocated` or a node `anchor`."
        ),
    ),
]
_TreeAscendancyParam = Annotated[
    str | None,
    Field(
        description=(
            "Optional ascendancy name (e.g. 'Assassin', 'Abyssal Lich') used to resolve ascendancy-specific passive variants."
        ),
    ),
]


@mcp.tool(
    title="Find Nearby PoE 2 Passive Notables",
    description=(
        "Find reachable main-tree Keystones and Notables within a fixed passive-point radius of an anchor node or class start.\n"
        "Use when: exploring efficient passive upgrades near an already-allocated node or class start within a tight point budget. "
        "Use `poe2_tree_search` for tree-wide searches or `poe2_tree_path` for multi-target routing.\n"
        "Behavior: Read-only, offline, deterministic BFS. Returns `anchor`, `count`, and `nearby_nodes` sorted by ascending "
        "`distance_points` (Keystones first on ties), or `error` if `anchor` is unresolved. Pass chosen names to `poe2_tree_path`."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
def poe2_tree_nearby(
    anchor: _TreeAnchorParam = None,
    max_distance: _TreeMaxDistParam = 8,
    stat_filter: _TreeStatFilterParam = None,
    limit: _TreeLimitParam = 12,
    allocated: _TreeAllocatedParam = None,
    class_name: _TreeClassParam = None,
    ascendancy: _TreeAscendancyParam = None,
) -> dict[str, object]:
    ids = [str(nid).strip() for nid in (allocated or []) if str(nid).strip()]
    if ids:
        return get_passive_tree().find_nearby_unallocated(
            ids,
            max_distance=max_distance,
            stat_filter=stat_filter,
            limit=limit,
            class_name=class_name,
            ascendancy=ascendancy,
        )
    if anchor and anchor.strip():
        return get_passive_tree().for_character(class_name or "", ascendancy or "").find_nearby_notables(
            anchor=anchor,
            max_distance=max_distance,
            stat_filter=stat_filter,
            limit=limit,
        )
    return {"error": "Give `allocated` (the character's allocated node ids) or `anchor` (a class or node name)."}


@mcp.tool(
    title="Search poe2wiki.net Articles",
    description=(
        "Full-text search across poe2wiki.net MediaWiki pages for PoE 2 mechanics, bosses, ailments, quests, currencies, or exact article titles.\n"
        "Use when: finding authoritative mechanics pages or resolving exact titles before calling `poe2_wiki_page`. "
        "Prefer `poe2_query_items` for filtered item lookups, `poe2_query_skills` for active skills, and `poe2_tree_search` for offline passives.\n"
        "Behavior: Read-only live HTTP call to poe2wiki.net MediaWiki API (cached 12h). "
        "Returns `results` (`title`, `url`, `snippet`) and `cached`. Pass `results[].title` to `poe2_wiki_page`."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_wiki_search(
    query: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Full-text search query for poe2wiki.net (e.g. 'Freeze mechanics', 'Trial of the Sekhemas', "
                "'Spirit', 'Support Gem')."
            ),
        ),
    ],
    limit: Annotated[
        int,
        Field(
            ge=1,
            le=8,
            description="Maximum number of wiki search results to return (1-8, default 5).",
        ),
    ] = 5,
) -> dict[str, object]:
    return await search_poe2_wiki(query, limit=limit)


@mcp.tool(
    title="Fetch poe2wiki.net Page Content",
    description=(
        "Fetch the full Markdown text and stat tables of one exact poe2wiki.net article.\n"
        "Use when: reading full formulas, gem scaling tables, unique mechanics, or boss info once the exact title is known "
        "(from `poe2_wiki_search`, `poe2_query_items`, or `poe2_query_skills`). Do not use for fuzzy search; call `poe2_wiki_search` first.\n"
        "Behavior: Read-only live HTTP call to poe2wiki.net Parse API (cached 12h, follows redirects, truncates very long pages). "
        "Returns `title`, `url`, `content`, `truncated`, and `cached`, or `error` if not found."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_wiki_page(
    title: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Exact poe2wiki.net page title (e.g. 'Freeze', 'Spark', 'Ingenuity', 'Chaos Inoculation'). "
                "Redirects are followed automatically."
            ),
        ),
    ],
) -> dict[str, object]:
    return await get_poe2_wiki_page(title)


@mcp.tool(
    title="Query PoE 2 Items Database (Cargo)",
    description=(
        "Query structured in-game PoE 2 items (uniques, bases, weapons, armour, jewellery) via the poe2wiki.net Cargo database.\n"
        "Use when: filtering items by partial name, item class, exact rarity, or stat substring (provide at least one filter). "
        "Do not use to compute DPS on a pasted player item (`poe2_parse_items`) or general mechanics (`poe2_wiki_search`).\n"
        "Behavior: Read-only live HTTP Cargo query to poe2wiki.net (cached 12h, in-game items only). "
        "Returns `count` and `items` (`name`, `url`, `class`, `rarity`, `base_item`, `required_level`, `implicit`, `explicit`, `stats`, `drop_info`). "
        "Pass `items[].name` to `poe2_wiki_page` for full wiki notes."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_query_items(
    name: Annotated[
        str | None,
        Field(
            description="Optional partial item name substring (SQL LIKE match; e.g. 'Ingenuity', 'Dualstring', 'Astramentis')."
        ),
    ] = None,
    item_class: Annotated[
        str | None,
        Field(
            description=(
                "Optional partial PoE 2 item class filter (e.g. 'Bows', 'Quarterstaves', 'Body Armours', "
                "'Belts', 'Rings', 'Amulets', 'Foci', 'Jewels')."
            )
        ),
    ] = None,
    rarity: Annotated[
        Literal["Normal", "Magic", "Rare", "Unique"] | None,
        Field(
            description="Optional exact item rarity filter ('Normal', 'Magic', 'Rare', or 'Unique'). Omit to match all rarities."
        ),
    ] = None,
    stat_contains: Annotated[
        str | None,
        Field(
            description=(
                "Optional substring matched against implicit, explicit, or combined item stats "
                "(e.g. 'Spirit', 'Skill Speed', 'Chaos Resistance', 'Equipped Rings')."
            )
        ),
    ] = None,
    limit: Annotated[
        int,
        Field(
            ge=1,
            le=15,
            description="Maximum number of matching items to return (1-15, default 8).",
        ),
    ] = 8,
) -> dict[str, object]:
    return await query_poe2_items(
        name=name,
        item_class=item_class,
        rarity=rarity,
        stat_contains=stat_contains,
        limit=limit,
    )


@mcp.tool(
    title="Query PoE 2 Active Skills Database (Cargo)",
    description=(
        "Query structured PoE 2 active skill gems by partial name, weapon restriction, or stat/description text via the poe2wiki.net Cargo database.\n"
        "Use when: looking up active skills, weapon requirements, cast times, or ailment synergies (provide at least one filter). "
        "Do not use for support gems or full level-by-level scaling tables (use `poe2_wiki_search` + `poe2_wiki_page`).\n"
        "Behavior: Read-only live HTTP Cargo query to poe2wiki.net (cached 12h). "
        "Returns `count` and `skills` (`name`, `url`, `description`, `stats`, `cast_time`, `weapon_restriction`). "
        "Pass `skills[].name` to `poe2_wiki_page` for full scaling tables."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_query_skills(
    name: Annotated[
        str | None,
        Field(
            description="Optional partial active skill name substring (e.g. 'Spark', 'Lightning Arrow', 'Tempest Flurry', 'Herald')."
        ),
    ] = None,
    weapon_restriction: Annotated[
        str | None,
        Field(
            description="Optional partial weapon/item-class restriction filter (e.g. 'Bow', 'Quarterstaff', 'Crossbow', 'Mace', 'Spear', 'Unarmed')."
        ),
    ] = None,
    stat_contains: Annotated[
        str | None,
        Field(
            description="Optional substring matched against skill description and stats (e.g. 'Freeze', 'Shock', 'Chain', 'Projectile', 'Armour Break')."
        ),
    ] = None,
    limit: Annotated[
        int,
        Field(
            ge=1,
            le=15,
            description="Maximum number of matching skills to return (1-15, default 8).",
        ),
    ] = 8,
) -> dict[str, object]:
    return await query_poe2_skills(
        name=name,
        item_class_restriction=weapon_restriction,
        stat_contains=stat_contains,
        limit=limit,
    )


@mcp.tool(
    title="Parse PoE 2 Ctrl+C Item Text",
    description=(
        "Deterministically parse one or more raw PoE 2 Ctrl+C clipboard item blocks into exact weapon DPS, crit, defences, and resistances.\n"
        "Use when: a user pastes raw in-game item text to calculate pDPS, eDPS, Total DPS, Armour/Evasion/ES, or compare upgrades. "
        "Do not use for wiki item lookups (`poe2_query_items`) or PoB2 character imports (`poe2_import_pob`).\n"
        "Behavior: Read-only, offline, pure deterministic calculation (no network calls). "
        "Returns `count` and `items` with parsed metadata, `dps`, `defences`, `resistances`, and mod lines."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
def poe2_parse_items(
    raw_text: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Raw PoE 2 item clipboard text copied via Ctrl+C in-game (with 'Item Class:', 'Rarity:', and '--------' separators; "
                "supports multiple items and localized client headers)."
            ),
        ),
    ],
) -> dict[str, object]:
    items = parse_poe2_items(raw_text)
    return {"count": len(items), "items": items}


@mcp.tool(
    title="Import Path of Building 2 Share Code or URL",
    description=(
        "Import a Path of Building 2 (PoB2) character from a base64 share code, pobb.in URL, or pastebin.com URL.\n"
        "Use when: analyzing a full PoB2 build with authoritative `<PlayerStat>` metrics (DPS, Life/ES/Spirit, EHP, Act-adjusted resistances), "
        "`<Config>`, gear, skills, and passives (works in both local and hosted/Docker runs). "
        "Use `poe2_import_local_pob` for local desktop `.xml` files or `poe2_parse_mobalytics` for Mobalytics guides.\n"
        "Behavior: Read-only; fetches allowlisted `pobb.in`/`pastebin.com` HTTPS links (max 2 MB, no redirects) or decodes raw share codes, "
        "then enriches icons via `poe2wiki.net` (non-fatal). A disallowed URL or malformed code returns `error: invalid_input` with the reason in `message`."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_import_pob(
    code_or_url: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Raw PoB2 base64/zlib share code, `https://pobb.in/...` URL, or `https://pastebin.com/...` URL. "
                "Other URL hosts and HTTP redirects are rejected."
            ),
        ),
    ],
) -> dict[str, object]:
    return await import_pob2_build(code_or_url)


@mcp.tool(
    title="List Local Path of Building 2 Builds",
    description=(
        "List saved local Path of Building 2 (.xml) build files on the host machine, sorted newest-first.\n"
        "Use when: discovering saved desktop PoB2 files in a local stdio session before calling `poe2_import_local_pob`. "
        "In remote/hosted container sessions without mounted Documents folders, returns `count: 0`; use `poe2_import_pob` instead.\n"
        "Behavior: Read-only local scan of OS-localized `Documents/Path of Building (PoE2)/Builds` (or `POB2_BUILDS_DIR`). "
        "Returns `count` and `builds` (`name`, `path`, `modified_at`). Pass `builds[].path` to `poe2_import_local_pob`."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
def poe2_list_local_pob_builds() -> dict[str, object]:
    builds = find_local_pob2_builds()
    return {"count": len(builds), "builds": builds}


@mcp.tool(
    title="Import Local Path of Building 2 XML File",
    description=(
        "Read and parse a saved local Path of Building 2 (.xml) build file from the user's desktop PoB2 Builds folder.\n"
        "Use when: loading the user's newest or chosen local PoB2 character in a local stdio session without exporting a share code. "
        "Do not use in remote/hosted sessions (`poe2_import_pob` works anywhere).\n"
        "Behavior: Read-only local file read (restricted strictly to paths discovered by `poe2_list_local_pob_builds`) plus non-fatal "
        "`poe2wiki.net` icon enrichment. Returns authoritative `<PlayerStat>`, `<Config>`, items, skills, passives, and `local_file`, "
        "or `error: invalid_input` with a `message` if no builds exist or `file_path` is outside the discovered list."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_import_local_pob(
    file_path: Annotated[
        str | None,
        Field(
            description=(
                "Optional exact `path` returned by `poe2_list_local_pob_builds`. Omit (null) to load the most recently modified "
                "local PoB2 `.xml` file. Arbitrary paths outside discovered PoB2 Builds directories are rejected."
            )
        ),
    ] = None,
) -> dict[str, object]:
    return await import_local_pob2_xml(file_path=file_path)


@mcp.tool(
    title="Search PoE 2 Skill and Support Gems",
    description=(
        "Search every PoE 2 skill and support gem with its exact effect text, or list only the supports that can go on a skill.\n"
        "Use when: choosing support gems ('which supports fit Lightning Arrow') or checking what a gem does. Recommend supports for a "
        "skill only from a `for_skill` result. `poe2_query_skills` knows active skills only.\n"
        "Behavior: Read-only, offline; needs Path of Building 2 installed on this PC (the first call can take some seconds). "
        "Returns `total`, `gems` and `more_names` (matches past `limit`), or `error` without PoB2 or for an unknown skill (`similar` names)."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
async def poe2_search_gems(
    name: Annotated[str | None, Field(description="Part of the gem name in English, e.g. 'Rapid Attacks'.")] = None,
    for_skill: Annotated[
        str | None,
        Field(
            description="Exact skill name, e.g. 'Lightning Arrow' (a gem, or a skill from a weapon, item or the passive tree): "
            "only the supports that fit it are returned."
        ),
    ] = None,
    query: Annotated[
        str | None, Field(description="English words that must all be in the gem's name, tags or effect text, e.g. 'attack speed'.")
    ] = None,
    gem_type: Annotated[
        Literal["all", "skill", "support"], Field(description="Gem kind. Not needed with `for_skill`, which returns supports only.")
    ] = "all",
    limit: Annotated[int, Field(ge=1, le=100, description="Maximum gems returned in full (1-100).")] = 40,
) -> dict[str, object]:
    def search() -> dict[str, object]:
        try:
            return search_gems(name, for_skill, query, gem_type, limit)
        finally:
            # The list is cached on disk; do not keep PoB2 loaded for as long as this server runs
            pob_engine.shutdown()

    return await asyncio.to_thread(search)


@mcp.tool(
    title="Read Raw Path of Building 2 Build Section",
    description=(
        "Read one part of an imported PoB2 build's raw XML, e.g. its notes, other item sets or Config.\n"
        "Use when: `poe2_import_pob` or `poe2_import_local_pob` was already called and its result lacks something the PoB2 file holds. "
        "Call without `section` first for the list of parts and their sizes.\n"
        "Behavior: Read-only, offline; reads only builds stored by an import. Returns `sections` (name -> characters) or "
        "`section` + `xml`, or `error`."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
def poe2_pob_build_section(
    build: Annotated[
        str, Field(min_length=1, description="The `pob_xml_path` an import tool returned, or just its 40- or 64-character hex file name.")
    ],
    section: Annotated[
        str | None, Field(description="Part to read, e.g. 'Items', 'Skills', 'Tree', 'Config', 'Notes' or 'Build'. Omit for the list.")
    ] = None,
) -> dict[str, object]:
    out = build_section(_build_id(build), section)
    if "error" in out and "sections" not in out:
        out["error"] = "No stored PoB2 build with that id. Import it first and pass the `pob_xml_path` of the result."
    return out


@mcp.tool(
    title="Find Passive Respec or Next Passive Points",
    description=(
        "Find which passives a build should take next, or refund and replace, by letting the installed Path of Building 2 calculate each change.\n"
        "Use when: the user asks where to put their next passive points, which passives can be refunded, or how to respec. "
        "Pass `session_id` for the active Path of Assistant session (so the passive tree highlights the result), or call "
        "`poe2_import_pob` / `poe2_import_local_pob` first and pass its `pob_xml_path` as `build` for standalone MCP.\n"
        "Behavior: Read-only, offline; needs Path of Building 2 on this PC and can take around 20 seconds. Returns `remove` and `add` "
        "(in the order to do them, `weapon_set` 0 = shared), `before`/`after` DPS and EHP, `changes` (other stats) and `summary`, or "
        "`ok: false` with `message`. It is the best result found, not a proven optimum: say so, call it 'no DPS/EHP loss' and never "
        "'free', and name what gets lower. `no_effect` marks refunds PoB2 cannot see, often a condition that is off in its Config."
    ),
    annotations=_OFFLINE_READONLY,
)
@_reports_errors
async def poe2_passive_respec(
    build: Annotated[
        str | None, Field(description="The `pob_xml_path` an import tool returned, or just its 40-character file name. Omit when `session_id` is passed.")
    ] = None,
    session_id: Annotated[
        str | None, Field(description="Active Path of Assistant session id. When passed, runs through the running app so the passive tree marks the result.")
    ] = None,
    goal: Annotated[
        Literal["no_loss", "dps", "ehp"],
        Field(description="no_loss: neither DPS nor EHP may fall. dps / ehp: raise that one; the other may fall by up to 2%."),
    ] = "no_loss",
    points: Annotated[int, Field(ge=1, le=MAX_POINTS, description="New points to spend, or passives to refund at most.")] = 5,
    mode: Annotated[
        Literal["next", "respec"], Field(description="next: spend new points only. respec: refund passives and spend their points again.")
    ] = "respec",
    weapon_set: Annotated[
        int | None,
        Field(ge=0, le=3, description="0: shared passives only; 1-3: that weapon set's only (the one PoB2 has active). Omit normally."),
    ] = None,
) -> dict[str, object]:
    options = {"goal": goal, "points": points, "mode": mode, "weapon_set": weapon_set}
    sid = (session_id or "").strip()
    if sid:
        return await asyncio.to_thread(respec_for_session, sid, options)
    build_ref = (build or "").strip()
    if build_ref:
        return await asyncio.to_thread(respec_for_build, build_ref, options)
    return {"ok": False, "error": "invalid_input", "message": "Provide either `session_id` or `build`."}


@mcp.tool(
    title="Equip Last Compared Item in Path of Assistant",
    description=(
        "Put the item of the last in-game overlay comparison into that session's build in the running Path of Assistant app.\n"
        "Use ONLY when the user says they equipped the item they just compared; never because you recommended it.\n"
        "Behavior: The only tool that changes anything: it updates the app's own session build (undoable in the app), never PoB2's "
        "files or the game. Needs the Path of Assistant app running on this PC and a recent comparison with a PoB2 result. "
        "Pass optional `session_id` to target an active session, or omit it to use the session of the last overlay comparison. "
        "Returns `ok: true` with `item`, `slot_label` and `replaced`, or `ok: false` with `error` and a `message` to relay "
        "(nothing changed). On `slot_required` ask the user which slot, then call again with `slot`."
    ),
    annotations=_LOCAL_WRITE,
)
@_reports_errors
async def poe2_equip_compared(
    session_id: Annotated[
        str | None, Field(description="Active Path of Assistant session id. Omit to use the session of the last overlay comparison.")
    ] = None,
    slot: Annotated[
        str | None, Field(description="Only when the item fits two slots, e.g. 'left' or 'right' for a ring. Otherwise omit.")
    ] = None,
) -> dict[str, object]:
    sid = (session_id or "").strip() or None
    return await asyncio.to_thread(equip_last_compared, sid, slot=slot)


@mcp.tool(
    title="Parse Mobalytics PoE 2 Build Guide",
    description=(
        "Fetch and parse a public Mobalytics Path of Exile 2 build guide page into structured gear, skill links, passives, and guide notes.\n"
        "Use when: inspecting a `https://mobalytics.gg/poe-2/builds/...` guide URL. "
        "Use `poe2_import_pob` for `pobb.in`/`pastebin.com`/PoB2 share codes or `poe2_wiki_page` for wiki articles.\n"
        "Behavior: Read-only live HTTP GET to `mobalytics.gg` (no API keys required, cached). "
        "Returns class/ascendancy, equipment slots, skill groups, passive tree nodes, and notes. On failure returns `error` "
        "(`invalid_input` for a bad URL, `upstream_blocked`, `upstream_http_error`, `network_error`, `tool_failed`) with the reason "
        "in `message`. `upstream_blocked` means Mobalytics is refusing automated requests: relay the message and suggest a PoB2 "
        "import instead, do not retry."
    ),
    annotations=_NETWORK_READONLY,
)
@_reports_errors
async def poe2_parse_mobalytics(
    url: Annotated[
        str,
        Field(
            min_length=1,
            description="Full public Mobalytics PoE 2 build URL starting with `https://mobalytics.gg/poe-2/builds/...`.",
        ),
    ],
) -> dict[str, object]:
    return await fetch_and_parse_mobalytics_build(url)


class TradeStat(BaseModel):
    text: str = Field(
        min_length=1,
        description=(
            "Exact mod text in English as shown in game or on the trade site, e.g. '+80 to maximum Life', "
            "'30% increased Movement Speed', '+30% to Fire Resistance', 'Adds 3 to 7 Physical Damage to Attacks', or an "
            "exact stat ID like 'explicit.stat_3299347043'. The number is read where the stat has its '#'. "
            "Shorthand ('fire res 30', 'life 80') is used only when it can mean a single stat; otherwise the mod is left "
            "out and `stat_candidates` lists what it could be. "
            "Exact lines from the game client in another language ('Maksimum cana +60') are also translated with the game's own text; "
            "translate anything else to English PoE 2 terms first."
        ),
    )
    min: float | None = Field(
        default=None,
        description="Minimum value. If omitted (and `max` too), the number in `text` is used as the minimum ('Adds X to Y' uses the average).",
    )
    max: float | None = Field(default=None, description="Optional maximum value.")
    type: Literal[
        "explicit", "implicit", "pseudo", "fractured", "crafted", "enchant", "rune", "augment", "desecrated", "sanctum", "skill"
    ] | None = Field(
        default=None,
        description=(
            "Optional modifier source. Default prefers explicit. Use 'pseudo' for totals ('+60 total maximum Life', "
            "'+30% total to Fire Resistance', '+75% total Elemental Resistance'), 'implicit', 'rune' (rune and soul core "
            "mods; the trade site calls them 'augment', both names work), 'enchant', 'fractured', 'desecrated', 'crafted', "
            "'sanctum' (relics) or 'skill' (granted skills)."
        ),
    )


_TRADE_LINK_DESCRIPTION = (
    "Build a ready-to-open `pathofexile.com/trade2` search URL with filters already applied.\n"
    "Use when: the user wants to buy/price-check an item (a unique like 'Greentusk', a base type, or a rare with specific mods), "
    "e.g. 'two-handed sword with 450+ pDPS and life', 'ring with fire res and life under 5 exalted'. "
    "Never hand-write trade URLs or guess stat IDs: this tool resolves mod text to official trade stat IDs.\n"
    "Behavior: Read-only; downloads and caches the public trade data endpoints (leagues/stats/items/filters) and returns "
    "`url`, `league`, `query`, `resolved_stats` (requested text -> matched stat + ID; `same_text_stats` when the site lists "
    "that text under several IDs and the filter accepts any of them), `translations`, `unresolved` "
    "(filters that could not be matched and were left out), `stat_candidates` and `warnings`. "
    "A mod is never guessed: text that could mean several trade stats ('physical damage', 'life') is left OUT of the URL, "
    "named in `unresolved`, and `stat_candidates` gives `{requested, candidates: [{id, text, type}]}`. Call again with the "
    "exact `text` (or `id`) of the candidate that is meant, or ask the user which one; do not present the link as complete "
    "while `unresolved` is not empty. "
    "It never runs the search itself; for prices use `poe2_trade_price`. Results on the site are sorted cheapest first.\n"
    "PoB2-weighted search: give `build` and `slot` to find an upgrade for a slot of an imported PoB2 build. The installed "
    "Path of Building 2 weighs every mod by how much it improves that build and the link ranks items by the sum (`weights`, "
    "most helpful first); other filters such as `max_price` still apply. `link_type` is `pob2_weighted`, or `mod_filters` "
    "when PoB2 could not weigh the slot (`weighted_unavailable` says why) and only the filters you gave are used: tell the "
    "user which one they got. The weighted search needs a trade site login and can show items without the mods you "
    "recommended, so give it as a second link: the main one names those mods in `stats` with `min_matches`."
)

_TRADE_PRICE_DESCRIPTION = (
    "Live price check on the official PoE 2 trade site: runs the same search `poe2_trade_search_link` builds "
    "and reads the cheapest listings.\n"
    "Opt-in, OFF by default: it uses the trade site's undocumented API (api/trade2), which is not approved by "
    "Grinding Gear Games and is used at the user's own risk. While off it sends nothing and returns "
    "`error: price_check_disabled` with a `message` that explains this and how to turn it on "
    "(`TRADE_PRICE_CHECK_ENABLED=true` in backend/.env or the server's environment): relay that message, do not "
    "retry and do not state a price; `poe2_trade_search_link` still works. When on, every result has a "
    "`disclosure` field with the same facts; mention it once.\n"
    "Use when: the user asks what an item costs or is worth ('how much is Greentusk', 'price of a ring with 60 life "
    "and 30 fire res'). Takes the same filters as `poe2_trade_search_link`.\n"
    "Behavior: Read-only; 1 search + up to 2 fetch requests to pathofexile.com, results cached 5 minutes. "
    "Returns `summary`, `cheapest_price` {amount, currency} (the first, cheapest listing, in its own currency), "
    "`price` {currency, min, median, max, listings} (median asking price among the ~20 cheapest listings in the "
    "most common currency, cheapest 10% dropped; not a market price), `reliability` {listings, listings_read, "
    "low_confidence (fewer than 5 listings), partial (not every listing could be read), mixed_currency}, "
    "`other_currencies`, `cheapest` (up to 5 listings), `total`, `url`, `warnings` and `disclosure`. Pass on the "
    "caveats in `summary` when `low_confidence`, `partial` or `mixed_currency` is true. "
    "It never waits on GGG's rate limit and uses at most half of each limit plus 4 new checks per minute: when a "
    "check would go past that, it sends nothing and returns "
    "`error: rate_limited` with `retry_after_seconds` and a 'try again in N seconds/minutes' `message`; relay that "
    "message and the `url` instead of retrying. If a filter cannot be matched it also sends nothing and returns "
    "`error: unresolved_filters` with the `unresolved` list and, for mod text that could mean several trade stats, "
    "`stat_candidates` ({requested, candidates: [{id, text, type}]}): call again with the exact `text` of the "
    "candidate that is meant (English names and mod text); if it still fails, give no price and tell "
    "the user which filter was not found (suggest English names or the item copied with Ctrl+C). It likewise "
    "refuses with `error: fuzzy_filters` (a mod was given as shorthand rather than exact stat text; `fuzzy` lists "
    "the stat it was matched to: call again with that exact text), `unknown_league` (`valid_leagues`) or `no_filters`. "
    "Other errors (`network_error`, `trade_site_blocked`, `unexpected_response`, `trade_http_error`, "
    "`state_unavailable`, `busy`) carry a `message`: relay it and give no price. "
    "Prices are asking prices, not completed sales."
)


_TradeRunner = Callable[[dict[str, object]], Awaitable[dict[str, object]]]


_TradeCategory = Annotated[
    str | None,
    Field(
        description=(
            "Item category, e.g. 'Two-Handed Sword', 'One-Handed Sword', 'bow', 'ring', 'amulet', 'boots', "
            "'Body Armour', 'charm', 'jewel', or a trade id like 'weapon.twosword'."
        )
    ),
]
_TradeRarity = Annotated[
    Literal["normal", "magic", "rare", "unique", "nonunique"] | None,
    Field(description="Item rarity filter. Set automatically to 'unique' when `item_name` is a unique."),
]
_TradeItemName = Annotated[
    str | None,
    Field(description="Unique item name (e.g. 'Greentusk', 'Hiltless') or exact base type (e.g. 'Arced Blade')."),
]
_TradeBaseType = Annotated[
    str | None,
    Field(
        description="Base type, also used to pick the base of a unique that exists on several bases (e.g. 'Runeforged Arced Blade')."
    ),
]
_TradeStats = Annotated[
    list[TradeStat] | None,
    Field(
        description=(
            "Modifier filters (all must match, unless `min_matches` is given). Use exact mod text; see "
            "`stat_candidates` in the result when one is left out."
        )
    ),
]
_TradeMinMatches = Annotated[
    int | None,
    Field(
        ge=1,
        description="At least this many of `stats` must match instead of all. For an upgrade with 4 wanted mods use 3: few items have all.",
    ),
]
_TradeMinPdps = Annotated[float | None, Field(description="Minimum physical DPS (weapons).")]
_TradeMaxPdps = Annotated[float | None, Field(description="Maximum physical DPS (weapons).")]
_TradeMinEdps = Annotated[float | None, Field(description="Minimum elemental DPS (weapons).")]
_TradeMaxEdps = Annotated[float | None, Field(description="Maximum elemental DPS (weapons).")]
_TradeMinDps = Annotated[float | None, Field(description="Minimum total DPS (weapons).")]
_TradeMaxDps = Annotated[float | None, Field(description="Maximum total DPS (weapons).")]
_TradeMinAps = Annotated[float | None, Field(description="Minimum attacks per second.")]
_TradeMaxAps = Annotated[float | None, Field(description="Maximum attacks per second.")]
_TradeMinCrit = Annotated[float | None, Field(description="Minimum critical hit chance of the weapon, in percent (e.g. 7).")]
_TradeMaxCrit = Annotated[float | None, Field(description="Maximum critical hit chance of the weapon, in percent.")]
_TradeMinArmour = Annotated[float | None, Field(description="Minimum armour.")]
_TradeMaxArmour = Annotated[float | None, Field(description="Maximum armour.")]
_TradeMinEvasion = Annotated[float | None, Field(description="Minimum evasion.")]
_TradeMaxEvasion = Annotated[float | None, Field(description="Maximum evasion.")]
_TradeMinEs = Annotated[float | None, Field(description="Minimum energy shield.")]
_TradeMaxEs = Annotated[float | None, Field(description="Maximum energy shield.")]
_TradeMinBlock = Annotated[float | None, Field(description="Minimum block chance of the shield, in percent.")]
_TradeMaxBlock = Annotated[float | None, Field(description="Maximum block chance of the shield, in percent.")]
_TradeMinSpirit = Annotated[float | None, Field(description="Minimum spirit.")]
_TradeMaxSpirit = Annotated[float | None, Field(description="Maximum spirit.")]
_TradeMinRuneSockets = Annotated[float | None, Field(description="Minimum number of rune sockets.")]
_TradeMaxRuneSockets = Annotated[float | None, Field(description="Maximum number of rune sockets.")]
_TradeMaxLevel = Annotated[
    int | None,
    Field(description="Maximum required character level (use the player's level to only show equippable items)."),
]
_TradeMinItemLevel = Annotated[int | None, Field(description="Minimum item level.")]
_TradeCorrupted = Annotated[bool | None, Field(description="True = only corrupted, False = exclude corrupted, omit = any.")]
_TradeMaxPrice = Annotated[float | None, Field(ge=0, description="Maximum buyout price, in `price_currency` (not negative).")]
_TradePriceCurrency = Annotated[
    str | None,
    Field(description="Currency for `max_price`: exalted (default), divine, chaos, regal, alch, vaal, annul, mirror, exalted_divine."),
]
_TradeStatus = Annotated[
    Literal["available", "securable", "onlineleague", "online", "any"] | None,
    Field(description="'available' (default) = instant buyout + in person; 'securable' = instant buyout only."),
]
_TradeLeague = Annotated[
    str | None,
    Field(
        description="Trade league id, e.g. 'Conquerors of Wraeclast' or 'Standard' (case does not matter). Default: the current softcore league."
    ),
]
_TradeBuild = Annotated[
    str | None,
    Field(description="With `slot`: the `pob_xml_path` an import tool returned, or just its 40-character file name."),
]
_TradeSlot = Annotated[
    str | None,
    Field(description="With `build`: the PoB2 slot to improve, e.g. 'Weapon 1', 'Weapon 2', 'Boots', 'Ring 2'."),
]


def _build_trade_tool_spec(given: dict[str, object]) -> dict[str, object]:
    spec: dict[str, object] = {key: given[key] for key in _TRADE_SPEC_KEYS if given.get(key) is not None}
    raw_stats = given.get("stats")
    if isinstance(raw_stats, list) and raw_stats:
        spec["stats"] = [s.model_dump(exclude_none=True) if isinstance(s, TradeStat) else s for s in raw_stats]
    return spec


def _non_empty_str(val: object) -> str | None:
    return val if isinstance(val, str) and val else None


async def _execute_trade_tool(given: dict[str, object], runner: _TradeRunner) -> dict[str, object]:
    spec = _build_trade_tool_spec(given)
    build = _non_empty_str(given.get("build"))
    slot = _non_empty_str(given.get("slot"))
    if not build and not slot:
        return await runner(spec)
    if not build or not slot:
        return {"error": "invalid_input", "message": "A PoB2-weighted link needs both `build` and `slot`."}
    return await build_trade_link(_build_id(build), slot, spec, runner)


def _trim_unweighted_signature(tool: Callable[..., Awaitable[dict[str, object]]]) -> None:
    signature = inspect.signature(tool, eval_str=True)
    kept = [p for key, p in signature.parameters.items() if key not in ("build", "slot")]
    tool.__signature__ = signature.replace(parameters=kept)


def _trade_tool(
    name: str, title: str, description: str, runner: _TradeRunner, *, weighted: bool = False,
) -> Callable[..., Awaitable[dict[str, object]]]:
    """Register one trade tool; only a ``weighted`` tool exposes ``build`` and ``slot``."""

    async def tool(
        category: _TradeCategory = None,
        rarity: _TradeRarity = None,
        item_name: _TradeItemName = None,
        base_type: _TradeBaseType = None,
        stats: _TradeStats = None,
        min_matches: _TradeMinMatches = None,
        min_pdps: _TradeMinPdps = None,
        max_pdps: _TradeMaxPdps = None,
        min_edps: _TradeMinEdps = None,
        max_edps: _TradeMaxEdps = None,
        min_dps: _TradeMinDps = None,
        max_dps: _TradeMaxDps = None,
        min_aps: _TradeMinAps = None,
        max_aps: _TradeMaxAps = None,
        min_crit: _TradeMinCrit = None,
        max_crit: _TradeMaxCrit = None,
        min_armour: _TradeMinArmour = None,
        max_armour: _TradeMaxArmour = None,
        min_evasion: _TradeMinEvasion = None,
        max_evasion: _TradeMaxEvasion = None,
        min_energy_shield: _TradeMinEs = None,
        max_energy_shield: _TradeMaxEs = None,
        min_block: _TradeMinBlock = None,
        max_block: _TradeMaxBlock = None,
        min_spirit: _TradeMinSpirit = None,
        max_spirit: _TradeMaxSpirit = None,
        min_rune_sockets: _TradeMinRuneSockets = None,
        max_rune_sockets: _TradeMaxRuneSockets = None,
        max_level: _TradeMaxLevel = None,
        min_item_level: _TradeMinItemLevel = None,
        corrupted: _TradeCorrupted = None,
        max_price: _TradeMaxPrice = None,
        price_currency: _TradePriceCurrency = None,
        status: _TradeStatus = None,
        league: _TradeLeague = None,
        build: _TradeBuild = None,
        slot: _TradeSlot = None,
    ) -> dict[str, object]:
        return await _execute_trade_tool(dict(locals()), runner)

    tool.__name__ = tool.__qualname__ = name
    if not weighted:
        _trim_unweighted_signature(tool)
    return mcp.tool(name=name, title=title, description=description, annotations=_NETWORK_READONLY)(_reports_errors(tool))


_TRADE_SPEC_KEYS = (
    "category", "rarity", "item_name", "base_type",
    *(f"{bound}_{key}" for key in EQUIPMENT_FILTERS for bound in ("min", "max")),
    "min_matches", "max_level", "min_item_level", "corrupted", "max_price", "price_currency", "status", "league",
)


async def _run_trade_link(spec: dict[str, object]) -> dict[str, object]:
    return await build_trade_search_link(spec)


async def _run_trade_price(spec: dict[str, object]) -> dict[str, object]:
    return await price_check(spec)


poe2_trade_search_link = _trade_tool(
    "poe2_trade_search_link", "Build PoE 2 Trade Search Link", _TRADE_LINK_DESCRIPTION, _run_trade_link,
    weighted=True,
)
poe2_trade_price = _trade_tool("poe2_trade_price", "PoE 2 Trade Price Check", _TRADE_PRICE_DESCRIPTION, _run_trade_price)


def main() -> None:
    os.chdir(BACKEND_DIR)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
