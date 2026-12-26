from __future__ import annotations

import json
import re
from collections import deque
from copy import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

TREE_JSON_PATH = Path(__file__).resolve().parent.parent / "data" / "tree.json"

NUMBER_TOKEN_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")


def _aggregate_stats(stat_lines: list[str]) -> list[str]:
    """Deterministically sum identical numeric passive stat templates across allocated nodes."""
    grouped: dict[str, list[float]] = {}
    template_order: list[str] = []
    non_numeric: list[str] = []

    for line in stat_lines:
        clean = " ".join(line.split())
        if not clean:
            continue
        nums = NUMBER_TOKEN_RE.findall(clean)
        if len(nums) == 1:
            template = NUMBER_TOKEN_RE.sub("{N}", clean, count=1)
            if template not in grouped:
                grouped[template] = []
                template_order.append(template)
            grouped[template].append(float(nums[0]))
        else:
            if clean not in non_numeric:
                non_numeric.append(clean)

    summary: list[str] = []
    for tpl in template_order:
        total = sum(grouped[tpl])
        formatted_num = str(int(total)) if total.is_integer() else f"{total:.2f}".rstrip("0").rstrip(".")
        if tpl.startswith("{N}") and total > 0 and any(
            line.strip().startswith("+") for line in stat_lines if NUMBER_TOKEN_RE.sub("{N}", " ".join(line.split()), count=1) == tpl
        ):
            formatted_num = f"+{formatted_num}"
        summary.append(tpl.replace("{N}", formatted_num))

    summary.extend(non_numeric)
    return summary


class PassiveTreeEngine:
    """Deterministic PoE 2 passive skill tree search, BFS pathing, and stat aggregation engine."""

    def __init__(self, tree_path: Path = TREE_JSON_PATH) -> None:
        if not tree_path.exists():
            raise FileNotFoundError(
                f"Passive tree data not found at {tree_path}. Run `python scripts/update_tree.py`."
            )
        raw = json.loads(tree_path.read_text(encoding="utf-8"))
        self.version: str = raw.get("version", "unknown")
        self.classes: list[dict[str, Any]] = raw.get("classes", [])
        self.nodes: dict[str, dict[str, Any]] = raw.get("nodes", {})

        self.class_start_ids: dict[str, str] = {}
        self.ascendancy_to_class: dict[str, str] = {}
        self._name_to_ids: dict[str, list[str]] = {}
        self._dist_cache: dict[str, dict[str, int]] = {}

        for c in self.classes:
            cname = (c.get("name") or "").strip().lower()
            for asc in c.get("ascendancies") or []:
                if asc:
                    self.ascendancy_to_class[asc.strip().lower()] = cname

        self._is_view = False
        self._option_ids = {
            str(option["id"]): nid
            for nid, node in self.nodes.items()
            for option in node.get("options", {}).values() if "id" in option
        }
        self._index_nodes()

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
        return self._character_view(base, asc if self.ascendancy_to_class.get(asc) == base else "")

    @lru_cache(maxsize=32)
    def _character_view(self, base: str, asc: str) -> PassiveTreeEngine:
        view = copy(self)
        view._is_view = True
        view.nodes = self.nodes.copy()
        for nid, node in self.nodes.items():
            if "options" not in node:
                continue
            options = {key.lower(): value for key, value in node["options"].items()}
            option = options.get(asc) or options.get(base)
            if option:
                # Option IDs identify effects. Edges and allocations use the original node ID.
                view.nodes[nid] = {**node, **option, "id": nid}
        view._name_to_ids = {}
        view.class_start_ids = {}
        view._index_nodes()
        return view

    def _index_nodes(self) -> None:
        for nid, node in self.nodes.items():
            for cname in node.get("classesStart") or []:
                self.class_start_ids[cname.strip().lower()] = nid

            name = (node.get("name") or "").strip()
            if name and not node.get("isOnlyImage"):
                self._name_to_ids.setdefault(name.lower(), []).append(nid)

    def _is_traversable_main(self, nid: str) -> bool:
        node = self.nodes.get(nid)
        if not node:
            return False
        if node.get("isOnlyImage") or node.get("ascendancyName") or node.get("isQuestReward"):
            return False
        return True

    def _node_type(self, node: dict[str, Any]) -> str:
        if node.get("ascendancyName"):
            return "ascendancy"
        if node.get("isKeystone"):
            return "keystone"
        if node.get("isNotable"):
            return "notable"
        if node.get("isJewelSocket"):
            return "jewel_socket"
        if node.get("classesStart"):
            return "class_start"
        if node.get("isQuestReward"):
            return "quest_reward"
        return "small"

    def resolve_start_id(self, start_name: str) -> tuple[str | None, str]:
        """Resolve a class name, ascendancy name, or node name to a main-tree node ID."""
        key = start_name.strip().lower()
        if key in self.class_start_ids:
            return self.class_start_ids[key], f"Class Start ({start_name.title()})"
        if key in self.ascendancy_to_class:
            base_class = self.ascendancy_to_class[key]
            if base_class in self.class_start_ids:
                return (
                    self.class_start_ids[base_class],
                    f"Class Start ({base_class.title()} / {start_name.title()})",
                )
        nid = self.resolve_node_id(start_name, main_tree_only=True)
        if nid:
            return nid, self.nodes[nid].get("name", nid)
        return None, start_name

    def _candidate_ids(self, query: str, main_tree_only: bool = True) -> list[str]:
        """Node ids a name can mean: exact name first, else substring matches (keystones, then notables)."""
        key = query.strip().lower()
        candidates = self._name_to_ids.get(key, [])
        if not candidates:
            matches: list[tuple[int, str]] = []
            for name_lower, ids in self._name_to_ids.items():
                if key in name_lower:
                    for nid in ids:
                        node = self.nodes[nid]
                        if main_tree_only and not self._is_traversable_main(nid):
                            continue
                        rank = 0 if node.get("isKeystone") else (1 if node.get("isNotable") else 2)
                        matches.append((rank, nid))
            matches.sort(key=lambda x: x[0])
            candidates = [nid for _, nid in matches]
        return [nid for nid in candidates if (not main_tree_only or self._is_traversable_main(nid))]

    def resolve_node_id(
        self, query: str, main_tree_only: bool = True, prefer_near: str | None = None
    ) -> str | None:
        filtered = self._candidate_ids(query, main_tree_only)
        if not filtered:
            return None

        if prefer_near and len(filtered) > 1:
            dists = self._distances_from(prefer_near)
            filtered.sort(key=lambda nid: dists.get(nid, 9999))
        return filtered[0]

    def _distances_from(self, start_id: str) -> dict[str, int]:
        if start_id in self._dist_cache:
            return self._dist_cache[start_id]

        dists: dict[str, int] = {start_id: 0}
        queue: deque[str] = deque([start_id])
        while queue:
            curr = queue.popleft()
            next_d = dists[curr] + 1
            for nb in self.nodes[curr].get("neighbors", []):
                if nb not in dists and self._is_traversable_main(nb):
                    dists[nb] = next_d
                    queue.append(nb)

        self._dist_cache[start_id] = dists
        return dists

    def _shortest_path_from_set(
        self, sources: set[str], target_id: str
    ) -> list[str] | None:
        if target_id in sources:
            return [target_id]

        # Sorted: a set's order changes between runs, and equally short routes must not
        parent: dict[str, str | None] = {s: None for s in sources}
        queue: deque[str] = deque(sorted(sources))
        while queue:
            curr = queue.popleft()
            for nb in self.nodes[curr].get("neighbors", []):
                if nb in parent or not self._is_traversable_main(nb):
                    continue
                parent[nb] = curr
                if nb == target_id:
                    path: list[str] = []
                    node: str | None = nb
                    while node is not None:
                        path.append(node)
                        node = parent[node]
                    path.reverse()
                    return path
                queue.append(nb)
        return None

    def search_nodes(
        self,
        query: str | None = None,
        node_type: str = "all",
        class_origin: str | None = None,
        ascendancy: str | None = None,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Level 1 + 2 search: find Keystones, Notables, Ascendancies, or Small passives with exact stats and point distance."""
        view = self.for_character(class_origin, ascendancy)
        if view is not self:
            return view.search_nodes(query, node_type, class_origin, ascendancy, limit)
        limit = max(1, min(limit, 25))
        tokens = [t.lower() for t in re.findall(r"[a-zA-Z0-9%+-]+", query or "") if len(t) >= 2]
        asc_filter = ascendancy.strip().lower() if ascendancy else None

        origin_id: str | None = None
        origin_dists: dict[str, int] = {}
        if class_origin:
            origin_id, _ = self.resolve_start_id(class_origin)
            if origin_id:
                origin_dists = self._distances_from(origin_id)

        scored: list[tuple[int, int, dict[str, Any]]] = []
        for nid, node in self.nodes.items():
            if node.get("isOnlyImage") or node.get("classesStart"):
                continue

            ntype = self._node_type(node)
            node_asc = (node.get("ascendancyName") or "").lower()

            if asc_filter:
                if asc_filter not in node_asc:
                    continue
            elif node_type != "all":
                if node_type == "keystone" and ntype != "keystone":
                    continue
                if node_type == "notable" and ntype != "notable":
                    continue
                if node_type == "ascendancy" and ntype != "ascendancy":
                    continue
                if node_type == "small" and ntype != "small":
                    continue
            else:
                # Default "all": exclude noisy ascendancy smalls unless ascendancy specified
                if ntype == "ascendancy" and not node.get("isNotable") and not node.get("isKeystone"):
                    continue

            name = node.get("name") or ""
            stats = node.get("stats") or []
            if not name and not stats:
                continue

            haystack_name = name.lower()
            haystack_stats = " ".join(stats).lower()
            haystack_all = f"{haystack_name} {haystack_stats}"

            if tokens:
                if not all(tok in haystack_all for tok in tokens):
                    continue
                score = sum(4 for tok in tokens if tok in haystack_name) + sum(
                    2 for tok in tokens if tok in haystack_stats
                )
            else:
                score = 1

            # Boost Keystones & Notables so big build-defining nodes always surface first
            if ntype == "keystone":
                score += 6
            elif ntype == "notable":
                score += 4
            elif ntype == "ascendancy":
                score += 5

            dist = origin_dists.get(nid, 9999) if origin_id else 9999
            entry: dict[str, Any] = {
                "id": nid,
                "name": name,
                "type": ntype,
                "stats": stats,
            }
            if node.get("ascendancyName"):
                entry["ascendancy"] = node["ascendancyName"]
            if origin_id and dist < 9999:
                entry["points_from_start"] = dist
            if node.get("reminderText"):
                entry["reminder"] = node["reminderText"]

            scored.append((-score, dist, entry))

        scored.sort(key=lambda x: (x[0], x[1], x[2]["name"]))
        results = [item[2] for item in scored[:limit]]

        return {
            "tree_version": self.version,
            "query": query,
            "node_type": node_type,
            "class_origin": class_origin,
            "ascendancy": ascendancy,
            "total_matches": len(scored),
            "results": results,
        }

    def plan_path(self, start: str, targets: list[str]) -> dict[str, Any]:
        """Compute exact shortest-path passive point cost and cumulative stats from a class/node to 1-6 targets."""
        view = self.for_character(start)
        if view is not self:
            return view.plan_path(start, targets)
        start_id, start_label = self.resolve_start_id(start)
        if not start_id:
            return {
                "error": f"Could not resolve starting class or node '{start}'. "
                f"Valid classes: {', '.join(sorted(self.class_start_ids.keys()))}."
            }

        if not targets:
            return {"error": "Provide at least one target Keystone or Notable name."}

        remaining: list[tuple[str, str]] = []
        not_found: list[str] = []

        for tname in targets[:8]:
            tid = self.resolve_node_id(tname, main_tree_only=True, prefer_near=start_id)
            if not tid:
                not_found.append(tname)
            else:
                remaining.append((tname, tid))

        if not remaining:
            return {
                "error": f"None of the target nodes were found on the main passive tree: {not_found}"
            }

        steps_summary, new_ids, unreachable = self._route_to_targets({start_id}, remaining)
        not_found.extend(unreachable)

        # Exclude the free class start node from passive point count if start is a class start
        start_is_free = bool(self.nodes[start_id].get("classesStart"))
        counted_ids = new_ids if start_is_free else [start_id, *new_ids]

        return {
            "tree_version": self.version,
            "start": start_label,
            "total_passive_points": len(counted_ids),
            "path": [self._path_entry(nid, order) for order, nid in enumerate(counted_ids, 1)],
            "targets_reached": steps_summary,
            "not_found": not_found,
            **self._route_stats(counted_ids),
        }

    def _path_entry(self, nid: str, order: int) -> dict[str, Any]:
        node = self.nodes[nid]
        return {
            "order": order,
            "id": nid,
            "name": node.get("name") or "",
            "type": self._node_type(node),
            "stats": node.get("stats") or [],
        }

    def _route_stats(self, node_ids: list[str]) -> dict[str, Any]:
        all_stat_lines: list[str] = []
        notables_on_path: list[dict[str, Any]] = []
        jewel_sockets = 0
        for nid in node_ids:
            node = self.nodes[nid]
            all_stat_lines.extend(node.get("stats") or [])
            ntype = self._node_type(node)
            if ntype in {"keystone", "notable"}:
                notables_on_path.append(
                    {"name": node.get("name"), "type": ntype, "stats": node.get("stats", [])}
                )
            elif ntype == "jewel_socket":
                jewel_sockets += 1
        return {
            "notables_and_keystones_on_path": notables_on_path,
            "jewel_sockets_on_path": jewel_sockets,
            "aggregated_stats": _aggregate_stats(all_stat_lines),
        }

    def _route_to_targets(
        self, sources: set[str], remaining: list[tuple[str, str]]
    ) -> tuple[list[dict[str, Any]], list[str], list[str]]:
        """Greedy nearest-target-first routing from a set of taken nodes.

        Returns the per-target summary, the new node ids in the order to allocate them (each one
        touches a node taken before it) and the targets that cannot be reached.
        """
        allocated = set(sources)
        remaining = list(remaining)
        steps: list[dict[str, Any]] = []
        ordered_new: list[str] = []
        unreachable: list[str] = []
        while remaining:
            best_idx = -1
            best_path: list[str] | None = None
            for idx, (_tname, tid) in enumerate(remaining):
                p = self._shortest_path_from_set(allocated, tid)
                if p is not None and (best_path is None or len(p) < len(best_path)):
                    best_path = p
                    best_idx = idx

            if best_idx == -1 or best_path is None:
                unreachable.extend(f"{tname} (unreachable)" for tname, _ in remaining)
                break

            tname, tid = remaining.pop(best_idx)
            new_nodes = [nid for nid in best_path if nid not in allocated]
            already = tid in allocated
            allocated.update(new_nodes)
            ordered_new.extend(new_nodes)
            target_node = self.nodes[tid]
            step: dict[str, Any] = {
                "target": target_node.get("name", tname),
                "type": self._node_type(target_node),
                "additional_points": len(new_nodes),
                "stats": target_node.get("stats", []),
            }
            if already:
                step["already_allocated"] = True
            steps.append(step)
        return steps, ordered_new, unreachable

    def _main_tree_sources(self, allocated_ids: list[str] | set[str] | None) -> set[str]:
        """The allocated ids a route may start from: known main-tree nodes (ascendancy ones are not)."""
        return {
            cid
            for nid in (allocated_ids or [])
            if self._is_traversable_main(cid := self.canonical_id(str(nid)))
        }

    def _distances_from_set(self, sources: set[str]) -> dict[str, int]:
        dists: dict[str, int] = {s: 0 for s in sources}
        queue: deque[str] = deque(sources)
        while queue:
            curr = queue.popleft()
            next_d = dists[curr] + 1
            for nb in self.nodes[curr].get("neighbors", []):
                if nb not in dists and self._is_traversable_main(nb):
                    dists[nb] = next_d
                    queue.append(nb)
        return dists

    def plan_from_allocated(
        self,
        allocated_ids: list[str] | set[str],
        targets: list[str],
        class_name: str | None = None,
        ascendancy: str | None = None,
    ) -> dict[str, Any]:
        """Cheapest way to 1-8 targets from the nodes a character already has.

        ``new_points`` is what it costs on top of the allocated tree and ``path`` lists those new
        nodes in the order to take them, from the allocated tree outward. Same traversal rules as
        ``plan_path``: main tree only, ascendancy nodes are neither walked through nor started from.
        """
        view = self.for_character(class_name or "", ascendancy or "")
        if view is not self:
            return view.plan_from_allocated(allocated_ids, targets, class_name, ascendancy)
        sources = self._main_tree_sources(allocated_ids)
        if not sources:
            return {
                "error": "None of the allocated node ids are main-tree nodes of the local passive tree. "
                "Pass the character's allocated node ids, or use a class name as the start instead."
            }
        if not targets:
            return {"error": "Provide at least one target Keystone or Notable name."}

        dists = self._distances_from_set(sources)
        remaining: list[tuple[str, str]] = []
        not_found: list[str] = []
        for tname in targets[:8]:
            key = str(tname).strip()
            if key.isdigit() and self._is_traversable_main(cid := self.canonical_id(key)):
                remaining.append((self.nodes[cid].get("name") or cid, cid))
                continue
            candidates = self._candidate_ids(key, main_tree_only=True)
            if not candidates:
                not_found.append(tname)
                continue
            # A name can be on the tree more than once: the copy nearest the allocated tree is meant
            remaining.append((tname, min(candidates, key=lambda nid: dists.get(nid, 9999))))

        if not remaining:
            return {
                "error": f"None of the target nodes were found on the main passive tree: {not_found}"
            }

        steps, new_ids, unreachable = self._route_to_targets(sources, remaining)
        not_found.extend(unreachable)
        return {
            "tree_version": self.version,
            "start": f"allocated tree ({len(sources)} main-tree nodes)",
            "new_points": len(new_ids),
            "path": [self._path_entry(nid, order) for order, nid in enumerate(new_ids, 1)],
            "targets_reached": steps,
            "not_found": not_found,
            **self._route_stats(new_ids),
        }

    def find_nearby_unallocated(
        self,
        allocated_ids: list[str] | set[str],
        max_distance: int = 6,
        stat_filter: str | None = None,
        limit: int = 12,
        class_name: str | None = None,
        ascendancy: str | None = None,
    ) -> dict[str, Any]:
        """Keystones and Notables the character does NOT have, by new points needed from the allocated tree."""
        view = self.for_character(class_name or "", ascendancy or "")
        if view is not self:
            return view.find_nearby_unallocated(
                allocated_ids, max_distance, stat_filter, limit, class_name, ascendancy
            )
        sources = self._main_tree_sources(allocated_ids)
        if not sources:
            return {
                "error": "None of the allocated node ids are main-tree nodes of the local passive tree."
            }
        max_distance = max(1, min(max_distance, 20))
        limit = max(1, min(limit, 25))
        nearby = self._nearby_from(self._distances_from_set(sources), max_distance, stat_filter)
        return {
            "tree_version": self.version,
            "anchor": f"allocated tree ({len(sources)} main-tree nodes)",
            "max_distance": max_distance,
            "stat_filter": stat_filter,
            "count": len(nearby),
            "nearby_nodes": nearby[:limit],
        }

    def _nearby_from(
        self, dists: dict[str, int], max_distance: int, stat_filter: str | None
    ) -> list[dict[str, Any]]:
        tokens = [
            t.lower() for t in re.findall(r"[a-zA-Z0-9%+-]+", stat_filter or "") if len(t) >= 2
        ]
        nearby: list[tuple[int, int, dict[str, Any]]] = []
        for nid, dist in dists.items():
            if dist == 0 or dist > max_distance:
                continue
            node = self.nodes[nid]
            ntype = self._node_type(node)
            if ntype not in {"keystone", "notable"}:
                continue
            stats = node.get("stats") or []
            haystack = f"{node.get('name', '').lower()} {' '.join(stats).lower()}"
            if tokens and not all(tok in haystack for tok in tokens):
                continue
            rank = 0 if ntype == "keystone" else 1
            nearby.append(
                (dist, rank, {"name": node.get("name"), "type": ntype, "distance_points": dist, "stats": stats})
            )
        nearby.sort(key=lambda x: (x[0], x[1], x[2]["name"]))
        return [item[2] for item in nearby]

    def summarize_allocated(
        self,
        selected_ids: list[str],
        attribute_overrides: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Describe every allocated node: named nodes with their stats, small nodes counted and summed.

        ``attribute_overrides`` maps "str" / "dex" / "int" to the ids of "+5 to any Attribute"
        nodes the player assigned, as PoB2 stores them.
        """
        chosen: dict[str, str] = {}
        labels = {"str": "Strength", "dex": "Dexterity", "int": "Intelligence"}
        for key, ids in (attribute_overrides or {}).items():
            for nid in ids or []:
                if key in labels:
                    chosen[self.canonical_id(str(nid))] = labels[key]

        ascendancy: list[dict[str, Any]] = []
        keystones: list[dict[str, Any]] = []
        notables: list[dict[str, Any]] = []
        small_counts: dict[str, int] = {}
        all_stats: list[str] = []
        small_stats: list[str] = []
        jewel_sockets = 0
        unknown = 0
        passive_points = 0
        ascendancy_points = 0
        seen: set[str] = set()

        for raw in selected_ids or []:
            nid = self.canonical_id(str(raw))
            if nid in seen:
                continue
            seen.add(nid)
            node = self.nodes.get(nid)
            if not node:
                unknown += 1
                continue
            kind = self._node_type(node)
            if kind == "class_start":
                continue  # free
            if kind == "ascendancy":
                if not node.get("isAscendancyStart"):  # the ascendancy's own start node is free too
                    ascendancy_points += 1
            elif kind != "quest_reward":  # given by a quest, costs no point
                passive_points += 1
            stats = [str(st) for st in (node.get("stats") or [])]
            if nid in chosen:
                stats = [st.replace("any Attribute", chosen[nid]) for st in stats]
            entry = {"id": nid, "name": node.get("name") or "", "stats": stats}
            if kind == "jewel_socket":
                jewel_sockets += 1
                continue
            if kind == "ascendancy":
                if stats:
                    ascendancy.append({**entry, "ascendancy": node.get("ascendancyName") or ""})
                    all_stats.extend(stats)
                continue
            all_stats.extend(stats)
            if kind == "keystone":
                keystones.append(entry)
            elif kind == "notable":
                notables.append(entry)
            else:
                label = entry["name"] or "Passive"
                small_counts[label] = small_counts.get(label, 0) + 1
                small_stats.extend(stats)

        return {
            "total": len(seen),
            "passive_points": passive_points,
            "ascendancy_points": ascendancy_points,
            "ascendancy": ascendancy,
            "keystones": keystones,
            "notables": notables,
            "small": [{"name": k, "count": v} for k, v in sorted(small_counts.items(), key=lambda kv: (-kv[1], kv[0]))],
            "small_totals": _aggregate_stats(small_stats),
            "totals": _aggregate_stats(all_stats),
            "jewel_sockets": jewel_sockets,
            "unknown": unknown,
        }

    def find_nearby_notables(
        self,
        anchor: str,
        max_distance: int = 6,
        stat_filter: str | None = None,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Find the closest reachable Keystones and Notables within `max_distance` points of an anchor node or class start."""
        view = self.for_character(anchor)
        if view is not self:
            return view.find_nearby_notables(anchor, max_distance, stat_filter, limit)
        anchor_id, anchor_label = self.resolve_start_id(anchor)
        if not anchor_id:
            return {"error": f"Could not resolve anchor class or node '{anchor}'."}

        max_distance = max(1, min(max_distance, 20))
        limit = max(1, min(limit, 25))
        nearby = self._nearby_from(self._distances_from(anchor_id), max_distance, stat_filter)
        return {
            "tree_version": self.version,
            "anchor": anchor_label,
            "max_distance": max_distance,
            "stat_filter": stat_filter,
            "count": len(nearby),
            "nearby_nodes": nearby[:limit],
        }


@lru_cache
def get_passive_tree() -> PassiveTreeEngine:
    return PassiveTreeEngine()
