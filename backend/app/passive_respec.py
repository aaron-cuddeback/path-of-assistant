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
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from app._passive_respec_ops import (
    SHARED,
    NodeDict,
    RespecEngine,
    RowDict,
    Stats,
    TreeEngine,
    as_dict_list,
    as_float,
    as_int,
    as_int_list,
    as_int_set,
    as_stats_map,
    as_str,
    as_str_dict,
    as_str_int_dict,
    attribute_choice_name,
    build_links,
    build_summary,
    can_step_to,
    check_allowed_stats,
    compute_changes,
    compute_pools,
    connected_nodes,
    dps_stat,
    format_kept_condition_off,
    format_other_sets,
    format_plan_entry,
    is_path_source,
    keeps_limits,
    pct,
)
from app.item_compare import character_unavailable

GOALS = ("no_loss", "dps", "ehp")
MODES = ("next", "respec")
MAX_POINTS = 15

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

TryTree = Callable[[list[dict[str, object]], float, int | None], list[Stats | None] | None]
PlanKey = tuple[frozenset[tuple[int, int]], frozenset[int]]
Candidate = tuple[int, int, tuple[int, ...]]

__all__ = [
    "GOALS", "MAX_EVALUATIONS", "MAX_POINTS", "MODES", "OTHER_STAT_FLOOR_PCT",
    "SEARCH_SECONDS", "SHARED", "Plan", "RespecError", "Tree", "dps_stat",
    "find_plan", "keeps_limits", "passive_respec", "pct",
    "remember_for_chat", "take_chat_result",
]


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
    def key(self) -> PlanKey:
        return frozenset(self.add), self.remove


class Tree:
    """The passives around the build and which weapon set each allocated one belongs to (0: shared)."""

    def __init__(self, state: dict[str, object]) -> None:
        self.nodes: dict[int, NodeDict] = {as_int(n.get("id")): n for n in as_dict_list(state.get("nodes"))}
        self.links = build_links(self.nodes)
        self.allocated = {nid: as_int(n.get("mode")) for nid, n in self.nodes.items() if n.get("alloc")}
        self.starts = {nid for nid in self.allocated if self.nodes[nid].get("start")}
        # Passives only a jewel or an item keeps allocated: never judged by their path
        self.loose = set(self.allocated) - self._connected(self.allocated)

    def _connected(self, taken: dict[int, int]) -> set[int]:
        return connected_nodes(self.starts, self.links, taken)

    def taken(self, plan: Plan) -> dict[int, int]:
        out = {nid: mode for nid, mode in self.allocated.items() if nid not in plan.remove}
        out.update(plan.add)
        return out

    def is_connected(self, taken: dict[int, int]) -> bool:
        return not (set(taken) - self.loose - self._connected(taken))

    def is_playable(self, plan: Plan) -> bool:
        """Connected at the end and also in between, when everything is refunded and nothing added yet."""
        return self.is_connected(self.taken(Plan(remove=plan.remove))) and self.is_connected(self.taken(plan))

    def _branch_for(self, nid: int, kept: dict[int, int], limit: int) -> frozenset[int]:
        branch = frozenset({nid})
        while True:  # a shared passive cut off here may itself have connected a weapon set's passives
            rest = {k: v for k, v in kept.items() if k not in branch}
            cut_off = set(rest) - self.loose - self._connected(rest)
            if not cut_off or len(branch) > limit:
                return branch
            branch |= cut_off

    def _branch_allowed(
        self, branch: frozenset[int], plan: Plan, kept: dict[int, int], pools: set[int], *, limit: int
    ) -> bool:
        if len(branch) > limit:
            return False
        if not all(not self.nodes[b].get("lock") and kept[b] in pools for b in branch):
            return False
        return not plan.add or self.is_connected(self.taken(plan.with_removed(branch)))

    def branches(self, plan: Plan, pools: set[int], limit: int) -> list[frozenset[int]]:
        """Every refundable passive of the build with the ones that lose their connection without it."""
        kept = {nid: mode for nid, mode in self.allocated.items() if nid not in plan.remove}
        out: dict[frozenset[int], None] = {}
        for nid, mode in sorted(kept.items()):
            if nid in self.loose or mode not in pools or self.nodes[nid].get("lock"):
                continue
            branch = self._branch_for(nid, kept, limit)
            if self._branch_allowed(branch, plan, kept, pools, limit=limit):
                out[branch] = None
        return list(out)

    def paths(self, plan: Plan, mode: int, limit: int) -> dict[int, tuple[int, ...]]:
        """The shortest path of new passives to each one within ``limit`` points, in the order to take them."""
        taken = self.taken(plan)
        sources = [
            nid for nid, m in taken.items() if is_path_source(nid, m, mode, loose=self.loose, node=self.nodes[nid])
        ]
        found: dict[int, tuple[int, ...]] = {nid: () for nid in sorted(sources)}
        queue: deque[int] = deque(found)
        while queue:
            nid = queue.popleft()
            if len(found[nid]) < limit:
                self._expand_path(nid, mode, taken, found, queue=queue)
        return {nid: path for nid, path in found.items() if path}

    def _expand_path(
        self,
        nid: int,
        mode: int,
        taken: dict[int, int],
        found: dict[int, tuple[int, ...]],
        *,
        queue: deque[int],
    ) -> None:
        for other in sorted(self.links[nid]):
            if can_step_to(other, self.nodes[other], found, taken=taken, mode=mode):
                found[other] = (*found[nid], other)
                queue.append(other)

    def add_order(self, plan: Plan) -> list[tuple[int, int]]:
        """The added passives so that each one is connected when it is taken, after all refunds."""
        have = {nid: mode for nid, mode in self.allocated.items() if nid not in plan.remove}
        left, out = list(plan.add), list[tuple[int, int]]()
        while left:
            pick = next((a for a in left if a[0] in self._connected({**have, a[0]: a[1]})), left[0])
            left.remove(pick)
            have[pick[0]] = pick[1]
            out.append(pick)
        return out

    def remove_order(self, plan: Plan) -> list[int]:
        """The refunded passives from the outside in: the game refuses to refund one others depend on."""
        have, left, out = dict(self.allocated), sorted(plan.remove), list[int]()
        while left:
            pick = next(
                (nid for nid in left if self.is_connected({k: v for k, v in have.items() if k != nid})), left[0]
            )
            left.remove(pick)
            del have[pick]
            out.append(pick)
        return out


class _Search:
    def __init__(
        self,
        state: dict[str, object],
        try_tree: TryTree,
        goal: str,
        *,
        seconds: float,
        max_evaluations: int,
    ) -> None:
        self.tree = Tree(state)
        self.base: Stats = as_str_dict(state.get("base"))
        self.goal = goal
        self.dps = dps_stat(state)
        self.other_sets = as_int_list(state.get("other_weapon_sets"))
        self.other_base: dict[int, Stats] = {}
        self._try_tree = try_tree
        self._deadline = time.monotonic() + seconds
        self._left = max_evaluations
        self._known: dict[tuple[PlanKey, int], Stats | None] = {(Plan().key, 0): self.base}
        self.evaluations = 0
        self.complete = True
        self.attribute: int | None = None
        self.accepted: list[Plan] = []
        self._gains: dict[tuple[int, int], float] = {}

    def variant(self, plan: Plan, attribute: int | None = None) -> dict[str, object]:
        choice = attribute or self.attribute
        add: list[dict[str, object]] = []
        for nid, mode in plan.add:
            entry: dict[str, object] = {"id": nid, "mode": mode}
            if choice and self.tree.nodes[nid].get("attribute"):
                entry["attribute"] = choice
            add.append(entry)
        return {"add": add, "remove": sorted(plan.remove)}

    def _ask(self, variants: list[dict[str, object]], weapon_set: int) -> list[Stats | None]:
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
        return check_allowed_stats(
            base or self.base, stats, self.dps, self.goal,
            other_stat_floor_pct=OTHER_STAT_FLOOR_PCT, other_set=other_set,
        )

    def allowed_everywhere(self, plan: Plan) -> bool:
        """Also with the build's other weapon sets, which use the shared passives too."""
        stats = self.stats([plan])[0]
        if not stats or not self.allowed(stats):
            return False
        for number in self.other_sets:
            if not self._allowed_in_other_set(plan, number):
                return False
        return True

    def _allowed_in_other_set(self, plan: Plan, number: int) -> bool:
        if number not in self.other_base:
            base = self._ask([self.variant(Plan())], number)[0]
            if not base:
                raise RespecError("calculation_failed", f"PoB2 could not calculate weapon set {number}.")
            self.other_base[number] = base
        other = self.stats([plan], number)[0]
        return bool(other and self.allowed(other, self.other_base[number], other_set=True))

    def _rank_options(
        self, options: list[tuple[Plan, int]], now: float, *, min_gain: float, strict: bool, by_total: bool
    ) -> list[tuple[float, Plan]]:
        ranked: list[tuple[float, Plan]] = []
        for (plan, cost), stats in zip(options, self.stats([p for p, _ in options]), strict=True):
            if not stats or (strict and not self.allowed(stats)):
                continue
            gain = self.value(stats) - now
            if gain >= min_gain:
                ranked.append((gain if by_total else gain / max(cost, 1), plan))
        return ranked

    def _best(
        self, current: Plan, options: list[tuple[Plan, int]], *, min_gain: float, strict: bool, by_total: bool
    ) -> Plan | None:
        """The option with the most value gained per point (or in total) that keeps every limit."""
        if not options:
            return None
        now = self.value(self.stats([current])[0] or self.base)
        ranked = self._rank_options(options, now, min_gain=min_gain, strict=strict, by_total=by_total)
        ranked.sort(key=lambda r: -r[0])
        if not strict:
            return ranked[0][1] if ranked else None
        return next((plan for _, plan in ranked[:_CHECKS_PER_STEP] if self.allowed_everywhere(plan)), None)

    # -- moves -----------------------------------------------------------------
    def _pick_attribute_for_mode(self, options: list[dict[str, object]], mode: int) -> bool:
        near = self.tree.paths(Plan(), mode, MAX_POINTS)
        nid = min((n for n in near if self.tree.nodes[n].get("attribute")), key=lambda n: len(near[n]), default=None)
        if nid is None:
            return False
        plan = Plan(((nid, mode),))
        answers = self._ask([self.variant(plan, as_int(o.get("index"))) for o in options], 0)
        scored = [(self.value(s), -i) for i, s in enumerate(answers) if s]
        if scored:
            self.attribute = as_int(options[-max(scored)[1]].get("index"))
        return True

    def choose_attribute(self, options: list[dict[str, object]], modes: Iterable[int]) -> None:
        """Travel passives give one attribute of choice: take the one that helps this build most."""
        if not options:
            return
        self.attribute = as_int(options[0].get("index"))
        for mode in modes:
            if self._pick_attribute_for_mode(options, mode):
                return

    def _reachable_for_mode(self, plan: Plan, mode: int, left: int) -> list[Candidate]:
        if left <= 0:
            return []
        return [
            (nid, mode, path)
            for nid, path in self.tree.paths(plan, mode, left).items()
            if self.tree.nodes[nid].get("stats") and not self.tree.nodes[nid].get("granted")
        ]

    def candidates(self, plan: Plan, points: dict[int, int]) -> list[Candidate]:
        """(passive, weapon set, path) of what is worth trying next: a bounded number, most promising first."""
        reach: list[Candidate] = []
        for mode, left in points.items():
            reach.extend(self._reachable_for_mode(plan, mode, left))
        new = [c for c in reach if c[:2] not in self._gains]
        new.sort(key=lambda c: (self.tree.nodes[c[0]].get("type") != "Notable", len(c[2])))
        known = [c for c in reach if c[:2] in self._gains]
        known.sort(key=lambda c: -self._gains[c[:2]] / len(c[2]))
        return new[: _NEW_CANDIDATES if self._gains else _FIRST_CANDIDATES] + known[:_KNOWN_CANDIDATES]

    def measure(self, plan: Plan, chosen: list[Candidate]) -> list[tuple[Plan, int]]:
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
            options = self.measure(plan, self.candidates(plan, points))
            best = self._best(plan, options, min_gain=_MIN_GAIN, strict=strict, by_total=by_total)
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
            best = self._best(plan, options, min_gain=_NO_LOSS_PCT, strict=True, by_total=True)
            if best is None:
                return plan
            plan = best
            self.accepted.append(plan)
        return plan

    def cheapest_refunds(self, plan: Plan, pools: set[int], limit: int) -> list[Plan]:
        """``plan`` with more and more of the passives refunded that cost the least per point."""
        out: list[Plan] = []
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

    def _swap_sources(self, plan: Plan, pools: set[int], limit: int) -> list[Plan]:
        branches = self.tree.branches(plan, pools, limit - len(plan.remove))
        now = self.value(self.stats([plan])[0] or self.base)
        removals = [plan.with_removed(b) for b in branches]
        weakest = sorted(
            ((now - self.value(s)) / max(len(p.remove) - len(plan.remove), 1), i)
            for i, (p, s) in enumerate(zip(removals, self.stats(removals), strict=True)) if s
        )
        sources = [removals[i] for _, i in weakest[:_SWAP_SIDE]] + self.cheapest_refunds(plan, pools, limit)
        return list({p.key: p for p in sources}.values())

    def _swap_options(self, plan: Plan, source: Plan, pools: set[int]) -> list[tuple[Plan, int]]:
        cost = len(source.remove) - len(plan.remove)
        open_points = {k: v for k, v in self.open_points(source, pools).items() if v > 0}
        usable = [
            c for c in self.candidates(source, open_points)
            if self.tree.is_connected(self.tree.taken(plan.with_added(c[2], c[1])))
        ]
        self.measure(plan, usable)
        usable.sort(key=lambda c: -self._gains[c[:2]] / len(c[2]))
        return [(source.with_added(path, mode), cost) for _, mode, path in usable[:_SWAP_SIDE]]

    def swaps(self, plan: Plan, pools: set[int], limit: int) -> Plan:
        """Trade weak passives for better ones while a trade improves the goal."""
        while limit - len(plan.remove) > 0:
            options: list[tuple[Plan, int]] = []
            for source in self._swap_sources(plan, pools, limit):
                options.extend(self._swap_options(plan, source, pools))
            best = self._best(plan, options, min_gain=_MIN_GAIN, strict=True, by_total=False)
            if best is None:
                return plan
            plan = best
            self.accepted.append(plan)
            plan = self.spend(plan, self.open_points(plan, pools))
        return plan

    def _drop_needless_refund(self, plan: Plan, pools: set[int]) -> Plan | None:
        open_points = self.open_points(plan, pools)
        for nid in reversed(self.tree.remove_order(plan)):
            kept = Plan(plan.add, plan.remove - {nid})
            if open_points[self.tree.allocated[nid]] > 0 and self.tree.is_playable(kept) and self.allowed_everywhere(kept):
                return kept
        return None

    def without_needless_refunds(self, plan: Plan, pools: set[int]) -> Plan:
        """Keep a passive when the point its refund frees is not used for anything."""
        while (kept := self._drop_needless_refund(plan, pools)) is not None:
            plan = kept
        return plan

    # -- the two modes -----------------------------------------------------------
    def _run_respec(self, points: int, pools: set[int]) -> list[Plan]:
        finals: list[Plan] = []
        free = self.free_refunds(Plan(), pools, points)
        plan = self.spend(free, self.open_points(free, pools))
        plan = self.swaps(plan, pools, points)
        finals.append(plan if self.goal == "no_loss" else self.without_needless_refunds(plan, pools))
        for source in self.cheapest_refunds(Plan(), pools, points)[-3:]:
            alt = self.spend(source, self.open_points(source, pools), strict=False)
            if self.goal != "no_loss":
                alt = self.without_needless_refunds(alt, pools)
            if self.allowed_everywhere(alt):
                finals.append(alt)
        return finals

    def _eligible_plans(self, finals: list[Plan]) -> list[tuple[Plan, Stats]]:
        plans = {p.key: p for p in [*finals, *reversed(self.accepted)] if p.add or p.remove}
        out: list[tuple[Plan, Stats]] = []
        for p in plans.values():
            s = self._known.get((p.key, 0))
            if s is None or (self.goal != "no_loss" and self.value(s) < _MIN_GAIN):
                continue
            out.append((p, s))
        return out

    def run(self, mode: str, points: int, pools: set[int], attributes: list[dict[str, object]]) -> list[Plan]:
        """Plans worth reporting, best first."""
        finals: list[Plan] = []
        try:
            self.choose_attribute(attributes, sorted(pools))
            if mode == "next":
                pool = max(pools)
                finals.append(self.spend(Plan(), {pool: points}))
                finals.append(self.spend(Plan(), {pool: points}, by_total=True))
            else:
                finals.extend(self._run_respec(points, pools))
        except _OutOfBudget:
            pass  # report the best of what was finished
        known = self._eligible_plans(finals)
        # Among equals the plan that frees more points wins
        known.sort(key=lambda ps: (-round(self.value(ps[1]), 3), len(ps[0].add) - len(ps[0].remove)))
        return [p for p, _ in known]


def _changes(
    before: Sequence[RowDict], after: Sequence[RowDict], hidden: set[str]
) -> list[dict[str, object]]:
    return compute_changes(before, after, hidden)


def _canonical(nid: int) -> str:
    from app.passive_tree import get_passive_tree

    return get_passive_tree().canonical_id(str(nid))


def _summary(result: dict[str, object]) -> str:
    return build_summary(result)


def _validate_request(goal: str, mode: str, points: int) -> None:
    if goal not in GOALS or mode not in MODES or not 1 <= points <= MAX_POINTS:
        raise RespecError("bad_request", f"Use goal {'/'.join(GOALS)}, mode {'/'.join(MODES)} and 1-{MAX_POINTS} points.")


def _load_validated_state(
    build_xml: str, engine: TreeEngine, *, goal: str, points: int, weapon_set: int | None
) -> tuple[dict[str, object], int, str]:
    state = engine.tree_state(build_xml, points)
    if not state:
        raise RespecError(
            "calculation_failed",
            str(getattr(engine, "last_error", "") or "") or "PoB2 could not read this passive tree.",
        )
    active = as_int(state.get("active_weapon_set"))
    if weapon_set not in (None, SHARED, active):
        raise RespecError(
            "wrong_weapon_set",
            f"PoB2 calculates this build with weapon set {active}, so only that set and shared passives can be measured. "
            f"Select weapon set {weapon_set} in PoB2 and load the build again.",
        )
    dps_key = dps_stat(state)
    if goal != "ehp" and not as_str_dict(state.get("base")).get(dps_key):
        raise RespecError(
            "no_dps",
            "PoB2 shows no DPS for this build, so passives that add damage would look useless. Sync PoB2 again: the app "
            "then chooses a skill that deals damage, if the build has one. Or use the EHP goal.",
        )
    return state, active, dps_key


def _pick_verified_plan(
    search: _Search, candidates: list[Plan], build_xml: str, engine: TreeEngine
) -> tuple[dict[str, object] | None, Plan | None]:
    for plan in candidates[:_FALLBACK_PLANS]:
        fresh = _recalculated(search, plan, build_xml, engine)
        if fresh:
            return fresh, plan
    return None, None


def _build_entries(
    search: _Search,
    chosen: Plan | None,
    without_effect: set[int],
    choice: str | None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    if chosen is None:
        return [], []
    remove = [
        format_plan_entry(
            search.tree.nodes[nid], _canonical(nid), search.tree.allocated[nid], idx,
            added=False, choice=choice, no_effect=nid in without_effect,
        )
        for idx, nid in enumerate(search.tree.remove_order(chosen), 1)
    ]
    add = [
        format_plan_entry(
            search.tree.nodes[nid], _canonical(nid), node_mode, idx,
            added=True, choice=choice, no_effect=False,
        )
        for idx, (nid, node_mode) in enumerate(search.tree.add_order(chosen), 1)
    ]
    return remove, add


def _extract_applied_sides(
    applied: dict[str, object] | None, base_stats: Stats, dps_key: str
) -> tuple[Stats, Stats, set[int], list[dict[str, object]]]:
    if not applied:
        return base_stats, base_stats, set(), []
    before_side = as_str_dict(applied.get("before"))
    after_side = as_str_dict(applied.get("after"))
    changes = _changes(
        as_dict_list(before_side.get("rows")),
        as_dict_list(after_side.get("rows")),
        {dps_key, "TotalEHP"},
    )
    return (
        as_str_dict(before_side.get("stats")),
        as_str_dict(after_side.get("stats")),
        as_int_set(applied.get("without_effect")),
        changes,
    )


def _assemble_result(
    search: _Search,
    state: dict[str, object],
    applied: dict[str, object] | None,
    chosen: Plan | None,
    *,
    goal: str,
    mode: str,
    points: int,
    weapon_set: int | None,
    active: int,
    dps_key: str,
    started: float,
) -> dict[str, object]:
    before, after, without_effect, changes = _extract_applied_sides(
        applied, as_str_dict(state.get("base")), dps_key
    )
    remove, add = _build_entries(search, chosen, without_effect, attribute_choice_name(state, search.attribute))
    points_left = (points if mode == "next" else len(remove)) - len(add)
    result: dict[str, object] = {
        "ok": True, "goal": goal, "mode": mode, "points": points, "weapon_set": weapon_set,
        "active_weapon_set": active, "dps_stat": dps_key, "main_skill": state.get("main_skill"),
        "remove": remove, "add": add, "points_left": points_left,
        "before": {"dps": as_float(before.get(dps_key)), "ehp": as_float(before.get("TotalEHP"))},
        "after": {"dps": as_float(after.get(dps_key)), "ehp": as_float(after.get("TotalEHP"))},
        "dps_pct": round(pct(before.get(dps_key), after.get(dps_key)), 2),
        "ehp_pct": round(pct(before.get("TotalEHP"), after.get("TotalEHP")), 2),
        "changes": changes,
        "other_sets": format_other_sets(applied, search.other_sets, dps_key),
        "kept_not_calculated": [
            as_str(n.get("name")) for n in search.tree.nodes.values() if n.get("lock") == "not_calculated"
        ],
        "kept_condition_off": format_kept_condition_off(search.tree.nodes.values()),
        "evaluations": search.evaluations, "search_complete": search.complete,
        "seconds": round(time.monotonic() - started, 2),
        "message": "" if chosen else "No passive change was found that helps this goal within the points and limits.",
    }
    result["summary"] = _summary(result)
    return result


def find_plan(
    build_xml: str,
    engine: TreeEngine,
    *,
    goal: str = "no_loss",
    points: int = 5,
    mode: str = "respec",
    weapon_set: int | None = None,
    seconds: float = SEARCH_SECONDS,
    max_evaluations: int = MAX_EVALUATIONS,
) -> dict[str, object]:
    """The best passive change found for ``build_xml``; raises RespecError when none can be calculated."""
    _validate_request(goal, mode, points)
    started = time.monotonic()
    state, active, dps_key = _load_validated_state(build_xml, engine, goal=goal, points=points, weapon_set=weapon_set)
    pools = compute_pools(weapon_set, mode, active)
    search = _Search(
        state,
        lambda variants, budget, chosen_set: engine.try_tree(build_xml, variants, budget, chosen_set),
        goal,
        seconds=seconds,
        max_evaluations=max_evaluations,
    )
    candidates = search.run(mode, points, pools, as_dict_list(state.get("attribute_options")))
    applied, chosen = _pick_verified_plan(search, candidates, build_xml, engine)
    return _assemble_result(
        search, state, applied, chosen,
        goal=goal, mode=mode, points=points, weapon_set=weapon_set, active=active, dps_key=dps_key, started=started,
    )


def passive_respec(
    build_xml: str,
    engine: RespecEngine,
    *,
    goal: str = "no_loss",
    points: int = 5,
    mode: str = "respec",
    weapon_set: int | None = None,
    seconds: float = SEARCH_SECONDS,
    max_evaluations: int = MAX_EVALUATIONS,
) -> dict[str, object]:
    """``find_plan``, with every reason for having no result as ``{"ok": false, "error", "message"}``."""
    if not engine.available():
        why = engine.unavailable_reason() or {"code": "pob2_not_installed"}
        retry_raw = why.get("retry_in_s")
        retry_in_s = as_int(retry_raw) if retry_raw is not None else None
        detail = as_str(why.get("error")) or None
        reason = character_unavailable(as_str(why.get("code"), "pob2_not_installed"), detail=detail, retry_in_s=retry_in_s)
        return {"ok": False, "error": reason["code"], "message": reason["message"]}
    try:
        return find_plan(
            build_xml, engine, goal=goal, points=points, mode=mode,
            weapon_set=weapon_set, seconds=seconds, max_evaluations=max_evaluations,
        )
    except RespecError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def _expected_allocated(search: _Search, plan: Plan, before_alloc: dict[str, int]) -> dict[str, int]:
    expected = {nid: mode for nid, mode in before_alloc.items() if int(nid) not in plan.remove}
    for nid, mode in plan.add:
        expected[str(nid)] = SHARED if search.tree.nodes[nid].get("global_only") else mode
    return expected


def _recalculated(
    search: _Search, plan: Plan, build_xml: str, engine: TreeEngine
) -> dict[str, object] | None:
    """PoB2's own before/after of the plan, or None when the changed build is not what the search expected."""
    variant = search.variant(plan)
    add_list = as_dict_list(variant.get("add"))
    remove_list = as_int_list(variant.get("remove"))
    applied = engine.apply_tree(build_xml, add_list, remove_list, search.other_sets)
    if not applied:
        return None
    before, after = as_str_dict(applied.get("before")), as_str_dict(applied.get("after"))
    expected = _expected_allocated(search, plan, as_str_int_dict(before.get("allocated")))
    if as_str_int_dict(after.get("allocated")) != expected:
        return None
    if not search.allowed(as_str_dict(after.get("stats")), as_str_dict(before.get("stats"))):
        return None
    after_sets = as_stats_map(after.get("other_sets"))
    before_sets = as_stats_map(before.get("other_sets"))
    for s in search.other_sets:
        if not search.allowed(after_sets.get(str(s), {}), before_sets.get(str(s), {}), other_set=True):
            return None
    return applied


# The last result the chat tool made in each session, until the answer it belongs to is finished
_chat_results: dict[str, dict[str, object]] = {}


def remember_for_chat(session_id: str, result: dict[str, object]) -> None:
    _chat_results[session_id] = result


def take_chat_result(session_id: str | None) -> dict[str, object] | None:
    return _chat_results.pop(session_id or "", None)
