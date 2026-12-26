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
from pathlib import Path
from typing import Any

import httpx

DEFAULT_VERSION = "1_0"
RAW_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/dev/"
    "src/TreeData/{version}/tree.lua"
)
OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "tree.json"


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

    def parse(self) -> Any:
        self._skip_ws()
        if self.src.startswith("return", self.pos):
            self.pos += 6
        return self._parse_value()

    def _parse_value(self) -> Any:
        self._skip_ws()
        ch = self.src[self.pos]
        if ch == "{":
            return self._parse_table()
        if ch in ('"', "'"):
            return self._parse_string()
        if ch == "-" or ch.isdigit():
            return self._parse_number()
        if self.src.startswith("true", self.pos):
            self.pos += 4
            return True
        if self.src.startswith("false", self.pos):
            self.pos += 5
            return False
        if self.src.startswith("nil", self.pos):
            self.pos += 3
            return None
        raise ValueError(f"Unexpected token at pos {self.pos}: {self.src[self.pos:self.pos+30]!r}")

    def _parse_string(self) -> str:
        quote = self.src[self.pos]
        self.pos += 1
        out: list[str] = []
        while self.pos < self.n:
            ch = self.src[self.pos]
            if ch == "\\":
                self.pos += 1
                esc = self.src[self.pos]
                mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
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
        start = self.pos
        if self.src[self.pos] == "-":
            self.pos += 1
        is_float = False
        while self.pos < self.n and (self.src[self.pos].isdigit() or self.src[self.pos] in ".eE+-"):
            if self.src[self.pos] in ".eE":
                is_float = True
            if self.src[self.pos] in "+-" and self.src[self.pos - 1] not in "eE":
                break
            self.pos += 1
        token = self.src[start : self.pos]
        return float(token) if is_float else int(token)

    def _parse_ident(self) -> str:
        start = self.pos
        while self.pos < self.n and (self.src[self.pos].isalnum() or self.src[self.pos] == "_"):
            self.pos += 1
        return self.src[start : self.pos]

    def _parse_table(self) -> dict[Any, Any] | list[Any]:
        self.pos += 1  # skip '{'
        entries: list[tuple[Any, Any]] = []
        auto_idx = 1
        has_non_seq_key = False

        while True:
            self._skip_ws()
            if self.pos >= self.n:
                raise ValueError("Unterminated table")
            if self.src[self.pos] == "}":
                self.pos += 1
                break

            if self.src[self.pos] == "[":
                self.pos += 1
                key = self._parse_value()
                self._skip_ws()
                if self.src[self.pos] != "]":
                    raise ValueError(f"Expected ']' at pos {self.pos}")
                self.pos += 1
                self._skip_ws()
                if self.src[self.pos] != "=":
                    raise ValueError(f"Expected '=' at pos {self.pos}")
                self.pos += 1
                val = self._parse_value()
                if key != auto_idx:
                    has_non_seq_key = True
                else:
                    auto_idx += 1
                entries.append((key, val))
            else:
                saved = self.pos
                ident = self._parse_ident()
                self._skip_ws()
                if ident and self.pos < self.n and self.src[self.pos] == "=":
                    self.pos += 1
                    val = self._parse_value()
                    has_non_seq_key = True
                    entries.append((ident, val))
                else:
                    self.pos = saved
                    val = self._parse_value()
                    entries.append((auto_idx, val))
                    auto_idx += 1

            self._skip_ws()
            if self.pos < self.n and self.src[self.pos] in ",;":
                self.pos += 1

        if not entries:
            return []
        if not has_non_seq_key:
            return [v for _, v in entries]
        return {str(k): v for k, v in entries}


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


def merge_previous(tree: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    """Keep what the previous file knows and PoB2's export leaves out.

    That is which lines belong to one stat, and the effect ids of the class a node belongs to by
    default: other tools still write those ids, and ``canonical_id`` maps them to the node.
    """
    old_nodes = previous.get("nodes") or {}
    for nid, node in tree["nodes"].items():
        old = old_nodes.get(nid)
        if not old:
            continue
        node["stats"] = _regroup(node["stats"], old.get("stats") or [])
        for key, old_option in (old.get("options") or {}).items():
            options = node.setdefault("options", {})
            if key in options:
                if "stats" in options[key]:
                    options[key]["stats"] = _regroup(options[key]["stats"], old_option.get("stats") or [])
            elif "id" in old_option:
                # The default class now has the node's own text
                options[key] = {**old_option, "name": node["name"], "stats": node["stats"]}
    return tree


def normalize_tree(raw: dict[str, Any], version: str) -> dict[str, Any]:
    raw_classes = raw.get("classes", {})
    classes: list[dict[str, Any]] = []
    if isinstance(raw_classes, dict):
        for idx, cdata in raw_classes.items():
            if not isinstance(cdata, dict):
                continue
            ascs = []
            raw_ascs = cdata.get("ascendancies", {})
            if isinstance(raw_ascs, dict):
                ascs = [a.get("name") for a in raw_ascs.values() if isinstance(a, dict) and a.get("name")]
            elif isinstance(raw_ascs, list):
                ascs = [a.get("name") for a in raw_ascs if isinstance(a, dict) and a.get("name")]
            classes.append(
                {
                    "index": int(idx) if str(idx).isdigit() else idx,
                    "name": cdata.get("name", ""),
                    "integerId": cdata.get("integerId"),
                    "ascendancies": ascs,
                }
            )
    elif isinstance(raw_classes, list):
        for i, cdata in enumerate(raw_classes):
            if isinstance(cdata, dict):
                ascs = [
                    a.get("name")
                    for a in (cdata.get("ascendancies") or [])
                    if isinstance(a, dict) and a.get("name")
                ]
                classes.append({
                    "index": i,
                    "name": cdata.get("name", ""),
                    "integerId": cdata.get("integerId"),
                    "ascendancies": ascs,
                })

    raw_groups = raw.get("groups") or {}
    constants = raw.get("constants") or {}
    orbit_radii = constants.get("orbitRadii") or [0, 82, 162, 335, 493, 662, 846, 251, 1080, 1322]
    skills_per_orbit = constants.get("skillsPerOrbit") or [1, 12, 24, 24, 72, 72, 72, 24, 72, 144]

    def _get_orbit_val(arr: Any, idx: int, default: float) -> float:
        if isinstance(arr, list) and 0 <= idx < len(arr):
            return float(arr[idx])
        if isinstance(arr, dict):
            for k in (str(idx), str(idx + 1)):
                if k in arr:
                    return float(arr[k])
        return default

    def _compute_xy(node_dict: dict[str, Any]) -> tuple[float | None, float | None]:
        grp_id = node_dict.get("group")
        if grp_id is None:
            return None, None
        grp = (
            raw_groups.get(str(grp_id))
            if isinstance(raw_groups, dict)
            else (raw_groups[int(grp_id) - 1] if isinstance(raw_groups, list) and 0 < int(grp_id) <= len(raw_groups) else None)
        )
        if not isinstance(grp, dict) or "x" not in grp or "y" not in grp:
            return None, None
        gx, gy = float(grp["x"]), float(grp["y"])
        orbit = int(node_dict.get("orbit") or 0)
        orbit_idx = int(node_dict.get("orbitIndex") or 0)
        radius = _get_orbit_val(orbit_radii, orbit, 0.0)
        per_orbit = _get_orbit_val(skills_per_orbit, orbit, 1.0)
        if radius == 0.0 or per_orbit <= 1:
            return round(gx, 1), round(gy, 1)
        angle = (2.0 * math.pi * orbit_idx) / per_orbit
        return round(gx + radius * math.sin(angle), 1), round(gy - radius * math.cos(angle), 1)

    raw_nodes = raw.get("nodes", {})
    nodes: dict[str, dict[str, Any]] = {}
    adjacency: dict[str, set[str]] = {}

    if isinstance(raw_nodes, dict):
        items = raw_nodes.items()
    else:
        items = [(str(i), n) for i, n in enumerate(raw_nodes)]

    for key, n in items:
        if not isinstance(n, dict):
            continue
        node_id = str(n.get("skill", key))
        name = n.get("name") or ""
        stats = n.get("stats") or []
        if isinstance(stats, dict):
            stats = list(stats.values())
        stats = [_clean_stat(str(s)) for s in stats if s]

        # Extract outgoing/incoming connections (PoE 2 uses `connections` list of {id, orbit} or `out`/`in`)
        neighbors: set[str] = set()
        raw_conns = n.get("connections") or []
        if isinstance(raw_conns, dict):
            raw_conns = list(raw_conns.values())
        for c in raw_conns:
            if isinstance(c, dict) and "id" in c:
                neighbors.add(str(c["id"]))
            elif isinstance(c, (int, str)):
                neighbors.add(str(c))

        for field in ("out", "in"):
            vals = n.get(field) or []
            if isinstance(vals, dict):
                vals = list(vals.values())
            for v in vals:
                neighbors.add(str(v))

        adjacency.setdefault(node_id, set()).update(neighbors)
        for nb in neighbors:
            adjacency.setdefault(nb, set()).add(node_id)

        nx, ny = _compute_xy(n)
        nodes[node_id] = {
            "id": node_id,
            "name": name,
            "stats": stats,
            "x": nx,
            "y": ny,
            "isKeystone": bool(n.get("isKeystone")),
            "isNotable": bool(n.get("isNotable")),
            "isJewelSocket": bool(n.get("isJewelSocket")),
            "isAscendancyStart": bool(n.get("isAscendancyStart")),
            "ascendancyName": n.get("ascendancyName") or None,
            "classStartIndex": n.get("classStartIndex"),
            "classesStart": n.get("classesStart") or [],
            "isOnlyImage": bool(n.get("isOnlyImage")),
            "isMultipleChoice": bool(n.get("isMultipleChoice")),
            "isMultipleChoiceOption": bool(n.get("isMultipleChoiceOption")),
            "reminderText": n.get("reminderText") or [],
        }

        if n.get("isSwitchable") and isinstance(n.get("options"), dict):
            nodes[node_id]["options"] = {
                key: {
                    **{k: v for k, v in option.items() if k != "nodeOverlay"},
                    **({"stats": [_clean_stat(str(s)) for s in option["stats"]]} if "stats" in option else {}),
                }
                for key, option in n["options"].items()
            }
        if n.get("isQuestReward"):
            nodes[node_id]["isQuestReward"] = True

    # Attach clean bidirectional neighbor IDs (only to existing nodes)
    for nid, node in nodes.items():
        node["neighbors"] = sorted(nb for nb in adjacency.get(nid, set()) if nb in nodes)

    return {
        "version": version,
        "classes": classes,
        "nodes": nodes,
    }


def main() -> None:
    version = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_VERSION
    url = RAW_URL_TEMPLATE.format(version=version)
    print(f"Downloading PoE 2 tree ({version}) from {url} ...")
    resp = httpx.get(url, headers={"User-Agent": "PoE2BuildAssistant/1.0"}, timeout=60.0)
    resp.raise_for_status()
    print(f"Downloaded {len(resp.text):,} bytes. Parsing Lua table...")

    raw = LuaTableParser(resp.text).parse()
    normalized = normalize_tree(raw, version)
    if OUT_PATH.exists():
        previous = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        if previous.get("version") == version:
            normalized = merge_previous(normalized, previous)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(normalized, ensure_ascii=False), encoding="utf-8")

    nodes = normalized["nodes"]
    keystones = sum(1 for n in nodes.values() if n["isKeystone"])
    notables = sum(1 for n in nodes.values() if n["isNotable"])
    asc_nodes = sum(1 for n in nodes.values() if n["ascendancyName"])
    with_edges = sum(1 for n in nodes.values() if n["neighbors"])
    print(
        f"Saved {OUT_PATH} ({OUT_PATH.stat().st_size / 1024:.1f} KB): "
        f"{len(nodes)} nodes ({keystones} Keystones, {notables} Notables, "
        f"{asc_nodes} Ascendancy, {with_edges} with graph edges)."
    )
    print("Classes:", [c["name"] for c in normalized["classes"]])


if __name__ == "__main__":
    main()
