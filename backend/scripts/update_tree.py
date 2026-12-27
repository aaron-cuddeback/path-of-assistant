"""Download the latest PoE 2 passive skill tree from PathOfBuilding-PoE2 and convert to JSON.

Usage:
    python scripts/update_tree.py [version]
Example:
    python scripts/update_tree.py 1_0
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections.abc import Mapping
from pathlib import Path

import httpx

DEFAULT_VERSION = "1_0"
RAW_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/dev/"
    "src/TreeData/{version}/tree.lua"
)
OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "tree.json"

_LUA_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_DEFAULT_ORBIT_RADII = [0, 82, 162, 335, 493, 662, 846, 251, 1080, 1322]
_DEFAULT_SKILLS_PER_ORBIT = [1, 12, 24, 24, 72, 72, 72, 24, 72, 144]

type LuaValue = dict[str, "LuaValue"] | list["LuaValue"] | str | int | float | bool | None


class LuaTableParser:
    """Fast recursive-descent parser for PathOfBuilding's Lua data tables."""

    def __init__(self, src: str) -> None:
        self.src = src
        self.n = len(src)
        self.pos = 0

    def _skip_ws(self) -> None:
        while self.pos < self.n:
            ch = self.src[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
            elif ch == "-" and self.pos + 1 < self.n and self.src[self.pos + 1] == "-":
                nl = self.src.find("\n", self.pos)
                self.pos = self.n if nl == -1 else nl + 1
            else:
                break

    def parse(self) -> LuaValue:
        self._skip_ws()
        if self.src.startswith("return", self.pos):
            self.pos += 6
        return self._parse_value()

    def _parse_value(self) -> LuaValue:
        self._skip_ws()
        ch = self.src[self.pos]
        if ch == "{":
            return self._parse_table()
        if ch in ('"', "'"):
            return self._parse_string()
        if ch == "-" or ch.isdigit():
            return self._parse_number()
        for literal, length, result in (("true", 4, True), ("false", 5, False), ("nil", 3, None)):
            if self.src.startswith(literal, self.pos):
                self.pos += length
                return result
        raise ValueError(f"Unexpected token at pos {self.pos}: {self.src[self.pos:self.pos + 30]!r}")

    def _parse_string(self) -> str:
        quote = self.src[self.pos]
        self.pos += 1
        out: list[str] = []
        mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
        while self.pos < self.n:
            ch = self.src[self.pos]
            if ch == "\\":
                self.pos += 1
                esc = self.src[self.pos]
                out.append(mapping.get(esc, esc))
                self.pos += 1
            elif ch == quote:
                self.pos += 1
                return "".join(out)
            else:
                out.append(ch)
                self.pos += 1
        raise ValueError("Unterminated string")

    def _parse_number(self) -> int | float:
        match = _LUA_NUM_RE.match(self.src, self.pos)
        if not match:
            raise ValueError(f"Expected Lua number at pos {self.pos}")
        self.pos = match.end()
        token = match.group(0)
        return float(token) if any(c in token for c in ".eE") else int(token)

    def _parse_ident(self) -> str:
        start = self.pos
        while self.pos < self.n and (self.src[self.pos].isalnum() or self.src[self.pos] == "_"):
            self.pos += 1
        return self.src[start : self.pos]

    def _expect_char(self, expected: str) -> None:
        self._skip_ws()
        if self.pos >= self.n or self.src[self.pos] != expected:
            raise ValueError(f"Expected {expected!r} at pos {self.pos}")
        self.pos += 1

    def _parse_bracket_entry(self, auto_idx: int) -> tuple[LuaValue, LuaValue, int, bool]:
        self.pos += 1
        key = self._parse_value()
        self._expect_char("]")
        self._expect_char("=")
        val = self._parse_value()
        if key == auto_idx:
            return key, val, auto_idx + 1, False
        return key, val, auto_idx, True

    def _parse_ident_or_item(self, auto_idx: int) -> tuple[LuaValue, LuaValue, int, bool]:
        saved = self.pos
        ident = self._parse_ident()
        self._skip_ws()
        if ident and self.pos < self.n and self.src[self.pos] == "=":
            self.pos += 1
            return ident, self._parse_value(), auto_idx, True
        self.pos = saved
        return auto_idx, self._parse_value(), auto_idx + 1, False

    def _parse_next_table_entry(self, auto_idx: int) -> tuple[LuaValue, LuaValue, int, bool]:
        if self.src[self.pos] == "[":
            return self._parse_bracket_entry(auto_idx)
        return self._parse_ident_or_item(auto_idx)

    def _skip_optional_comma(self) -> None:
        self._skip_ws()
        if self.pos < self.n and self.src[self.pos] in ",;":
            self.pos += 1

    def _parse_table(self) -> dict[str, LuaValue] | list[LuaValue]:
        self.pos += 1  # skip '{'
        entries: list[tuple[LuaValue, LuaValue]] = []
        auto_idx = 1
        is_dict = False

        while True:
            self._skip_ws()
            if self.pos >= self.n:
                raise ValueError("Unterminated table")
            if self.src[self.pos] == "}":
                self.pos += 1
                break
            key, val, auto_idx, non_seq = self._parse_next_table_entry(auto_idx)
            if non_seq:
                is_dict = True
            entries.append((key, val))
            self._skip_optional_comma()

        return {str(k): v for k, v in entries} if is_dict else [v for _, v in entries]


_STRAY_NEWLINE_RE = re.compile(r"^n(?=[A-Z])")
_NEGATIVE_INCREASE_RE = re.compile(r"^-(\d+(?:\.\d+)?%) increased\b")
_GEM_QUALITY_TEXT_RE = re.compile(r"(Spirit Reservation Efficiency)$")


def _clean_stat(line: str) -> str:
    """Undo three slips of PoB2's exporter: a blank line left as a leading "n", "-20% increased", and
    the gem quality wording of spirit reservation (on the tree the game writes "... of Skills")."""
    line = _NEGATIVE_INCREASE_RE.sub(r"\1 reduced", _STRAY_NEWLINE_RE.sub("", line))
    return _GEM_QUALITY_TEXT_RE.sub(r"\1 of Skills", line)


def _regroup(new: list[str], old: list[str]) -> list[str]:
    """Put the lines of one stat together again where the previous file had them as one text.

    PoB2 exports every line on its own, but the game's translations are keyed by the whole stat.
    """
    if sum(len(_text_lines(stat)) for stat in old) != len(new):
        return new
    out: list[str] = []
    rest = iter(new)
    for stat in old:
        lines = [next(rest) for _ in _text_lines(stat)]
        # Same words: the old text, which also keeps blank lines
        out.append(stat if lines == _text_lines(stat) else "\n".join(lines))
    return out


def _text_lines(stat: str) -> list[str]:
    return [line for line in stat.split("\n") if line.strip()]


def _merge_single_option(
    options: dict[str, dict[str, object]],
    key: str,
    old_option: dict[str, object],
    node: Mapping[str, object],
) -> None:
    if key in options:
        cur = options[key]
        cur_stats = cur.get("stats")
        old_stats = old_option.get("stats")
        if isinstance(cur_stats, list):
            old_list = [str(s) for s in old_stats] if isinstance(old_stats, list) else []
            cur["stats"] = _regroup([str(s) for s in cur_stats], old_list)
    elif "id" in old_option:
        # The default class now has the node's own text
        options[key] = {**old_option, "name": node["name"], "stats": node["stats"]}


def _merge_one_node_from_previous(node: dict[str, object], old: Mapping[str, object]) -> None:
    old_stats_raw = old.get("stats")
    old_stats = [str(s) for s in old_stats_raw] if isinstance(old_stats_raw, list) else []
    cur_stats_raw = node.get("stats")
    cur_stats = [str(s) for s in cur_stats_raw] if isinstance(cur_stats_raw, list) else []
    node["stats"] = _regroup(cur_stats, old_stats)

    raw_old_opts = old.get("options")
    if not isinstance(raw_old_opts, dict) or not raw_old_opts:
        return
    options = node.setdefault("options", {})
    if not isinstance(options, dict):
        return
    for key, old_opt in raw_old_opts.items():
        if isinstance(old_opt, dict):
            _merge_single_option(options, str(key), old_opt, node)


def merge_previous(tree: dict[str, object], previous: Mapping[str, object]) -> dict[str, object]:
    """Keep what the previous file knows and PoB2's export leaves out.

    That is which lines belong to one stat, and the effect ids of the class a node belongs to by
    default: other tools still write those ids, and ``canonical_id`` maps them to the node.
    """
    old_nodes = previous.get("nodes")
    tree_nodes = tree.get("nodes")
    if not isinstance(old_nodes, dict) or not isinstance(tree_nodes, dict):
        return tree
    for nid, node in tree_nodes.items():
        old = old_nodes.get(nid)
        if isinstance(old, dict) and isinstance(node, dict):
            _merge_one_node_from_previous(node, old)
    return tree


def _values_seq(container: object) -> list[object]:
    if isinstance(container, dict):
        return list(container.values())
    if isinstance(container, list):
        return container
    return []


def _extract_ascendancy_names(cdata: Mapping[str, object]) -> list[str]:
    return [
        str(a["name"])
        for a in _values_seq(cdata.get("ascendancies"))
        if isinstance(a, dict) and a.get("name")
    ]


def _normalize_classes(raw_classes: object) -> list[dict[str, object]]:
    if isinstance(raw_classes, dict):
        pairs: list[tuple[int | str, object]] = [
            (int(idx) if str(idx).isdigit() else str(idx), cdata) for idx, cdata in raw_classes.items()
        ]
    elif isinstance(raw_classes, list):
        pairs = list(enumerate(raw_classes))
    else:
        return []
    return [
        {
            "index": idx,
            "name": cdata.get("name", ""),
            "integerId": cdata.get("integerId"),
            "ascendancies": _extract_ascendancy_names(cdata),
        }
        for idx, cdata in pairs
        if isinstance(cdata, dict)
    ]


def _get_orbit_val(arr: object, idx: int, default: float) -> float:
    if isinstance(arr, list) and 0 <= idx < len(arr):
        val = arr[idx]
        return float(val) if isinstance(val, (int, float)) else default
    if isinstance(arr, dict):
        for k in (str(idx), str(idx + 1)):
            if k in arr and isinstance(arr[k], (int, float)):
                return float(arr[k])
    return default


def _resolve_group_coords(raw_groups: object, grp_id: object) -> tuple[float, float] | None:
    if grp_id is None:
        return None
    grp: object = None
    if isinstance(raw_groups, dict):
        grp = raw_groups.get(str(grp_id))
    elif isinstance(raw_groups, list):
        g_idx = int(str(grp_id))
        if 0 < g_idx <= len(raw_groups):
            grp = raw_groups[g_idx - 1]
    if not isinstance(grp, dict) or "x" not in grp or "y" not in grp:
        return None
    return float(grp["x"]), float(grp["y"])


def _compute_xy(
    node_dict: Mapping[str, object],
    raw_groups: object,
    orbit_radii: object,
    skills_per_orbit: object,
) -> tuple[float | None, float | None]:
    coords = _resolve_group_coords(raw_groups, node_dict.get("group"))
    if coords is None:
        return None, None
    gx, gy = coords
    orbit = int(str(node_dict.get("orbit") or 0))
    orbit_idx = int(str(node_dict.get("orbitIndex") or 0))
    radius = _get_orbit_val(orbit_radii, orbit, 0.0)
    per_orbit = _get_orbit_val(skills_per_orbit, orbit, 1.0)
    if radius == 0.0 or per_orbit <= 1:
        return round(gx, 1), round(gy, 1)
    angle = (2.0 * math.pi * orbit_idx) / per_orbit
    return round(gx + radius * math.sin(angle), 1), round(gy - radius * math.cos(angle), 1)


def _extract_node_neighbors(n: Mapping[str, object]) -> set[str]:
    neighbors: set[str] = set()
    for c in _values_seq(n.get("connections")):
        if isinstance(c, dict) and "id" in c:
            neighbors.add(str(c["id"]))
        elif isinstance(c, (int, str)):
            neighbors.add(str(c))
    for field in ("out", "in"):
        for v in _values_seq(n.get(field)):
            neighbors.add(str(v))
    return neighbors


def _normalize_switchable_options(raw_options: object) -> dict[str, dict[str, object]]:
    if not isinstance(raw_options, dict):
        return {}
    out: dict[str, dict[str, object]] = {}
    for key, option in raw_options.items():
        if not isinstance(option, dict):
            continue
        cleaned = {k: v for k, v in option.items() if k != "nodeOverlay"}
        if "stats" in option and isinstance(option["stats"], list):
            cleaned["stats"] = [_clean_stat(str(s)) for s in option["stats"]]
        out[str(key)] = cleaned
    return out


def _list_or_empty(val: object) -> object:
    return val if val else []


def _normalize_single_node(
    node_id: str,
    n: Mapping[str, object],
    xy: tuple[float | None, float | None],
) -> dict[str, object]:
    stats = [_clean_stat(str(s)) for s in _values_seq(n.get("stats")) if s]
    asc_raw = n.get("ascendancyName")
    entry: dict[str, object] = {
        "id": node_id,
        "name": str(n.get("name") or ""),
        "stats": stats,
        "x": xy[0],
        "y": xy[1],
        "isKeystone": bool(n.get("isKeystone")),
        "isNotable": bool(n.get("isNotable")),
        "isJewelSocket": bool(n.get("isJewelSocket")),
        "isAscendancyStart": bool(n.get("isAscendancyStart")),
        "ascendancyName": asc_raw if asc_raw else None,
        "classStartIndex": n.get("classStartIndex"),
        "classesStart": _list_or_empty(n.get("classesStart")),
        "isOnlyImage": bool(n.get("isOnlyImage")),
        "isMultipleChoice": bool(n.get("isMultipleChoice")),
        "isMultipleChoiceOption": bool(n.get("isMultipleChoiceOption")),
        "reminderText": _list_or_empty(n.get("reminderText")),
    }
    if n.get("isSwitchable"):
        opts = _normalize_switchable_options(n.get("options"))
        if opts:
            entry["options"] = opts
    if n.get("isQuestReward"):
        entry["isQuestReward"] = True
    return entry


def _iter_raw_node_pairs(raw_nodes: object) -> list[tuple[str, dict[str, object]]]:
    if isinstance(raw_nodes, dict):
        return [(str(k), v) for k, v in raw_nodes.items() if isinstance(v, dict)]
    return [(str(i), v) for i, v in enumerate(_values_seq(raw_nodes)) if isinstance(v, dict)]


def _extract_orbit_tables(raw: Mapping[str, object]) -> tuple[object, object]:
    constants = raw.get("constants")
    const_dict = constants if isinstance(constants, dict) else {}
    radii = const_dict.get("orbitRadii") or _DEFAULT_ORBIT_RADII
    per_orbit = const_dict.get("skillsPerOrbit") or _DEFAULT_SKILLS_PER_ORBIT
    return radii, per_orbit


def normalize_tree(raw: Mapping[str, object], version: str) -> dict[str, object]:
    classes = _normalize_classes(raw.get("classes", {}))
    raw_groups = raw.get("groups") or {}
    orbit_radii, skills_per_orbit = _extract_orbit_tables(raw)

    nodes: dict[str, dict[str, object]] = {}
    adjacency: dict[str, set[str]] = {}
    for key, n in _iter_raw_node_pairs(raw.get("nodes", {})):
        node_id = str(n.get("skill", key))
        neighbors = _extract_node_neighbors(n)
        adjacency.setdefault(node_id, set()).update(neighbors)
        for nb in neighbors:
            adjacency.setdefault(nb, set()).add(node_id)
        xy = _compute_xy(n, raw_groups, orbit_radii, skills_per_orbit)
        nodes[node_id] = _normalize_single_node(node_id, n, xy)

    for nid, node in nodes.items():
        node["neighbors"] = sorted(nb for nb in adjacency.get(nid, set()) if nb in nodes)

    return {
        "version": version,
        "classes": classes,
        "nodes": nodes,
    }


def _count_truthy_field(items: list[dict[str, object]], field: str) -> int:
    return sum(1 for item in items if item.get(field))


def _print_tree_summary(normalized: Mapping[str, object]) -> None:
    raw_nodes = normalized.get("nodes")
    nodes = [v for v in _values_seq(raw_nodes) if isinstance(v, dict)]
    keystones = _count_truthy_field(nodes, "isKeystone")
    notables = _count_truthy_field(nodes, "isNotable")
    asc_nodes = _count_truthy_field(nodes, "ascendancyName")
    with_edges = _count_truthy_field(nodes, "neighbors")
    print(
        f"Saved {OUT_PATH} ({OUT_PATH.stat().st_size / 1024:.1f} KB): "
        f"{len(nodes)} nodes ({keystones} Keystones, {notables} Notables, "
        f"{asc_nodes} Ascendancy, {with_edges} with graph edges)."
    )
    cls_names = [c.get("name") for c in _values_seq(normalized.get("classes")) if isinstance(c, dict)]
    print("Classes:", cls_names)


def main() -> None:
    version = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_VERSION
    url = RAW_URL_TEMPLATE.format(version=version)
    print(f"Downloading PoE 2 tree ({version}) from {url} ...")
    resp = httpx.get(url, headers={"User-Agent": "PoE2BuildAssistant/1.0"}, timeout=60.0)
    resp.raise_for_status()
    print(f"Downloaded {len(resp.text):,} bytes. Parsing Lua table...")

    raw = LuaTableParser(resp.text).parse()
    if not isinstance(raw, dict):
        raise ValueError("Top-level PoB2 tree Lua table must be a dict")
    normalized = normalize_tree(raw, version)
    if OUT_PATH.exists():
        previous = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        if isinstance(previous, dict) and previous.get("version") == version:
            normalized = merge_previous(normalized, previous)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(normalized, ensure_ascii=False), encoding="utf-8")
    _print_tree_summary(normalized)


if __name__ == "__main__":
    main()
