from __future__ import annotations

import json
import re
from collections import deque
from pathlib import Path
from typing import TypeGuard

NUMBER_TOKEN_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")
_TOKEN_RE = re.compile(r"[a-zA-Z0-9%+-]+")
_KEYSTONE_OR_NOTABLE = frozenset({"keystone", "notable"})
_ALLOWED_NODE_TYPES = frozenset({"keystone", "notable", "ascendancy", "small"})
_TYPE_SCORE_BOOST: dict[str, int] = {"keystone": 6, "notable": 4, "ascendancy": 5}
_ATTR_LABELS: dict[str, str] = {"str": "Strength", "dex": "Dexterity", "int": "Intelligence"}


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def as_str(val: object, default: str = "") -> str:
    return val if isinstance(val, str) else default


def as_str_list(val: object) -> list[str]:
    if not is_obj_list(val):
        return []
    return [item for item in val if isinstance(item, str)]


def as_any_str_list(val: object) -> list[str]:
    if not is_obj_list(val):
        return []
    return [str(item) for item in val]


def as_str_dict(raw: object) -> dict[str, object]:
    if not is_obj_dict(raw):
        return {}
    return {str(k): v for k, v in raw.items()}


def _parse_nodes_map(nodes_raw: object) -> dict[str, dict[str, object]]:
    if not is_obj_dict(nodes_raw):
        return {}
    return {str(k): as_str_dict(v) for k, v in nodes_raw.items() if is_obj_dict(v)}


def _parse_classes_list(classes_raw: object) -> list[dict[str, object]]:
    if not is_obj_list(classes_raw):
        return []
    return [as_str_dict(c) for c in classes_raw if is_obj_dict(c)]


def load_tree_data(tree_path: Path) -> tuple[str, list[dict[str, object]], dict[str, dict[str, object]]]:
    if not tree_path.exists():
        raise FileNotFoundError(
            f"Passive tree data not found at {tree_path}. Run `python scripts/update_tree.py`."
        )
    raw: object = json.loads(tree_path.read_text(encoding="utf-8"))
    if not is_obj_dict(raw):
        return "unknown", [], {}
    return (
        as_str(raw.get("version"), "unknown"),
        _parse_classes_list(raw.get("classes")),
        _parse_nodes_map(raw.get("nodes")),
    )


def build_ascendancy_map(classes: list[dict[str, object]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for cls_entry in classes:
        cname = as_str(cls_entry.get("name")).strip().lower()
        for asc in as_str_list(cls_entry.get("ascendancies")):
            if asc:
                mapping[asc.strip().lower()] = cname
    return mapping


def _record_single_option_id(option: object, nid: str, option_ids: dict[str, str]) -> None:
    if is_obj_dict(option) and "id" in option:
        option_ids[str(option["id"])] = nid


def _record_node_option_ids(nid: str, node: dict[str, object], option_ids: dict[str, str]) -> None:
    opts = node.get("options")
    if not is_obj_dict(opts):
        return
    for option in opts.values():
        _record_single_option_id(option, nid, option_ids)


def build_option_ids(nodes: dict[str, dict[str, object]]) -> dict[str, str]:
    option_ids: dict[str, str] = {}
    for nid, node in nodes.items():
        _record_node_option_ids(nid, node, option_ids)
    return option_ids


def _index_one_node(
    nid: str,
    node: dict[str, object],
    class_start_ids: dict[str, str],
    name_to_ids: dict[str, list[str]],
) -> None:
    for cname in as_str_list(node.get("classesStart")):
        class_start_ids[cname.strip().lower()] = nid
    name = as_str(node.get("name")).strip()
    if name and not node.get("isOnlyImage"):
        name_to_ids.setdefault(name.lower(), []).append(nid)


def index_nodes(
    nodes: dict[str, dict[str, object]],
) -> tuple[dict[str, str], dict[str, list[str]]]:
    class_start_ids: dict[str, str] = {}
    name_to_ids: dict[str, list[str]] = {}
    for nid, node in nodes.items():
        _index_one_node(nid, node, class_start_ids, name_to_ids)
    return class_start_ids, name_to_ids


def _pick_option(opts_raw: dict[object, object], base: str, asc: str) -> dict[str, object] | None:
    options = {str(k).lower(): v for k, v in opts_raw.items()}
    chosen = options.get(asc) or options.get(base)
    return as_str_dict(chosen) if is_obj_dict(chosen) else None


def _resolve_node_option(nid: str, node: dict[str, object], base: str, asc: str) -> dict[str, object]:
    opts_raw = node.get("options")
    if not is_obj_dict(opts_raw):
        return node
    chosen = _pick_option(opts_raw, base, asc)
    # Option IDs identify effects. Edges and allocations use the original node ID.
    return {**node, **chosen, "id": nid} if chosen is not None else node


def apply_character_options(
    base_nodes: dict[str, dict[str, object]], base: str, asc: str
) -> dict[str, dict[str, object]]:
    return {nid: _resolve_node_option(nid, node, base, asc) for nid, node in base_nodes.items()}


def _record_single_num_stat(
    clean: str,
    raw_line: str,
    num: str,
    *,
    grouped: dict[str, list[float]],
    template_order: list[str],
    has_plus: set[str],
) -> None:
    template = NUMBER_TOKEN_RE.sub("{N}", clean, count=1)
    if template not in grouped:
        grouped[template] = []
        template_order.append(template)
    grouped[template].append(float(num))
    if raw_line.strip().startswith("+"):
        has_plus.add(template)


def _needs_plus_prefix(tpl: str, total: float, has_plus: set[str]) -> bool:
    return tpl.startswith("{N}") and total > 0 and tpl in has_plus


def _format_stat_total(tpl: str, total: float, has_plus: set[str]) -> str:
    formatted = str(int(total)) if total.is_integer() else f"{total:.2f}".rstrip("0").rstrip(".")
    if _needs_plus_prefix(tpl, total, has_plus):
        formatted = f"+{formatted}"
    return tpl.replace("{N}", formatted)


def _consume_stat_line(
    line: str,
    *,
    grouped: dict[str, list[float]],
    template_order: list[str],
    has_plus: set[str],
    non_numeric: list[str],
    non_numeric_seen: set[str],
) -> None:
    clean = " ".join(line.split())
    if not clean:
        return
    nums = NUMBER_TOKEN_RE.findall(clean)
    if len(nums) == 1:
        _record_single_num_stat(
            clean, line, nums[0], grouped=grouped, template_order=template_order, has_plus=has_plus
        )
    elif clean not in non_numeric_seen:
        non_numeric_seen.add(clean)
        non_numeric.append(clean)


def aggregate_stats(stat_lines: list[str]) -> list[str]:
    """Deterministically sum identical numeric passive stat templates across allocated nodes."""
    grouped: dict[str, list[float]] = {}
    template_order: list[str] = []
    has_plus: set[str] = set()
    non_numeric: list[str] = []
    non_numeric_seen: set[str] = set()

    for line in stat_lines:
        _consume_stat_line(
            line,
            grouped=grouped,
            template_order=template_order,
            has_plus=has_plus,
            non_numeric=non_numeric,
            non_numeric_seen=non_numeric_seen,
        )

    summary = [_format_stat_total(tpl, sum(grouped[tpl]), has_plus) for tpl in template_order]
    summary.extend(non_numeric)
    return summary


def is_traversable_main(nodes: dict[str, dict[str, object]], nid: str) -> bool:
    node = nodes.get(nid)
    if not node:
        return False
    blocked = bool(node.get("isOnlyImage") or node.get("ascendancyName") or node.get("isQuestReward"))
    return not blocked


_NODE_TYPE_FLAGS: tuple[tuple[str, str], ...] = (
    ("ascendancyName", "ascendancy"),
    ("isKeystone", "keystone"),
    ("isNotable", "notable"),
    ("isJewelSocket", "jewel_socket"),
    ("classesStart", "class_start"),
    ("isQuestReward", "quest_reward"),
)


def node_type(node: dict[str, object]) -> str:
    for flag, label in _NODE_TYPE_FLAGS:
        if node.get(flag):
            return label
    return "small"


def _substring_rank(node: dict[str, object]) -> int:
    if node.get("isKeystone"):
        return 0
    return 1 if node.get("isNotable") else 2


def _collect_substring_matches(
    nodes: dict[str, dict[str, object]],
    name_to_ids: dict[str, list[str]],
    key: str,
    main_tree_only: bool,
) -> list[str]:
    matches: list[tuple[int, str]] = []
    for name_lower, ids in name_to_ids.items():
        if key not in name_lower:
            continue
        _append_ranked_ids(nodes, ids, main_tree_only, matches)
    matches.sort(key=lambda pair: pair[0])
    return [nid for _, nid in matches]


def _append_ranked_ids(
    nodes: dict[str, dict[str, object]],
    ids: list[str],
    main_tree_only: bool,
    matches: list[tuple[int, str]],
) -> None:
    for nid in ids:
        if main_tree_only and not is_traversable_main(nodes, nid):
            continue
        matches.append((_substring_rank(nodes[nid]), nid))


def _filter_main_tree(
    nodes: dict[str, dict[str, object]], candidates: list[str], main_tree_only: bool
) -> list[str]:
    if not main_tree_only:
        return list(candidates)
    return [nid for nid in candidates if is_traversable_main(nodes, nid)]


def candidate_ids(
    nodes: dict[str, dict[str, object]],
    name_to_ids: dict[str, list[str]],
    query: str,
    main_tree_only: bool = True,
) -> list[str]:
    """Node ids a name can mean: exact name first, else substring matches (keystones, then notables)."""
    key = query.strip().lower()
    exact = name_to_ids.get(key)
    candidates = exact if exact else _collect_substring_matches(nodes, name_to_ids, key, main_tree_only)
    return _filter_main_tree(nodes, candidates, main_tree_only)


def bfs_distances_from_set(nodes: dict[str, dict[str, object]], sources: set[str]) -> dict[str, int]:
    dists: dict[str, int] = {s: 0 for s in sources}
    queue: deque[str] = deque(sources)
    while queue:
        curr = queue.popleft()
        next_d = dists[curr] + 1
        _expand_distance_neighbors(nodes, curr, next_d, dists=dists, queue=queue)
    return dists


def _expand_distance_neighbors(
    nodes: dict[str, dict[str, object]],
    curr: str,
    next_d: int,
    *,
    dists: dict[str, int],
    queue: deque[str],
) -> None:
    for nb in as_str_list(nodes[curr].get("neighbors")):
        if nb not in dists and is_traversable_main(nodes, nb):
            dists[nb] = next_d
            queue.append(nb)


def _reconstruct_path(parent: dict[str, str | None], target_id: str) -> list[str]:
    path: list[str] = []
    node: str | None = target_id
    while node is not None:
        path.append(node)
        node = parent[node]
    path.reverse()
    return path


def _init_path_search(sources: set[str]) -> tuple[dict[str, str | None], deque[str]]:
    # Sorted: a set's order changes between runs, and equally short routes must not
    parent: dict[str, str | None] = {s: None for s in sources}
    return parent, deque(sorted(sources))


def shortest_path_from_set(
    nodes: dict[str, dict[str, object]], sources: set[str], target_id: str
) -> list[str] | None:
    if target_id in sources:
        return [target_id]
    parent, queue = _init_path_search(sources)
    while queue:
        found = _expand_path_neighbors(nodes, queue.popleft(), target_id, parent=parent, queue=queue)
        if found is not None:
            return found
    return None


def _can_expand_path_node(
    nodes: dict[str, dict[str, object]], nb: str, parent: dict[str, str | None]
) -> bool:
    return nb not in parent and is_traversable_main(nodes, nb)


def _expand_path_neighbors(
    nodes: dict[str, dict[str, object]],
    curr: str,
    target_id: str,
    *,
    parent: dict[str, str | None],
    queue: deque[str],
) -> list[str] | None:
    for nb in as_str_list(nodes[curr].get("neighbors")):
        if not _can_expand_path_node(nodes, nb, parent):
            continue
        parent[nb] = curr
        if nb == target_id:
            return _reconstruct_path(parent, nb)
        queue.append(nb)
    return None


def _tokenize(text: str | None) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "") if len(t) >= 2]


def _matches_default_filter(node: dict[str, object], ntype: str) -> bool:
    if ntype != "ascendancy":
        return True
    return bool(node.get("isNotable") or node.get("isKeystone"))


def _matches_node_filter(
    node: dict[str, object],
    ntype: str,
    node_type_filter: str,
    asc_filter: str | None,
) -> bool:
    if asc_filter:
        return asc_filter in as_str(node.get("ascendancyName")).lower()
    if node_type_filter == "all":
        return _matches_default_filter(node, ntype)
    return ntype == node_type_filter if node_type_filter in _ALLOWED_NODE_TYPES else True


def _sum_token_weight(tokens: list[str], haystack: str, weight: int) -> int:
    return sum(weight for tok in tokens if tok in haystack)


def _score_tokens(tokens: list[str], haystack_name: str, haystack_stats: str) -> int | None:
    if not tokens:
        return 1
    haystack_all = f"{haystack_name} {haystack_stats}"
    if not all(tok in haystack_all for tok in tokens):
        return None
    return _sum_token_weight(tokens, haystack_name, 4) + _sum_token_weight(tokens, haystack_stats, 2)


def _set_if_present(entry: dict[str, object], key: str, value: object) -> None:
    if value:
        entry[key] = value


def _build_search_entry(
    nid: str,
    node: dict[str, object],
    ntype: str,
    dist: int,
    *,
    has_origin: bool,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "id": nid,
        "name": as_str(node.get("name")),
        "type": ntype,
        "stats": as_any_str_list(node.get("stats")),
    }
    _set_if_present(entry, "ascendancy", node.get("ascendancyName"))
    if has_origin and dist < 9999:
        entry["points_from_start"] = dist
    _set_if_present(entry, "reminder", node.get("reminderText"))
    return entry


def _eligible_search_node(
    node: dict[str, object], node_type_filter: str, asc_filter: str | None
) -> str | None:
    if node.get("isOnlyImage") or node.get("classesStart"):
        return None
    ntype = node_type(node)
    return ntype if _matches_node_filter(node, ntype, node_type_filter, asc_filter) else None


def _search_node_score(
    name: str, stats: list[str], tokens: list[str], ntype: str
) -> int | None:
    if not name and not stats:
        return None
    token_score = _score_tokens(tokens, name.lower(), " ".join(stats).lower())
    if token_score is None:
        return None
    return token_score + _TYPE_SCORE_BOOST.get(ntype, 0)


def _score_search_candidate(
    nid: str,
    node: dict[str, object],
    *,
    tokens: list[str],
    node_type_filter: str,
    asc_filter: str | None,
    origin_dists: dict[str, int],
    has_origin: bool,
) -> tuple[int, int, str, dict[str, object]] | None:
    ntype = _eligible_search_node(node, node_type_filter, asc_filter)
    if ntype is None:
        return None
    name = as_str(node.get("name"))
    score = _search_node_score(name, as_any_str_list(node.get("stats")), tokens, ntype)
    if score is None:
        return None
    dist = origin_dists.get(nid, 9999) if has_origin else 9999
    return (-score, dist, name, _build_search_entry(nid, node, ntype, dist, has_origin=has_origin))


def _format_search_results(
    scored: list[tuple[int, int, str, dict[str, object]]], limit: int
) -> list[dict[str, object]]:
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored[:limit]]


def run_search(
    nodes: dict[str, dict[str, object]],
    version: str,
    origin_dists: dict[str, int],
    *,
    query: str | None,
    node_type_filter: str,
    class_origin: str | None,
    ascendancy: str | None,
    limit: int,
    has_origin: bool,
) -> dict[str, object]:
    capped_limit = max(1, min(limit, 25))
    tokens = _tokenize(query)
    asc_filter = ascendancy.strip().lower() if ascendancy else None
    scored: list[tuple[int, int, str, dict[str, object]]] = []
    for nid, node in nodes.items():
        hit = _score_search_candidate(
            nid,
            node,
            tokens=tokens,
            node_type_filter=node_type_filter,
            asc_filter=asc_filter,
            origin_dists=origin_dists,
            has_origin=has_origin,
        )
        if hit is not None:
            scored.append(hit)
    return {
        "tree_version": version,
        "query": query,
        "node_type": node_type_filter,
        "class_origin": class_origin,
        "ascendancy": ascendancy,
        "total_matches": len(scored),
        "results": _format_search_results(scored, capped_limit),
    }


def path_entry(nodes: dict[str, dict[str, object]], nid: str, order: int) -> dict[str, object]:
    node = nodes[nid]
    return {
        "order": order,
        "id": nid,
        "name": as_str(node.get("name")),
        "type": node_type(node),
        "stats": as_any_str_list(node.get("stats")),
    }


def route_stats(nodes: dict[str, dict[str, object]], node_ids: list[str]) -> dict[str, object]:
    all_stat_lines: list[str] = []
    notables_on_path: list[dict[str, object]] = []
    jewel_sockets = 0
    for nid in node_ids:
        node = nodes[nid]
        stats = as_any_str_list(node.get("stats"))
        all_stat_lines.extend(stats)
        ntype = node_type(node)
        if ntype in _KEYSTONE_OR_NOTABLE:
            notables_on_path.append({"name": node.get("name"), "type": ntype, "stats": stats})
        elif ntype == "jewel_socket":
            jewel_sockets += 1
    return {
        "notables_and_keystones_on_path": notables_on_path,
        "jewel_sockets_on_path": jewel_sockets,
        "aggregated_stats": aggregate_stats(all_stat_lines),
    }


def _is_shorter_path(candidate: list[str] | None, best_path: list[str] | None) -> bool:
    if candidate is None:
        return False
    return best_path is None or len(candidate) < len(best_path)


def _nearest_target(
    nodes: dict[str, dict[str, object]], allocated: set[str], remaining: list[tuple[str, str]]
) -> tuple[int, list[str] | None]:
    best_idx = -1
    best_path: list[str] | None = None
    for idx, (_tname, tid) in enumerate(remaining):
        candidate = shortest_path_from_set(nodes, allocated, tid)
        if _is_shorter_path(candidate, best_path):
            best_path = candidate
            best_idx = idx
    return best_idx, best_path


def _new_path_nodes(best_path: list[str], allocated: set[str]) -> list[str]:
    return [nid for nid in best_path if nid not in allocated]


def _unreachable_labels(pending: list[tuple[str, str]]) -> list[str]:
    return [f"{tname} (unreachable)" for tname, _ in pending]


def _extend_route_step(
    nodes: dict[str, dict[str, object]],
    pending: list[tuple[str, str]],
    best_idx: int,
    best_path: list[str],
    *,
    allocated: set[str],
    ordered_new: list[str],
) -> dict[str, object]:
    tname, tid = pending.pop(best_idx)
    new_nodes = _new_path_nodes(best_path, allocated)
    already = tid in allocated
    allocated.update(new_nodes)
    ordered_new.extend(new_nodes)
    return _step_summary(nodes[tid], tname, len(new_nodes), already=already)


def route_to_targets(
    nodes: dict[str, dict[str, object]],
    sources: set[str],
    remaining: list[tuple[str, str]],
) -> tuple[list[dict[str, object]], list[str], list[str]]:
    """Greedy nearest-target-first routing from a set of taken nodes."""
    allocated = set(sources)
    pending = list(remaining)
    steps: list[dict[str, object]] = []
    ordered_new: list[str] = []
    unreachable: list[str] = []
    while pending:
        best_idx, best_path = _nearest_target(nodes, allocated, pending)
        if best_idx == -1 or best_path is None:
            unreachable.extend(_unreachable_labels(pending))
            break
        steps.append(
            _extend_route_step(nodes, pending, best_idx, best_path, allocated=allocated, ordered_new=ordered_new)
        )
    return steps, ordered_new, unreachable


def _step_summary(
    target_node: dict[str, object], tname: str, additional: int, *, already: bool
) -> dict[str, object]:
    step: dict[str, object] = {
        "target": target_node.get("name", tname),
        "type": node_type(target_node),
        "additional_points": additional,
        "stats": as_any_str_list(target_node.get("stats")),
    }
    if already:
        step["already_allocated"] = True
    return step


def _tokens_match_node(node: dict[str, object], stats: list[str], tokens: list[str]) -> bool:
    if not tokens:
        return True
    haystack = f"{as_str(node.get('name')).lower()} {' '.join(stats).lower()}"
    return all(tok in haystack for tok in tokens)


def _nearby_node_type(node: dict[str, object], dist: int, max_distance: int) -> str | None:
    if dist == 0 or dist > max_distance:
        return None
    ntype = node_type(node)
    return ntype if ntype in _KEYSTONE_OR_NOTABLE else None


def _nearby_candidate(
    nodes: dict[str, dict[str, object]],
    nid: str,
    dist: int,
    *,
    max_distance: int,
    tokens: list[str],
) -> tuple[int, int, str, dict[str, object]] | None:
    node = nodes[nid]
    ntype = _nearby_node_type(node, dist, max_distance)
    if ntype is None:
        return None
    stats = as_any_str_list(node.get("stats"))
    if not _tokens_match_node(node, stats, tokens):
        return None
    rank = 0 if ntype == "keystone" else 1
    entry: dict[str, object] = {
        "name": node.get("name"),
        "type": ntype,
        "distance_points": dist,
        "stats": stats,
    }
    return (dist, rank, as_str(node.get("name")), entry)


def nearby_from(
    nodes: dict[str, dict[str, object]],
    dists: dict[str, int],
    max_distance: int,
    stat_filter: str | None,
) -> list[dict[str, object]]:
    tokens = _tokenize(stat_filter)
    nearby: list[tuple[int, int, str, dict[str, object]]] = []
    for nid, dist in dists.items():
        hit = _nearby_candidate(nodes, nid, dist, max_distance=max_distance, tokens=tokens)
        if hit is not None:
            nearby.append(hit)
    nearby.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in nearby]


class _SummaryAccumulator:
    def __init__(self, chosen: dict[str, str]) -> None:
        self.chosen = chosen
        self.ascendancy: list[dict[str, object]] = []
        self.keystones: list[dict[str, object]] = []
        self.notables: list[dict[str, object]] = []
        self.small_counts: dict[str, int] = {}
        self.all_stats: list[str] = []
        self.small_stats: list[str] = []
        self.jewel_sockets = 0
        self.unknown = 0
        self.passive_points = 0
        self.ascendancy_points = 0
        self.seen: set[str] = set()

    def _count_point(self, kind: str, node: dict[str, object]) -> None:
        if kind == "ascendancy":
            if not node.get("isAscendancyStart"):
                self.ascendancy_points += 1
        elif kind != "quest_reward":
            self.passive_points += 1

    def add_node(self, nid: str, node: dict[str, object]) -> None:
        kind = node_type(node)
        if kind == "class_start":
            return
        self._count_point(kind, node)
        stats = as_any_str_list(node.get("stats"))
        if nid in self.chosen:
            stats = [st.replace("any Attribute", self.chosen[nid]) for st in stats]
        entry: dict[str, object] = {"id": nid, "name": as_str(node.get("name")), "stats": stats}
        self._record_by_kind(kind, node, entry, stats)

    def _record_ascendancy(
        self, node: dict[str, object], entry: dict[str, object], stats: list[str]
    ) -> None:
        if stats:
            self.ascendancy.append({**entry, "ascendancy": as_str(node.get("ascendancyName"))})
            self.all_stats.extend(stats)

    def _record_main_kind(
        self, kind: str, entry: dict[str, object], stats: list[str]
    ) -> None:
        self.all_stats.extend(stats)
        if kind == "keystone":
            self.keystones.append(entry)
        elif kind == "notable":
            self.notables.append(entry)
        else:
            label = as_str(entry["name"]) or "Passive"
            self.small_counts[label] = self.small_counts.get(label, 0) + 1
            self.small_stats.extend(stats)

    def _record_by_kind(
        self, kind: str, node: dict[str, object], entry: dict[str, object], stats: list[str]
    ) -> None:
        if kind == "jewel_socket":
            self.jewel_sockets += 1
            return
        if kind == "ascendancy":
            self._record_ascendancy(node, entry, stats)
            return
        self._record_main_kind(kind, entry, stats)

    def to_dict(self) -> dict[str, object]:
        small = [
            {"name": k, "count": v}
            for k, v in sorted(self.small_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {
            "total": len(self.seen),
            "passive_points": self.passive_points,
            "ascendancy_points": self.ascendancy_points,
            "ascendancy": self.ascendancy,
            "keystones": self.keystones,
            "notables": self.notables,
            "small": small,
            "small_totals": aggregate_stats(self.small_stats),
            "totals": aggregate_stats(self.all_stats),
            "jewel_sockets": self.jewel_sockets,
            "unknown": self.unknown,
        }


def _record_attr_ids(
    chosen: dict[str, str], option_ids: dict[str, str], ids: list[str], label: str
) -> None:
    for nid in ids:
        chosen[option_ids.get(str(nid), str(nid))] = label


def build_attribute_choices(
    option_ids: dict[str, str], attribute_overrides: dict[str, list[str]] | None
) -> dict[str, str]:
    chosen: dict[str, str] = {}
    for key, ids in (attribute_overrides or {}).items():
        label = _ATTR_LABELS.get(key)
        if label is not None:
            _record_attr_ids(chosen, option_ids, ids, label)
    return chosen


def summarize_allocated_nodes(
    nodes: dict[str, dict[str, object]],
    option_ids: dict[str, str],
    selected_ids: list[str],
    attribute_overrides: dict[str, list[str]] | None,
) -> dict[str, object]:
    acc = _SummaryAccumulator(build_attribute_choices(option_ids, attribute_overrides))
    for raw in selected_ids:
        nid = option_ids.get(str(raw), str(raw))
        if nid in acc.seen:
            continue
        acc.seen.add(nid)
        node = nodes.get(nid)
        if node is None:
            acc.unknown += 1
            continue
        acc.add_node(nid, node)
    return acc.to_dict()
