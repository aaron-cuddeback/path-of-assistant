from __future__ import annotations

from collections import OrderedDict
from copy import copy
from functools import lru_cache
from pathlib import Path

from app._passive_tree_ops import (
    NUMBER_TOKEN_RE,
    apply_character_options,
    as_str,
    bfs_distances_from_set,
    build_ascendancy_map,
    build_option_ids,
    candidate_ids,
    index_nodes,
    is_traversable_main,
    load_tree_data,
    nearby_from,
    node_type,
    path_entry,
    route_stats,
    route_to_targets,
    run_search,
    shortest_path_from_set,
    summarize_allocated_nodes,
)

TREE_JSON_PATH = Path(__file__).resolve().parent.parent / "data" / "tree.json"

__all__ = ["NUMBER_TOKEN_RE", "TREE_JSON_PATH", "PassiveTreeEngine", "get_passive_tree"]


def _build_character_view(engine: PassiveTreeEngine, base: str, asc: str) -> PassiveTreeEngine:
    view = copy(engine)
    view.nodes = apply_character_options(engine.nodes, base, asc)
    class_start_ids, name_to_ids = index_nodes(view.nodes)
    view.class_start_ids = class_start_ids
    view.__dict__["_is_view"] = True
    view.__dict__["_name_to_ids"] = name_to_ids
    return view


class _CharacterViewCache:
    """Per-instance bounded cache so character views never leak `self` via functools.lru_cache."""

    def __init__(self, engine: PassiveTreeEngine, maxsize: int = 32) -> None:
        self._engine = engine
        self._maxsize = maxsize
        self._entries: OrderedDict[tuple[str, str], PassiveTreeEngine] = OrderedDict()

    def __call__(self, base: str, asc: str) -> PassiveTreeEngine:
        key = (base, asc)
        cached = self._entries.get(key)
        if cached is not None:
            self._entries.move_to_end(key)
            return cached
        view = _build_character_view(self._engine, base, asc)
        self._entries[key] = view
        if len(self._entries) > self._maxsize:
            self._entries.popitem(last=False)
        return view

    def cache_clear(self) -> None:
        self._entries.clear()


def _resolve_target_names(
    engine: PassiveTreeEngine, targets: list[str], start_id: str
) -> tuple[list[tuple[str, str]], list[str]]:
    remaining: list[tuple[str, str]] = []
    not_found: list[str] = []
    for tname in targets[:8]:
        tid = engine.resolve_node_id(tname, main_tree_only=True, prefer_near=start_id)
        if tid:
            remaining.append((tname, tid))
        else:
            not_found.append(tname)
    return remaining, not_found


def _resolve_one_allocated_target(
    engine: PassiveTreeEngine,
    name_to_ids: dict[str, list[str]],
    tname: str,
    dists: dict[str, int],
) -> tuple[str, str] | None:
    key = str(tname).strip()
    if key.isdigit():
        cid = engine.canonical_id(key)
        if is_traversable_main(engine.nodes, cid):
            return (as_str(engine.nodes[cid].get("name")) or cid, cid)
    cands = candidate_ids(engine.nodes, name_to_ids, key, main_tree_only=True)
    if not cands:
        return None
    # A name can be on the tree more than once: the copy nearest the allocated tree is meant
    return (tname, min(cands, key=lambda nid: dists.get(nid, 9999)))


def _resolve_allocated_targets(
    engine: PassiveTreeEngine,
    name_to_ids: dict[str, list[str]],
    targets: list[str],
    dists: dict[str, int],
) -> tuple[list[tuple[str, str]], list[str]]:
    remaining: list[tuple[str, str]] = []
    not_found: list[str] = []
    for tname in targets[:8]:
        resolved = _resolve_one_allocated_target(engine, name_to_ids, tname, dists)
        if resolved is None:
            not_found.append(tname)
        else:
            remaining.append(resolved)
    return remaining, not_found


def _cached_distances(
    nodes: dict[str, dict[str, object]],
    dist_cache: dict[str, dict[str, int]],
    start_id: str,
) -> dict[str, int]:
    cached = dist_cache.get(start_id)
    if cached is not None:
        return cached
    dists = bfs_distances_from_set(nodes, {start_id})
    dist_cache[start_id] = dists
    return dists


class PassiveTreeEngine:
    """Deterministic PoE 2 passive skill tree search, BFS pathing, and stat aggregation engine."""

    def __init__(self, tree_path: Path = TREE_JSON_PATH) -> None:
        self.version, self.classes, self.nodes = load_tree_data(tree_path)
        self.ascendancy_to_class = build_ascendancy_map(self.classes)
        self._option_ids = build_option_ids(self.nodes)
        self.class_start_ids, self._name_to_ids = index_nodes(self.nodes)
        self._dist_cache: dict[str, dict[str, int]] = {}
        self._is_view = False
        self._node_type = node_type
        self._character_view = _CharacterViewCache(self)

    def canonical_id(self, nid: str) -> str:
        return self._option_ids.get(nid, nid)

    def for_character(self, class_name: str = "", ascendancy: str = "") -> PassiveTreeEngine:
        """Resolve PoB switchable nodes without changing the shared graph or other sessions."""
        if self._is_view:
            return self
        key = (class_name or "").strip().lower()
        asc = (ascendancy or "").strip().lower()
        if key in self.ascendancy_to_class:
            asc = key
        base = self.ascendancy_to_class.get(key, key)
        if base not in self.class_start_ids:
            base = self.ascendancy_to_class.get(asc, "")
        if not base:
            return self
        resolved_asc = asc if self.ascendancy_to_class.get(asc) == base else ""
        return self._character_view(base, resolved_asc)

    def resolve_start_id(self, start_name: str) -> tuple[str | None, str]:
        """Resolve a class name, ascendancy name, or node name to a main-tree node ID."""
        key = start_name.strip().lower()
        if key in self.class_start_ids:
            return self.class_start_ids[key], f"Class Start ({start_name.title()})"
        base_class = self.ascendancy_to_class.get(key)
        if base_class and base_class in self.class_start_ids:
            return (
                self.class_start_ids[base_class],
                f"Class Start ({base_class.title()} / {start_name.title()})",
            )
        nid = self.resolve_node_id(start_name, main_tree_only=True)
        if nid:
            return nid, as_str(self.nodes[nid].get("name"), nid)
        return None, start_name

    def _candidate_ids(self, query: str, main_tree_only: bool = True) -> list[str]:
        return candidate_ids(self.nodes, self._name_to_ids, query, main_tree_only)

    def resolve_node_id(
        self, query: str, main_tree_only: bool = True, prefer_near: str | None = None
    ) -> str | None:
        filtered = candidate_ids(self.nodes, self._name_to_ids, query, main_tree_only)
        if not filtered:
            return None
        if prefer_near and len(filtered) > 1:
            dists = _cached_distances(self.nodes, self._dist_cache, prefer_near)
            filtered.sort(key=lambda nid: dists.get(nid, 9999))
        return filtered[0]

    def _is_traversable_main(self, nid: str) -> bool:
        return is_traversable_main(self.nodes, nid)

    def _shortest_path_from_set(self, sources: set[str], target_id: str) -> list[str] | None:
        return shortest_path_from_set(self.nodes, sources, target_id)

    def _main_tree_sources(self, allocated_ids: list[str] | set[str] | None) -> set[str]:
        """The allocated ids a route may start from: known main-tree nodes (ascendancy ones are not)."""
        return {
            cid
            for nid in (allocated_ids or [])
            if is_traversable_main(self.nodes, cid := self.canonical_id(str(nid)))
        }

    def search_nodes(
        self,
        query: str | None = None,
        node_type: str = "all",
        *,
        class_origin: str | None = None,
        ascendancy: str | None = None,
        limit: int = 12,
    ) -> dict[str, object]:
        """Level 1 + 2 search: find Keystones, Notables, Ascendancies, or Small passives with stats and distance."""
        view = self.for_character(class_origin or "", ascendancy or "")
        if view is not self:
            return view.search_nodes(
                query, node_type, class_origin=class_origin, ascendancy=ascendancy, limit=limit
            )
        origin_id: str | None = None
        origin_dists: dict[str, int] = {}
        if class_origin:
            origin_id, _ = self.resolve_start_id(class_origin)
            if origin_id:
                origin_dists = _cached_distances(self.nodes, self._dist_cache, origin_id)
        return run_search(
            self.nodes,
            self.version,
            origin_dists,
            query=query,
            node_type_filter=node_type,
            class_origin=class_origin,
            ascendancy=ascendancy,
            limit=limit,
            has_origin=origin_id is not None,
        )

    def plan_path(self, start: str, targets: list[str]) -> dict[str, object]:
        """Compute exact shortest-path passive point cost and cumulative stats from a class/node to 1-6 targets."""
        view = self.for_character(start)
        if view is not self:
            return view.plan_path(start, targets)
        start_id, start_label = self.resolve_start_id(start)
        if not start_id:
            valid = ", ".join(sorted(self.class_start_ids.keys()))
            return {"error": f"Could not resolve starting class or node '{start}'. Valid classes: {valid}."}
        if not targets:
            return {"error": "Provide at least one target Keystone or Notable name."}
        remaining, not_found = _resolve_target_names(self, targets, start_id)
        if not remaining:
            return {"error": f"None of the target nodes were found on the main passive tree: {not_found}"}
        steps_summary, new_ids, unreachable = route_to_targets(self.nodes, {start_id}, remaining)
        not_found.extend(unreachable)
        # Exclude the free class start node from passive point count if start is a class start
        counted_ids = new_ids if self.nodes[start_id].get("classesStart") else [start_id, *new_ids]
        return {
            "tree_version": self.version,
            "start": start_label,
            "total_passive_points": len(counted_ids),
            "path": [path_entry(self.nodes, nid, order) for order, nid in enumerate(counted_ids, 1)],
            "targets_reached": steps_summary,
            "not_found": not_found,
            **route_stats(self.nodes, counted_ids),
        }

    def plan_from_allocated(
        self,
        allocated_ids: list[str] | set[str],
        targets: list[str],
        *,
        class_name: str | None = None,
        ascendancy: str | None = None,
    ) -> dict[str, object]:
        """Cheapest way to 1-8 targets from the nodes a character already has."""
        view = self.for_character(class_name or "", ascendancy or "")
        if view is not self:
            return view.plan_from_allocated(allocated_ids, targets, class_name=class_name, ascendancy=ascendancy)
        sources = self._main_tree_sources(allocated_ids)
        if not sources:
            return {
                "error": "None of the allocated node ids are main-tree nodes of the local passive tree. "
                "Pass the character's allocated node ids, or use a class name as the start instead."
            }
        if not targets:
            return {"error": "Provide at least one target Keystone or Notable name."}
        dists = bfs_distances_from_set(self.nodes, sources)
        remaining, not_found = _resolve_allocated_targets(self, self._name_to_ids, targets, dists)
        if not remaining:
            return {"error": f"None of the target nodes were found on the main passive tree: {not_found}"}
        steps, new_ids, unreachable = route_to_targets(self.nodes, sources, remaining)
        not_found.extend(unreachable)
        return {
            "tree_version": self.version,
            "start": f"allocated tree ({len(sources)} main-tree nodes)",
            "new_points": len(new_ids),
            "path": [path_entry(self.nodes, nid, order) for order, nid in enumerate(new_ids, 1)],
            "targets_reached": steps,
            "not_found": not_found,
            **route_stats(self.nodes, new_ids),
        }

    def find_nearby_unallocated(
        self,
        allocated_ids: list[str] | set[str],
        *,
        max_distance: int = 6,
        stat_filter: str | None = None,
        limit: int = 12,
        class_name: str | None = None,
        ascendancy: str | None = None,
    ) -> dict[str, object]:
        """Keystones and Notables the character does NOT have, by new points needed from the allocated tree."""
        view = self.for_character(class_name or "", ascendancy or "")
        if view is not self:
            return view.find_nearby_unallocated(
                allocated_ids,
                max_distance=max_distance,
                stat_filter=stat_filter,
                limit=limit,
                class_name=class_name,
                ascendancy=ascendancy,
            )
        sources = self._main_tree_sources(allocated_ids)
        if not sources:
            return {"error": "None of the allocated node ids are main-tree nodes of the local passive tree."}
        capped_dist = max(1, min(max_distance, 20))
        capped_limit = max(1, min(limit, 25))
        nearby = nearby_from(self.nodes, bfs_distances_from_set(self.nodes, sources), capped_dist, stat_filter)
        return {
            "tree_version": self.version,
            "anchor": f"allocated tree ({len(sources)} main-tree nodes)",
            "max_distance": capped_dist,
            "stat_filter": stat_filter,
            "count": len(nearby),
            "nearby_nodes": nearby[:capped_limit],
        }

    def find_nearby_notables(
        self,
        anchor: str,
        max_distance: int = 6,
        stat_filter: str | None = None,
        *,
        limit: int = 12,
    ) -> dict[str, object]:
        """Find the closest reachable Keystones and Notables within `max_distance` points of an anchor node or class start."""
        view = self.for_character(anchor)
        if view is not self:
            return view.find_nearby_notables(anchor, max_distance, stat_filter, limit=limit)
        anchor_id, anchor_label = self.resolve_start_id(anchor)
        if not anchor_id:
            return {"error": f"Could not resolve anchor class or node '{anchor}'."}
        capped_dist = max(1, min(max_distance, 20))
        capped_limit = max(1, min(limit, 25))
        nearby = nearby_from(self.nodes, _cached_distances(self.nodes, self._dist_cache, anchor_id), capped_dist, stat_filter)
        return {
            "tree_version": self.version,
            "anchor": anchor_label,
            "max_distance": capped_dist,
            "stat_filter": stat_filter,
            "count": len(nearby),
            "nearby_nodes": nearby[:capped_limit],
        }

    def summarize_allocated(
        self,
        selected_ids: list[str],
        attribute_overrides: dict[str, list[str]] | None = None,
    ) -> dict[str, object]:
        """Describe every allocated node: named nodes with their stats, small nodes counted and summed."""
        return summarize_allocated_nodes(self.nodes, self._option_ids, selected_ids, attribute_overrides)


@lru_cache
def get_passive_tree() -> PassiveTreeEngine:
    return PassiveTreeEngine()
