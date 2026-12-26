"""Which passives to take next, and which to refund, measured with the user's own PoB2.

``find_plan`` searches; PoB2 calculates every number (``pob_engine.try_tree``). The plan it returns was
then put into a copy of the build and calculated again from scratch (``pob_engine.apply_tree``), and
only those numbers are reported. The search is a bounded greedy one: it returns the best plan it
found, which need not be the best one there is.

Weapon sets follow PoB2's ``CanPathThroughAllocMode``: a shared passive needs a path of shared
passives, one of a weapon set may also use its own set's. Only shared passives and those of the set
PoB2 calculates with are changed, and a refunded point is only spent again in the pool it came from.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from app.item_compare import character_unavailable

GOALS = ("no_loss", "dps", "ehp")
MODES = ("next", "respec")
MAX_POINTS = 15
SHARED = 0

SEARCH_SECONDS = 15.0
MAX_EVALUATIONS = 3000
_CHUNK = 60  # variants per engine request, so an overlay compare never waits long
# How many passives a round tries: ones not measured yet, and the best of those measured before
_FIRST_CANDIDATES = 350
_NEW_CANDIDATES = 30
_KNOWN_CANDIDATES = 70
_SWAP_SIDE = 10
_CHECKS_PER_STEP = 8
_FALLBACK_PLANS = 5

# "No loss" allows for rounding only
_NO_LOSS_PCT = -0.001
# With the goal DPS (or EHP), how much of the other one may be given up at most, in percent
OTHER_STAT_FLOOR_PCT = -2.0
_TIE_BREAK = 0.05
_MIN_GAIN = 0.1

_RESISTS = ("FireResist", "ColdResist", "LightningResist", "ChaosResist")
_POOLS = ("SpiritUnreserved", "ManaUnreserved", "LifeUnreserved")
_ATTRIBUTES = (("Str", "ReqStr"), ("Dex", "ReqDex"), ("Int", "ReqInt"))

Stats = dict[str, Any]
TryTree = Callable[..., "list[Stats | None] | None"]


class RespecError(Exception):
    """No plan can be made; ``code`` is stable, the message is for the player."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _OutOfBudget(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    """A change of the loaded tree: added passives with their weapon set, in pick order, and refunded ones."""

    add: tuple[tuple[int, int], ...] = ()
    remove: frozenset[int] = field(default_factory=frozenset)

    def with_added(self, path: Iterable[int], mode: int) -> Plan:
        return Plan(self.add + tuple((nid, mode) for nid in path), self.remove)

    def with_removed(self, ids: Iterable[int]) -> Plan:
        return Plan(self.add, self.remove | frozenset(ids))

    @property
    def key(self) -> tuple[frozenset[tuple[int, int]], frozenset[int]]:
        return frozenset(self.add), self.remove


class Tree:
    """The passives around the build and which weapon set each allocated one belongs to (0: shared)."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.nodes: dict[int, dict[str, Any]] = {int(n["id"]): n for n in state["nodes"]}
        self.links: dict[int, set[int]] = {nid: set() for nid in self.nodes}
        for nid, node in self.nodes.items():
            for other in node.get("links") or []:
                if other in self.nodes:
                    self.links[nid].add(other)
                    self.links[other].add(nid)
        self.allocated = {nid: int(n.get("mode") or 0) for nid, n in self.nodes.items() if n.get("alloc")}
        self.starts = {nid for nid in self.allocated if self.nodes[nid].get("start")}
        # Passives only a jewel or an item keeps allocated: never judged by their path
        self.loose = set(self.allocated) - self._connected(self.allocated)

    def _connected(self, taken: dict[int, int]) -> set[int]:
        out = set(self.starts & taken.keys())
        for mode in sorted(set(taken.values()) | {SHARED}):
            seen = {nid for nid in self.starts if nid in taken}
            queue = deque(seen)
            while queue:
                for other in self.links[queue.popleft()]:
                    if other not in seen and taken.get(other) in (SHARED, mode):
                        seen.add(other)
                        queue.append(other)
            out |= {nid for nid in seen if taken[nid] == mode}
        return out

    def taken(self, plan: Plan) -> dict[int, int]:
        out = {nid: mode for nid, mode in self.allocated.items() if nid not in plan.remove}
        out.update(plan.add)
        return out

    def is_connected(self, taken: dict[int, int]) -> bool:
        return not (set(taken) - self.loose - self._connected(taken))

    def is_playable(self, plan: Plan) -> bool:
        """Connected at the end and also in between, when everything is refunded and nothing added yet."""
        return self.is_connected(self.taken(Plan(remove=plan.remove))) and self.is_connected(self.taken(plan))

    def branches(self, plan: Plan, pools: set[int], limit: int) -> list[frozenset[int]]:
        """Every refundable passive of the build with the ones that lose their connection without it.

        Refunds come before additions in the game, so an added passive never counts as the connection.
        """
        kept = {nid: mode for nid, mode in self.allocated.items() if nid not in plan.remove}
        out: dict[frozenset[int], None] = {}
        for nid, mode in sorted(kept.items()):
            if nid in self.loose or mode not in pools or self.nodes[nid].get("lock"):
                continue
            branch = frozenset({nid})
            while True:  # a shared passive cut off here may itself have connected a weapon set's passives
                rest = {k: v for k, v in kept.items() if k not in branch}
                cut_off = set(rest) - self.loose - self._connected(rest)
                if not cut_off or len(branch) > limit:
                    break
                branch |= cut_off
            if (
                len(branch) <= limit
                and all(not self.nodes[b].get("lock") and kept[b] in pools for b in branch)
                and (not plan.add or self.is_connected(self.taken(plan.with_removed(branch))))
            ):
                out[branch] = None
        return list(out)

    def paths(self, plan: Plan, mode: int, limit: int) -> dict[int, tuple[int, ...]]:
        """The shortest path of new passives to each one within ``limit`` points, in the order to take them."""
        taken = self.taken(plan)
        sources = [
            nid for nid, m in taken.items()
            if m in (SHARED, mode) and nid not in self.loose and self.nodes[nid].get("lock") != "ascendancy"
            and self.nodes[nid].get("type") != "AscendClassStart"
        ]
        found: dict[int, tuple[int, ...]] = {nid: () for nid in sorted(sources)}
        queue = deque(found)
        while queue:
            nid = queue.popleft()
            if len(found[nid]) >= limit:
                continue
            for other in sorted(self.links[nid]):
                node = self.nodes[other]
                # Keystones and jewel sockets are always shared: a weapon set cannot path through them
                if other in found or other in taken or node.get("alloc") or (mode != SHARED and node.get("global_only")):
                    continue
                found[other] = (*found[nid], other)
                queue.append(other)
        return {nid: path for nid, path in found.items() if path}

    def add_order(self, plan: Plan) -> list[tuple[int, int]]:
        """The added passives so that each one is connected when it is taken, after all refunds."""
        have = {nid: mode for nid, mode in self.allocated.items() if nid not in plan.remove}
        left, out = list(plan.add), []
        while left:
            pick = next((a for a in left if a[0] in self._connected({**have, a[0]: a[1]})), left[0])
            left.remove(pick)
            have[pick[0]] = pick[1]
            out.append(pick)
        return out

    def remove_order(self, plan: Plan) -> list[int]:
        """The refunded passives from the outside in: the game refuses to refund one others depend on."""
        have, left, out = dict(self.allocated), sorted(plan.remove), []
        while left:
            pick = next(
                (nid for nid in left if self.is_connected({k: v for k, v in have.items() if k != nid})), left[0]
            )
            left.remove(pick)
            del have[pick]
            out.append(pick)
        return out


def pct(before: Any, after: Any) -> float:
    before, after = float(before or 0), float(after or 0)
    return (after / before - 1) * 100 if before > 0 else 0.0


def keeps_limits(base: Stats, stats: Stats) -> bool:
    """No resistance falls, nothing becomes over-reserved, no attribute requirement breaks."""
    def num(source: Stats, key: str) -> float:
        return float(source.get(key) or 0)

    if any(num(stats, key) < num(base, key) - 1e-6 for key in _RESISTS):
        return False
    if any(num(stats, key) < min(0.0, num(base, key)) - 1e-6 for key in _POOLS):
        return False
    return all(
        num(stats, need) - num(stats, have) <= max(0.0, num(base, need) - num(base, have)) + 1e-6
        for have, need in _ATTRIBUTES
    )


def dps_stat(state: dict[str, Any]) -> str:
    """The damage number that describes this build: Full DPS, the main skill's, or its minions'."""
    base = state["base"]
    if state.get("full_dps"):
        return "FullDPS"
    if not base.get("CombinedDPS") and base.get("MinionDPS"):
        return "MinionDPS"
    return "CombinedDPS"


class _Search:
    def __init__(
        self, state: dict[str, Any], try_tree: TryTree, goal: str, *, seconds: float, max_evaluations: int
    ) -> None:
        self.tree = Tree(state)
        self.base: Stats = state["base"]
        self.goal = goal
        self.dps = dps_stat(state)
        self.other_sets = [int(s) for s in state.get("other_weapon_sets") or []]
        self.other_base: dict[int, Stats] = {}
        self._try_tree = try_tree
        self._deadline = time.monotonic() + seconds
        self._left = max_evaluations
        self._known: dict[tuple[Any, int], Stats | None] = {(Plan().key, 0): self.base}
        self.evaluations = 0
        self.complete = True
        self.attribute: int | None = None
        # Every plan that kept all limits on the way, in case the final ones do not hold up
        self.accepted: list[Plan] = []
        # What each passive (with the path to it) gained when it was last measured
        self._gains: dict[tuple[int, int], float] = {}

    # -- calculating -----------------------------------------------------------
    def variant(self, plan: Plan, attribute: int | None = None) -> dict[str, Any]:
        choice = attribute or self.attribute
        add = []
        for nid, mode in plan.add:
            entry: dict[str, Any] = {"id": nid, "mode": mode}
            if choice and self.tree.nodes[nid].get("attribute"):
                entry["attribute"] = choice
            add.append(entry)
        return {"add": add, "remove": sorted(plan.remove)}

    def _ask(self, variants: list[dict[str, Any]], weapon_set: int) -> list[Stats | None]:
        out: list[Stats | None] = []
        for start in range(0, len(variants), _CHUNK):
            chunk = variants[start : start + _CHUNK]
            seconds = self._deadline - time.monotonic()
            if seconds <= 0 or self._left < len(chunk):
                self.complete = False
                raise _OutOfBudget
            answers = self._try_tree(chunk, seconds, weapon_set or None)
            if answers is None:
                raise RespecError("calculation_failed", "PoB2 could not calculate changes of this passive tree.")
            self._left -= len(chunk)
            self.evaluations += len(chunk)
            out.extend(answers)
        return out

    def stats(self, plans: list[Plan], weapon_set: int = 0) -> list[Stats | None]:
        new = list({p.key: p for p in plans if (p.key, weapon_set) not in self._known}.values())
        if new:
            for plan, answer in zip(new, self._ask([self.variant(p) for p in new], weapon_set), strict=True):
                self._known[(plan.key, weapon_set)] = answer
        return [self._known[(p.key, weapon_set)] for p in plans]

    # -- judging ---------------------------------------------------------------
    def value(self, stats: Stats) -> float:
        dps, ehp = pct(self.base.get(self.dps), stats.get(self.dps)), pct(self.base.get("TotalEHP"), stats.get("TotalEHP"))
        if self.goal == "no_loss":
            return dps + ehp
        return dps + _TIE_BREAK * ehp if self.goal == "dps" else ehp + _TIE_BREAK * dps

    def allowed(self, stats: Stats, base: Stats | None = None, *, other_set: bool = False) -> bool:
        """Whether ``stats`` keeps every limit. ``other_set``: of a weapon set the plan is not made for."""
        base = base or self.base
        if not keeps_limits(base, stats):
            return False
        dps, ehp = pct(base.get(self.dps), stats.get(self.dps)), pct(base.get("TotalEHP"), stats.get("TotalEHP"))
        dps_may_fall = self.goal != "no_loss" and (other_set or self.goal == "ehp")
        ehp_may_fall = self.goal != "no_loss" and (other_set or self.goal == "dps")
        if self.dps == "MinionDPS" and self.goal == "no_loss":
            # EHP is the player's: minions that die sooner are a loss too
            if pct(base.get("MinionLife"), stats.get("MinionLife")) < _NO_LOSS_PCT:
                return False
        return dps >= (OTHER_STAT_FLOOR_PCT if dps_may_fall else _NO_LOSS_PCT) and ehp >= (
            OTHER_STAT_FLOOR_PCT if ehp_may_fall else _NO_LOSS_PCT
        )

    def allowed_everywhere(self, plan: Plan) -> bool:
        """Also with the build's other weapon sets, which use the shared passives too."""
        stats = self.stats([plan])[0]
        if not stats or not self.allowed(stats):
            return False
        for number in self.other_sets:
            if number not in self.other_base:
                base = self._ask([self.variant(Plan())], number)[0]
                if not base:
                    raise RespecError("calculation_failed", f"PoB2 could not calculate weapon set {number}.")
                self.other_base[number] = base
            other = self.stats([plan], number)[0]
            if not other or not self.allowed(other, self.other_base[number], other_set=True):
                return False
        return True

    def _best(self, current: Plan, options: list[tuple[Plan, int]], min_gain: float, strict: bool, by_total: bool) -> Plan | None:
        """The option with the most value gained per point (or in total) that keeps every limit."""
        if not options:
            return None
        now = self.value(self.stats([current])[0] or self.base)
        ranked = []
        for (plan, cost), stats in zip(options, self.stats([p for p, _ in options]), strict=True):
            if stats and (not strict or self.allowed(stats)):
                gain = self.value(stats) - now
                if gain >= min_gain:
                    ranked.append((gain if by_total else gain / max(cost, 1), plan))
        ranked.sort(key=lambda r: -r[0])
        if not strict:
            return ranked[0][1] if ranked else None
        return next((plan for _, plan in ranked[:_CHECKS_PER_STEP] if self.allowed_everywhere(plan)), None)

    # -- moves -----------------------------------------------------------------
    def choose_attribute(self, options: list[dict[str, Any]], modes: Iterable[int]) -> None:
        """Travel passives give one attribute of choice: take the one that helps this build most."""
        if not options:
            return
        self.attribute = int(options[0]["index"])
        for mode in modes:
            near = self.tree.paths(Plan(), mode, MAX_POINTS)
            nid = min((n for n in near if self.tree.nodes[n].get("attribute")), key=lambda n: len(near[n]), default=None)
            if nid is None:
                continue
            plan = Plan(((nid, mode),))
            answers = self._ask([self.variant(plan, int(o["index"])) for o in options], 0)
            scored = [(self.value(s), -i) for i, s in enumerate(answers) if s]
            if scored:
                self.attribute = int(options[-max(scored)[1]]["index"])
            return

    def candidates(self, plan: Plan, points: dict[int, int]) -> list[tuple[int, int, tuple[int, ...]]]:
        """(passive, weapon set, path) of what is worth trying next: a bounded number, most promising first."""
        reach = [
            (nid, mode, path)
            for mode, left in points.items() if left > 0
            for nid, path in self.tree.paths(plan, mode, left).items()
            if self.tree.nodes[nid].get("stats") and not self.tree.nodes[nid].get("granted")
        ]
        new = [c for c in reach if c[:2] not in self._gains]
        new.sort(key=lambda c: (self.tree.nodes[c[0]].get("type") != "Notable", len(c[2])))
        known = [c for c in reach if c[:2] in self._gains]
        known.sort(key=lambda c: -self._gains[c[:2]] / len(c[2]))
        return new[: _NEW_CANDIDATES if self._gains else _FIRST_CANDIDATES] + known[:_KNOWN_CANDIDATES]

    def measure(self, plan: Plan, chosen: list[tuple[int, int, tuple[int, ...]]]) -> list[tuple[Plan, int]]:
        """``plan`` with each candidate, remembering what it gained."""
        options = [(plan.with_added(path, mode), len(path)) for _, mode, path in chosen]
        now = self.value(self.stats([plan])[0] or self.base)
        for (nid, mode, _), stats in zip(chosen, self.stats([p for p, _ in options]), strict=True):
            self._gains[nid, mode] = self.value(stats) - now if stats else -math.inf
        return options

    def spend(self, plan: Plan, points: dict[int, int], *, strict: bool = True, by_total: bool = False) -> Plan:
        """Take helpful passives, best first, until the points of each pool are used or nothing helps."""
        points = dict(points)
        while any(points.values()):
            best = self._best(plan, self.measure(plan, self.candidates(plan, points)), _MIN_GAIN, strict, by_total)
            if best is None:
                return plan
            points[best.add[-1][1]] -= len(best.add) - len(plan.add)
            plan = best
            if strict:
                self.accepted.append(plan)
        return plan

    def free_refunds(self, plan: Plan, pools: set[int], limit: int) -> Plan:
        """Refund passives that do not lower the goal at all."""
        while (left := limit - len(plan.remove)) > 0:
            options = [(plan.with_removed(b), 1) for b in self.tree.branches(plan, pools, left)]
            best = self._best(plan, options, _NO_LOSS_PCT, True, True)
            if best is None:
                return plan
            plan = best
            self.accepted.append(plan)
        return plan

    def cheapest_refunds(self, plan: Plan, pools: set[int], limit: int) -> list[Plan]:
        """``plan`` with more and more of the passives refunded that cost the least per point."""
        out = []
        while (left := limit - len(plan.remove)) > 0:
            options = [(plan.with_removed(b), len(b)) for b in self.tree.branches(plan, pools, left)]
            now = self.value(self.stats([plan])[0] or self.base)
            scored = [
                ((self.value(s) - now) / cost, -i)
                for i, ((_, cost), s) in enumerate(zip(options, self.stats([p for p, _ in options]), strict=True)) if s
            ]
            if not scored:
                break
            plan = options[-max(scored)[1]][0]
            out.append(plan)
        return out

    def open_points(self, plan: Plan, pools: set[int]) -> dict[int, int]:
        """Refunded points of each pool that the plan has not spent again."""
        out = {pool: sum(self.tree.allocated[nid] == pool for nid in plan.remove) for pool in pools}
        for _, mode in plan.add:
            out[mode] -= 1
        return out

    def swaps(self, plan: Plan, pools: set[int], limit: int) -> Plan:
        """Trade weak passives for better ones while a trade improves the goal."""
        while (left := limit - len(plan.remove)) > 0:
            branches = self.tree.branches(plan, pools, left)
            now = self.value(self.stats([plan])[0] or self.base)
            removals = [plan.with_removed(b) for b in branches]
            weakest = sorted(
                ((now - self.value(s)) / max(len(p.remove) - len(plan.remove), 1), i)
                for i, (p, s) in enumerate(zip(removals, self.stats(removals), strict=True)) if s
            )
            sources = [removals[i] for _, i in weakest[:_SWAP_SIDE]] + self.cheapest_refunds(plan, pools, limit)
            options: list[tuple[Plan, int]] = []
            for source in {p.key: p for p in sources}.values():
                cost = len(source.remove) - len(plan.remove)
                open_points = {k: v for k, v in self.open_points(source, pools).items() if v > 0}
                usable = [
                    c for c in self.candidates(source, open_points)
                    if self.tree.is_connected(self.tree.taken(plan.with_added(c[2], c[1])))
                ]
                self.measure(plan, usable)
                usable.sort(key=lambda c: -self._gains[c[:2]] / len(c[2]))
                options += [(source.with_added(path, mode), cost) for _, mode, path in usable[:_SWAP_SIDE]]
            best = self._best(plan, options, _MIN_GAIN, True, False)
            if best is None:
                return plan
            plan = best
            self.accepted.append(plan)
            plan = self.spend(plan, self.open_points(plan, pools))
        return plan

    def without_needless_refunds(self, plan: Plan, pools: set[int]) -> Plan:
        """Keep a passive when the point its refund frees is not used for anything."""
        changed = True
        while changed:
            changed = False
            open_points = self.open_points(plan, pools)
            for nid in reversed(self.tree.remove_order(plan)):
                kept = Plan(plan.add, plan.remove - {nid})
                if open_points[self.tree.allocated[nid]] > 0 and self.tree.is_playable(kept) and self.allowed_everywhere(kept):
                    plan, changed = kept, True
                    break
        return plan

    # -- the two modes -----------------------------------------------------------
    def run(self, mode: str, points: int, pools: set[int], attributes: list[dict[str, Any]]) -> list[Plan]:
        """Plans worth reporting, best first."""
        finals: list[Plan] = []
        try:
            self.choose_attribute(attributes, sorted(pools))
            if mode == "next":
                pool = max(pools)
                finals.append(self.spend(Plan(), {pool: points}))
                finals.append(self.spend(Plan(), {pool: points}, by_total=True))
            else:
                free = self.free_refunds(Plan(), pools, points)
                plan = self.spend(free, self.open_points(free, pools))
                plan = self.swaps(plan, pools, points)
                finals.append(plan if self.goal == "no_loss" else self.without_needless_refunds(plan, pools))
                for source in self.cheapest_refunds(Plan(), pools, points)[-3:]:
                    plan = self.spend(source, self.open_points(source, pools), strict=False)
                    if self.goal != "no_loss":
                        plan = self.without_needless_refunds(plan, pools)
                    if self.allowed_everywhere(plan):
                        finals.append(plan)
        except _OutOfBudget:
            pass  # report the best of what was finished
        plans = {p.key: p for p in [*finals, *reversed(self.accepted)] if p.add or p.remove}
        known = [(p, self._known.get((p.key, 0))) for p in plans.values()]
        if self.goal != "no_loss":
            known = [(p, s) for p, s in known if s and self.value(s) >= _MIN_GAIN]
        # Among equals the plan that frees more points wins
        known.sort(key=lambda ps: (-round(self.value(ps[1]), 3) if ps[1] else math.inf, len(ps[0].add) - len(ps[0].remove)))
        return [p for p, s in known if s]


def _changes(before: list[dict[str, Any]], after: list[dict[str, Any]], hidden: set[str]) -> list[dict[str, Any]]:
    """Every other stat of PoB2's side bar the plan changes, what gets worse first.

    A stat that leaves the side bar keeps its real value: Effective Crit Chance is not 0 because it equals Crit Chance.
    """
    old = {(r["stat"], r["label"]): r for r in before}
    new = {(r["stat"], r["label"]): r for r in after}
    out, seen = [], set()
    for key in [*old, *(k for k in new if k not in old)]:
        row = old.get(key) or new[key]
        if all(side[key].get("hidden") for side in (old, new) if key in side):
            continue
        was, now = (float((side.get(key) or {}).get("value") or 0) for side in (old, new))
        if key[0] in hidden or key[0].startswith("Req") or abs(now - was) <= 0.001 or row["label"] in seen:
            continue
        seen.add(row["label"])
        out.append({
            "label": row["label"], "before": round(was, 2), "after": round(now, 2),
            "percent": bool(row.get("percent")), "better": (now > was) == (row.get("better") != "lower"),
        })
    return sorted(out, key=lambda c: c["better"])


def _canonical(nid: int) -> str:
    from app.passive_tree import get_passive_tree

    return get_passive_tree().canonical_id(str(nid))


def _summary(result: dict[str, Any]) -> str:
    """The result in plain English, for the chat model and the command line."""
    if not result["remove"] and not result["add"]:
        return result["message"]
    parts = []
    if result["remove"]:
        parts.append(f"refund {len(result['remove'])}: " + ", ".join(n["name"] for n in result["remove"]))
    if result["add"]:
        parts.append(f"take {len(result['add'])}: " + " -> ".join(n["name"] for n in result["add"]))
    skill = f" of {result['main_skill']}" if result.get("main_skill") and result["dps_stat"] != "FullDPS" else ""
    text = (
        "; ".join(parts) + f". DPS{skill} {result['before']['dps']:,.0f} -> {result['after']['dps']:,.0f} "
        f"({result['dps_pct']:+.2f}%), EHP {result['before']['ehp']:,.0f} -> {result['after']['ehp']:,.0f} "
        f"({result['ehp_pct']:+.2f}%)."
    )
    worse = [c["label"] for c in result["changes"] if not c["better"]]
    if worse:
        text += " Lower: " + ", ".join(worse) + "."
    silent = [n["name"] for n in result["remove"] if n.get("no_effect")]
    if silent:
        text += (
            " PoB2 shows no change at all without " + ", ".join(silent)
            + ": check whether its condition is only switched off in PoB2's Config."
        )
    if result["mode"] == "respec":
        kept = result.get("kept_condition_off") or []
        waiting = [n["name"] for n in kept if not n.get("rage_below_maximum")]
        if waiting:
            text += " Kept, because their condition is off in PoB2's Config and PoB2 shows less than they give: " + ", ".join(waiting) + "."
        for_rage = [n for n in kept if n.get("rage_below_maximum")]
        if for_rage:
            rage = for_rage[0]["rage_below_maximum"]
            text += (
                f" Kept, because PoB2's Config has Rage at {rage['now']:g} of {rage['maximum']:g} and PoB2 shows less than they "
                "give at maximum Rage: " + ", ".join(n["name"] for n in for_rage) + "."
            )
    return text + " Best result found, not a proven optimum."


def find_plan(
    build_xml: str,
    engine: Any,
    *,
    goal: str = "no_loss",
    points: int = 5,
    mode: str = "respec",
    weapon_set: int | None = None,
    seconds: float = SEARCH_SECONDS,
    max_evaluations: int = MAX_EVALUATIONS,
) -> dict[str, Any]:
    """The best passive change found for ``build_xml``; raises RespecError when none can be calculated.

    ``mode`` "next" spends ``points`` new points; "respec" refunds up to ``points`` and spends them again.
    ``weapon_set`` 0 means shared passives only, 1-3 that set only (it must be the one PoB2 calculates
    with). Without it "next" takes shared passives and "respec" changes both kinds.
    """
    if goal not in GOALS or mode not in MODES or not 1 <= points <= MAX_POINTS:
        raise RespecError("bad_request", f"Use goal {'/'.join(GOALS)}, mode {'/'.join(MODES)} and 1-{MAX_POINTS} points.")
    started = time.monotonic()
    state = engine.tree_state(build_xml, points)
    if not state:
        raise RespecError(
            "calculation_failed", str(getattr(engine, "last_error", "") or "") or "PoB2 could not read this passive tree."
        )
    active = int(state["active_weapon_set"])
    if weapon_set not in (None, SHARED, active):
        raise RespecError(
            "wrong_weapon_set",
            f"PoB2 calculates this build with weapon set {active}, so only that set and shared passives can be measured. "
            f"Select weapon set {weapon_set} in PoB2 and load the build again.",
        )
    dps_key = dps_stat(state)
    if goal != "ehp" and not state["base"].get(dps_key):
        raise RespecError(
            "no_dps",
            "PoB2 shows no DPS for this build, so passives that add damage would look useless. Sync PoB2 again: the app "
            "then chooses a skill that deals damage, if the build has one. Or use the EHP goal.",
        )
    pools = {weapon_set} if weapon_set is not None else {SHARED} if mode == "next" else {SHARED, active}

    search = _Search(
        state, lambda variants, budget, chosen_set: engine.try_tree(build_xml, variants, budget, chosen_set), goal,
        seconds=seconds, max_evaluations=max_evaluations,
    )
    applied = chosen = None
    for plan in search.run(mode, points, pools, state.get("attribute_options") or [])[:_FALLBACK_PLANS]:
        fresh = _recalculated(search, plan, build_xml, engine)
        if fresh:
            applied, chosen = fresh, plan
            break

    other_sets = [] if not applied else [
        {"weapon_set": number, **{
            side: {"dps": float(s.get(dps_key) or 0), "ehp": float(s.get("TotalEHP") or 0)}
            for side, s in ((k, applied[k]["other_sets"][str(number)]) for k in ("before", "after"))
        }}
        for number in search.other_sets
    ]
    before = applied["before"]["stats"] if applied else state["base"]
    after = applied["after"]["stats"] if applied else state["base"]
    choice = next((o["name"] for o in state.get("attribute_options") or [] if o["index"] == search.attribute), None)

    def entry(nid: int, node_mode: int, step: int, added: bool) -> dict[str, Any]:
        node = search.tree.nodes[nid]
        picks_attribute = added and node.get("attribute") and choice
        return {
            "id": _canonical(nid), "name": choice if picks_attribute else node["name"], "type": node["type"],
            "weapon_set": SHARED if node.get("global_only") else node_mode, "step": step,
            "stats": [] if picks_attribute else node.get("stats") or [],
            **({"attribute": choice} if picks_attribute else {}),
            # PoB2 shows no change without it: its condition may just be off in PoB2's Config
            **({"no_effect": True} if not added and nid in applied["without_effect"] else {}),
            **({"not_calculated": node["unsupported"]} if node.get("unsupported") else {}),
        }

    remove = [
        entry(nid, search.tree.allocated[nid], i, False) for i, nid in enumerate(search.tree.remove_order(chosen), 1)
    ] if chosen else []
    add = [entry(nid, m, i, True) for i, (nid, m) in enumerate(search.tree.add_order(chosen), 1)] if chosen else []
    result: dict[str, Any] = {
        "ok": True, "goal": goal, "mode": mode, "points": points, "weapon_set": weapon_set,
        "active_weapon_set": active,
        "dps_stat": dps_key, "main_skill": state.get("main_skill"),
        "remove": remove, "add": add,
        "points_left": (points if mode == "next" else len(remove)) - len(add),
        "before": {"dps": float(before.get(dps_key) or 0), "ehp": float(before.get("TotalEHP") or 0)},
        "after": {"dps": float(after.get(dps_key) or 0), "ehp": float(after.get("TotalEHP") or 0)},
        "dps_pct": round(pct(before.get(dps_key), after.get(dps_key)), 2),
        "ehp_pct": round(pct(before.get("TotalEHP"), after.get("TotalEHP")), 2),
        "changes": _changes(applied["before"]["rows"], applied["after"]["rows"], {dps_key, "TotalEHP"}) if applied else [],
        "other_sets": other_sets,
        "kept_not_calculated": [
            n["name"] for n in search.tree.nodes.values() if n.get("lock") == "not_calculated"
        ],
        # Worth more in play than PoB2 shows, because their condition is off in its Config
        "kept_condition_off": [
            {
                "name": n["name"], "stats": n.get("stats") or [],
                # {"now", "maximum"}: PoB2 caps the Config's Rage at the maximum, so below it more maximum Rage shows nothing
                **({"rage_below_maximum": n["rage_below_maximum"]} if n.get("rage_below_maximum") else {}),
            }
            for n in search.tree.nodes.values() if n.get("lock") == "condition_off"
        ],
        "evaluations": search.evaluations, "search_complete": search.complete,
        "seconds": round(time.monotonic() - started, 2),
        "message": "" if chosen else "No passive change was found that helps this goal within the points and limits.",
    }
    result["summary"] = _summary(result)
    return result


def passive_respec(build_xml: str, engine: Any, **options: Any) -> dict[str, Any]:
    """``find_plan``, with every reason for having no result as ``{"ok": false, "error", "message"}``."""
    if not engine.available():
        why = engine.unavailable_reason() or {"code": "pob2_not_installed"}
        reason = character_unavailable(why["code"], detail=why.get("error"), retry_in_s=why.get("retry_in_s"))
        return {"ok": False, "error": reason["code"], "message": reason["message"]}
    try:
        return find_plan(build_xml, engine, **options)
    except RespecError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def _recalculated(search: _Search, plan: Plan, build_xml: str, engine: Any) -> dict[str, Any] | None:
    """PoB2's own before/after of the plan, or None when the changed build is not what the search expected."""
    variant = search.variant(plan)
    applied = engine.apply_tree(build_xml, variant["add"], variant["remove"], search.other_sets)
    if not applied:
        return None
    before, after = applied["before"], applied["after"]
    expected = {nid: mode for nid, mode in before["allocated"].items() if int(nid) not in plan.remove}
    for nid, mode in plan.add:
        expected[str(nid)] = SHARED if search.tree.nodes[nid].get("global_only") else mode
    if after["allocated"] != expected or not search.allowed(after["stats"], before["stats"]):
        return None
    if not all(
        search.allowed(after["other_sets"][str(s)], before["other_sets"][str(s)], other_set=True)
        for s in search.other_sets
    ):
        return None
    return applied


# The last result the chat tool made in each session, until the answer it belongs to is finished
_chat_results: dict[str, dict[str, Any]] = {}


def remember_for_chat(session_id: str, result: dict[str, Any]) -> None:
    _chat_results[session_id] = result


def take_chat_result(session_id: str | None) -> dict[str, Any] | None:
    return _chat_results.pop(session_id or "", None)
