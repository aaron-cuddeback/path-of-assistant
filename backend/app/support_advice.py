"""Which support gems raise a build's damage, measured by putting each one into the skill in PoB2.

A gem's text does not tell: 30% penetration is worth little to a build that already penetrates, and
attack speed a lot. So every support that fits is calculated, alone and in place of the current ones.
PoB2 counts some supports as if their condition always held ("usable after you have moved 10 metres"),
so those are listed apart and never part of the proposed swaps. Others it counts as never met until its
Config says so (Momentum's "Moved 2m during Skill use?"): an equipped one is labelled ``condition_off`` and kept.
So is one PoB2 has no calculation for at all (Vampirism): what little it shows is a side effect, like the cost.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from app._advice_types import as_dict as _as_dict
from app._advice_types import as_dict_list as _as_dict_list
from app._advice_types import as_float as _as_float
from app._advice_types import as_int as _as_int
from app._advice_types import as_str_list as _as_str_list
from app._advice_types import is_obj_mapping as _is_obj_mapping
from app._advice_types import is_obj_seq as _is_obj_seq
from app.pob_gems import GemDict, can_support, load_gems, parse_gem_dict

StatsDict = dict[str, object]
Variant = dict[int, GemDict | None]


class SupportEngine(Protocol):
    def skill_details(self, build_xml: str) -> Sequence[Mapping[str, object]] | None: ...

    def try_supports(
        self,
        build_xml: str,
        group: int,
        variants: list[list[dict[str, object]]],
        budget_s: float,
    ) -> Mapping[str, object] | None: ...

    def support_conditions(self, build_xml: str, group: int) -> Sequence[Mapping[str, object]] | None: ...


MAX_TIER = 5
MIN_GAIN = 0.01  # smaller differences are not worth a gem
UTILITY_BELOW = 0.005  # a support that changes the damage by less was put in for something else
SKILLS_WITHOUT_NAME = 3
SHORTLIST = 25  # best supports of the first look that are tried in every socket
MAX_SOCKETS = 5
TRY_BUDGET_S = 20.0

_ATTRS: tuple[str, ...] = ("Str", "Dex", "Int")
_SUMMARY_STATS: tuple[tuple[str, str], ...] = (
    ("Speed", "uses_per_second"),
    ("ManaPerSecondCost", "mana_per_second"),
    ("ManaCost", "mana_cost"),
    ("AreaOfEffectRadiusMetres", "area_radius_m"),
)

# Text of supports PoB2 rates too high: a condition it takes as met, or a price it does not see
_CONDITION_RE = re.compile(
    r"unusable|only usable|become usable|cannot|consume|within \d|or further|further than|each second|recently|until|"
    r"\bagainst\b|enemies (?:that|affected|with|on)|\bif\b|\bwhen\b|\blost\b|low life|full life|one in every|"
    r"while (?!using supported)|after |\bper\b|for each|sacrifice|chance to not",
    re.IGNORECASE,
)

_NOTE = (
    "Each skill's own damage with its supports exchanged in PoB2, with the build's Config. `swaps` build on each other in this "
    "order. `utility` supports do not change this skill's damage: they are there for something else and were left in. "
    "`condition_off` supports wait for a condition that is off in PoB2's Config, so `dps_percent` is not what they give in play "
    "(`dps_percent_if_met` is, while the condition holds) and they were left in: taking one out is only right when the player "
    "never meets the condition. PoB2 does not offer the option for every skill. "
    "`not_calculated` lists effects of a support that PoB2 cannot calculate, so its `dps_percent` leaves them out. With "
    "`nothing_calculated` that is all it does: its worth is unknown, not low, and it was left in. "
    "`only_under_a_condition`: PoB2 counts the condition or price in the text as always met or free, so the number is an upper "
    "bound. A support in none of the lists fits but adds no measured damage here (or only at a distance or state the Config does "
    "not have, like Longshot). Lineage supports were left out. How many support sockets the player has is not known."
)


@dataclass(frozen=True)
class _Look:
    gem: GemDict
    variant: Variant
    stats: StatsDict


@dataclass(frozen=True)
class _SwapContext:
    skill: _Skill
    shortlist: list[GemDict]
    base_dps: float


def _gem_name(gem: Mapping[str, object]) -> str:
    return str(gem.get("name") or "")


def _dps(stats: Mapping[str, object] | None) -> float:
    if not stats:
        return 0.0
    return _as_float(stats.get("CombinedDPS")) or _as_float(stats.get("MinionDPS"))


def _effects(gem: Mapping[str, object]) -> str:
    return " / ".join(_as_str_list(gem.get("effects")))


def is_conditional(gem: Mapping[str, object]) -> bool:
    return bool(_CONDITION_RE.search(_effects(gem)))


_is_conditional = is_conditional


def _families(gem: Mapping[str, object] | None) -> set[str]:
    if not gem:
        return set()
    return set(_as_str_list(gem.get("family")))


def wearable(stats: Mapping[str, object], base: Mapping[str, object]) -> bool:
    """False when the change is what breaks an attribute requirement or overspends Spirit."""
    for attribute in _ATTRS:
        short = _as_float(stats.get(f"Req{attribute}")) - _as_float(stats.get(attribute))
        base_short = _as_float(base.get(f"Req{attribute}")) - _as_float(base.get(attribute))
        if short > 0 and short > base_short:
            return False
    spirit = _as_float(stats.get("SpiritUnreserved"))
    return spirit >= 0 or spirit >= _as_float(base.get("SpiritUnreserved"))


def percent(new: float, old: float) -> float:
    return round((new / old - 1) * 100, 1) if old else 0.0


def _summary(stats: Mapping[str, object]) -> dict[str, float | int]:
    out: dict[str, float | int] = {"dps": round(_dps(stats))}
    for key, label in _SUMMARY_STATS:
        val = _as_float(stats.get(key))
        if val:
            out[label] = round(val, 2)
    return out


def _socket_map(entry_gems: Sequence[Mapping[str, object]], by_name: dict[str, GemDict]) -> dict[int, GemDict]:
    sockets: dict[int, GemDict] = {}
    for place, gem in enumerate(entry_gems, start=1):
        if gem.get("support"):
            name = _gem_name(gem)
            sockets[place] = by_name.get(name) or {"name": name}
    return sockets


class _Skill:
    """One skill of the build and the supports that can go into it."""

    def __init__(
        self,
        build_xml: str,
        engine: SupportEngine,
        entry: Mapping[str, object],
        active: Mapping[str, object],
        *,
        gems: Sequence[GemDict],
    ) -> None:
        self.build_xml = build_xml
        self.engine = engine
        self.entry = _as_dict(entry)
        self.active = _as_dict(active)
        self.base: StatsDict = {}
        entry_gems = _as_dict_list(self.entry.get("gems"))
        by_name = {_gem_name(g): g for g in gems if g.get("support")}
        self.sockets: dict[int, GemDict] = _socket_map(entry_gems, by_name)
        self.free_place = len(entry_gems) + 1

    def measure(self, variants: Sequence[Variant]) -> list[StatsDict | None]:
        """Stats of the skill for each {place: support, or None for an empty socket}."""
        payload: list[list[dict[str, object]]] = [
            [{"index": place, **({"gem": gem_id} if gem and (gem_id := gem.get("id")) is not None else {})} for place, gem in variant.items()]
            for variant in variants
        ]
        answer = self.engine.try_supports(self.build_xml, _as_int(self.entry.get("index")), payload, TRY_BUDGET_S)
        if answer is None:
            raise RuntimeError("PoB2 did not answer")
        self.base = _as_dict(answer.get("base"))
        raw_results = answer.get("results")
        if not _is_obj_seq(raw_results):
            return []
        return [self._filter_result(r) for r in raw_results]

    def _filter_result(self, raw: object) -> StatsDict | None:
        if not _is_obj_mapping(raw):
            return None
        stats = _as_dict(raw)
        return stats if stats and wearable(stats, self.base) else None

    def waiting(self) -> dict[int, tuple[list[str], float]]:
        """{place: (conditions, share of the damage with them on)} of the supports whose condition PoB2 has off."""
        out: dict[int, tuple[list[str], float]] = {}
        entries = self.engine.support_conditions(self.build_xml, _as_int(self.entry.get("index"))) or []
        for raw_entry in entries:
            entry = _as_dict(raw_entry)
            without = _as_dict(entry.get("without"))
            without_dps = _dps(without)
            if without_dps:
                with_stats = _as_dict(entry.get("with"))
                out[_as_int(entry.get("index"))] = (
                    _as_str_list(entry.get("conditions")),
                    _dps(with_stats) / without_dps - 1,
                )
        return out

    def fits(self, gem: Mapping[str, object], place: int, sockets: Mapping[int, GemDict]) -> bool:
        """One support of a family per skill, and no gem twice."""
        name = _gem_name(gem)
        families = _families(gem)
        for at, other in sockets.items():
            if at == place:
                continue
            if _gem_name(other) == name or (_families(other) & families):
                return False
        return True


def _apply_share_status(
    row: dict[str, object],
    share: float,
    waiting_entry: tuple[list[str], float] | None,
    keep_in: bool,
) -> bool:
    row["dps_percent"] = round(share * 100, 1)
    conditions, share_if_met = waiting_entry if waiting_entry is not None else ([], share)
    if share_if_met - share >= UTILITY_BELOW:
        row["condition_off"] = conditions
        row["dps_percent_if_met"] = round(share_if_met * 100, 1)
        return True
    if abs(share) < UTILITY_BELOW and not keep_in:
        row["utility"] = True
        return True
    return keep_in


def _current_support_row(
    gem: GemDict,
    stats: StatsDict | None,
    base_dps: float,
    waiting_entry: tuple[list[str], float] | None,
) -> tuple[dict[str, object], bool]:
    row: dict[str, object] = {"name": _gem_name(gem), "effects": _effects(gem)}
    if not_calc := gem.get("not_calculated"):
        row["not_calculated"] = not_calc
    keep_in = bool(gem.get("nothing_calculated"))
    if keep_in:
        row["nothing_calculated"] = True
    removed_dps = _dps(stats)
    if removed_dps:
        keep_in = _apply_share_status(row, base_dps / removed_dps - 1, waiting_entry, keep_in)
    return row, keep_in


def _current_support_rows(
    skill: _Skill,
    places: list[int],
    removed: Sequence[StatsDict | None],
    base_dps: float,
    *,
    waiting: Mapping[int, tuple[list[str], float]],
) -> tuple[list[dict[str, object]], set[int]]:
    current: list[dict[str, object]] = []
    left_in: set[int] = set()
    for place, stats in zip(places, removed, strict=False):
        row, keep_in = _current_support_row(skill.sockets[place], stats, base_dps, waiting.get(place))
        if keep_in:
            left_in.add(place)
        current.append(row)
    return current, left_in


def _matching_places(skill: _Skill, gem: Mapping[str, object]) -> list[int]:
    name = _gem_name(gem)
    families = _families(gem)
    return [p for p, now in skill.sockets.items() if _gem_name(now) == name or bool(_families(now) & families)]


def _first_look_variants(skill: _Skill, candidates: Sequence[GemDict]) -> list[tuple[GemDict, Variant]]:
    first: list[tuple[GemDict, Variant]] = []
    for gem in candidates:
        name = _gem_name(gem)
        same = _matching_places(skill, gem)
        if any(_gem_name(skill.sockets[p]) == name for p in same) or len(same) > 1:
            continue
        target_place = same[0] if same else skill.free_place
        first.append((gem, {target_place: gem}))
    return first


def _dedupe_by_family(looks: list[_Look]) -> list[_Look]:
    kept: list[_Look] = []
    seen_families: set[str] = set()
    for look in looks:
        fams = _families(look.gem)
        if fams & seen_families:
            continue
        kept.append(look)
        seen_families.update(fams)
    return kept


def _measure_looks(skill: _Skill, candidates: Sequence[GemDict], base_dps: float) -> list[_Look]:
    first = _first_look_variants(skill, candidates)
    results = skill.measure([variant for _, variant in first])
    threshold = base_dps * (1 + MIN_GAIN)
    looks = [
        _Look(gem=gem, variant=variant, stats=stats)
        for (gem, variant), stats in zip(first, results, strict=False)
        if stats is not None and _dps(stats) > threshold
    ]
    looks.sort(key=lambda look: -_dps(look.stats))
    return _dedupe_by_family(looks)


def _format_look_row(gem: Mapping[str, object], stats: Mapping[str, object], base_dps: float) -> dict[str, object]:
    out: dict[str, object] = {
        "name": _gem_name(gem),
        "tier": gem.get("tier"),
        "dps_percent": percent(_dps(stats), base_dps),
        "effects": _effects(gem),
    }
    if not gem.get("tier"):
        out["not_from_uncut_gems"] = True
    return out


def _candidate_changes(
    ctx: _SwapContext,
    sockets: Mapping[int, GemDict],
    open_places: list[int],
) -> list[tuple[int, GemDict]]:
    return [
        (place, gem)
        for place in open_places
        for gem in ctx.shortlist
        if ctx.skill.fits(gem, place, sockets) and _gem_name(gem) != _gem_name(sockets[place])
    ]


def _best_single_swap(
    ctx: _SwapContext,
    sockets: Mapping[int, GemDict],
    open_places: list[int],
    stats_now: Mapping[str, object],
) -> tuple[int, GemDict, StatsDict] | None:
    changes = _candidate_changes(ctx, sockets, open_places)
    kept = {place: gem for place, gem in sockets.items() if gem is not ctx.skill.sockets[place]}
    results = ctx.skill.measure([{**kept, place: gem} for place, gem in changes])
    best = max(zip(changes, results, strict=False), key=lambda pair: _dps(pair[1]), default=None)
    if best is None:
        return None
    (place, gem), stats = best
    if stats is None or _dps(stats) <= _dps(stats_now) * (1 + MIN_GAIN):
        return None
    return place, gem, stats


def _find_swaps(
    ctx: _SwapContext,
    places: list[int],
    left_in: set[int],
) -> tuple[list[dict[str, object]], StatsDict]:
    sockets = dict(ctx.skill.sockets)
    stats_now = ctx.skill.base
    swaps: list[dict[str, object]] = []
    open_places = [place for place in places if place not in left_in]
    for _ in range(len(open_places)):
        chosen = _best_single_swap(ctx, sockets, open_places, stats_now)
        if chosen is None:
            break
        place, gem, stats = chosen
        swaps.append(
            {
                "take_out": _gem_name(sockets[place]),
                "put_in": _gem_name(gem),
                "tier": gem.get("tier"),
                "effects": _effects(gem),
                "gain_percent": percent(_dps(stats), _dps(stats_now)),
                "after": _summary(stats),
            }
        )
        open_places.remove(place)
        sockets[place] = gem
        stats_now = stats
    return swaps, stats_now


def _steady_looks(looks: Sequence[_Look]) -> list[_Look]:
    return [look for look in looks if not is_conditional(look.gem) and look.gem.get("tier")]


def _format_look_rows(looks: Sequence[_Look], base_dps: float, limit: int) -> list[dict[str, object]]:
    return [_format_look_row(lk.gem, lk.stats, base_dps) for lk in looks[:limit]]


def _free_socket_rows(skill: _Skill, looks: Sequence[_Look], base_dps: float) -> list[dict[str, object]]:
    return _format_look_rows([lk for lk in _steady_looks(looks) if skill.free_place in lk.variant], base_dps, 6)


def _special_look_rows(looks: Sequence[_Look], base_dps: float) -> list[dict[str, object]]:
    special = [lk for lk in looks if not is_conditional(lk.gem) and not lk.gem.get("tier")]
    return _format_look_rows(special, base_dps, 4)


def _attach_extra_look_lists(
    out: dict[str, object],
    skill: _Skill,
    looks: Sequence[_Look],
    base_dps: float,
) -> None:
    if len(skill.sockets) < MAX_SOCKETS:
        out["if_a_support_socket_is_free"] = _free_socket_rows(skill, looks, base_dps)
    out["only_under_a_condition"] = _format_look_rows([lk for lk in looks if is_conditional(lk.gem)], base_dps, 6)
    special = _special_look_rows(looks, base_dps)
    if special:
        out["not_from_uncut_gems"] = special


def _advise(skill: _Skill, candidates: Sequence[GemDict]) -> dict[str, object]:
    places = list(skill.sockets)
    removed = skill.measure([{place: None} for place in places])
    base_dps = _dps(skill.base)
    current, left_in = _current_support_rows(skill, places, removed, base_dps, waiting=skill.waiting())
    looks = _measure_looks(skill, candidates, base_dps)
    shortlist = [look.gem for look in _steady_looks(looks)[:SHORTLIST]]
    swaps, stats_now = _find_swaps(_SwapContext(skill=skill, shortlist=shortlist, base_dps=base_dps), places, left_in)
    out: dict[str, object] = {
        "skill": _gem_name(skill.active),
        "now": _summary(skill.base),
        "current_supports": current,
        "swaps": swaps,
    }
    if swaps:
        out["after_all_swaps"] = {**_summary(stats_now), "dps_percent": percent(_dps(stats_now), base_dps)}
    _attach_extra_look_lists(out, skill, looks, base_dps)
    return out


def _normalize_gems(raw: Sequence[Mapping[str, object]] | None) -> list[GemDict]:
    if not raw:
        return []
    return [parse_gem_dict(_as_dict(gem)) for gem in raw]


def _active_map(gems: Sequence[GemDict]) -> dict[str, GemDict]:
    non_supports = [g for g in gems if not g.get("support")]
    ordered = sorted(non_supports, key=lambda g: not (g.get("from_item") or g.get("from_tree")))
    return {_gem_name(g): g for g in ordered}


def _entry_active(entry: Mapping[str, object], actives: Mapping[str, GemDict]) -> GemDict | None:
    if not entry.get("enabled"):
        return None
    for gem in _as_dict_list(entry.get("gems")):
        if not gem.get("support") and gem.get("enabled", True):
            active = actives.get(_gem_name(gem))
            return active if active and not active.get("unsupportable") else None
    return None


def _find_build_skills(
    details: Sequence[Mapping[str, object]],
    gems: Sequence[GemDict],
) -> list[tuple[dict[str, object], GemDict]]:
    actives = _active_map(gems)
    found: list[tuple[dict[str, object], GemDict]] = []
    for raw_entry in details:
        entry = _as_dict(raw_entry)
        active = _entry_active(entry, actives)
        if active is not None:
            found.append((entry, active))
    return found


def _select_named_skill(
    found: list[tuple[dict[str, object], GemDict]],
    skill: str,
    names: list[str],
) -> tuple[list[tuple[dict[str, object], GemDict]] | None, dict[str, object] | None]:
    wanted = skill.strip().lower()
    exact = [f for f in found if _gem_name(f[1]).lower() == wanted]
    chosen = exact or [f for f in found if wanted in _gem_name(f[1]).lower()]
    if chosen:
        return chosen[:1], None
    return None, {
        "ok": False,
        "error": "unknown_skill",
        "message": f"The build has no active skill '{skill}'.",
        "skills": names,
    }


def _has_support_and_dps(pair: tuple[dict[str, object], GemDict]) -> bool:
    entry = pair[0]
    has_support = any(g.get("support") for g in _as_dict_list(entry.get("gems")))
    return has_support and _dps(_as_dict(entry.get("stats"))) > 0


def _select_skills(
    found: list[tuple[dict[str, object], GemDict]],
    skill: str | None,
    names: list[str],
) -> tuple[list[tuple[dict[str, object], GemDict]] | None, dict[str, object] | None]:
    if skill:
        return _select_named_skill(found, skill, names)
    supported = [f for f in found if _has_support_and_dps(f)]
    supported.sort(key=lambda f: (not f[0].get("main"), -_dps(_as_dict(f[0].get("stats")))))
    return supported[:SKILLS_WITHOUT_NAME], None


def _is_excluded_support(gem: GemDict) -> bool:
    return bool(gem.get("legacy") or gem.get("hidden") or gem.get("from_item") or gem.get("from_tree") or gem.get("lineage"))


def _is_usable_support(gem: GemDict, max_tier: int | None) -> bool:
    if not gem.get("support") or _is_excluded_support(gem):
        return False
    return max_tier is None or 0 < _as_int(gem.get("tier")) <= max_tier


def _usable_supports(gems: Sequence[GemDict], max_tier: int | None) -> list[GemDict]:
    return [gem for gem in gems if _is_usable_support(gem, max_tier)]


def _advise_selected(
    chosen: Sequence[tuple[dict[str, object], GemDict]],
    build_xml: str,
    engine: SupportEngine,
    gems: Sequence[GemDict],
    *,
    max_tier: int | None,
) -> tuple[list[dict[str, object]], list[str]]:
    usable = _usable_supports(gems, max_tier)
    skills: list[dict[str, object]] = []
    not_measured: list[str] = []
    for entry, active in chosen:
        active_name = _gem_name(active)
        if not _dps(_as_dict(entry.get("stats"))):
            not_measured.append(active_name)
            continue
        candidates = [g for g in usable if can_support(g, active)]
        try:
            skills.append(_advise(_Skill(build_xml, engine, entry, active, gems=gems), candidates))
        except RuntimeError:
            not_measured.append(active_name)
    return skills, not_measured


def _build_advice_result(
    skills: list[dict[str, object]],
    not_measured: list[str],
    names: list[str],
    max_tier: int | None,
) -> dict[str, object]:
    done = {str(s["skill"]) for s in skills} | set(not_measured)
    return {
        "ok": True,
        "source": "Path of Building 2",
        "max_tier": max_tier,
        "skills": skills,
        "not_measured": not_measured,
        "other_skills": [name for name in names if name not in done],
        "note": _NOTE,
    }


def support_advice(
    build_xml: str,
    engine: SupportEngine,
    skill: str | None = None,
    max_tier: int | None = None,
) -> dict[str, object]:
    """Measured support swaps for one skill, or for the skills with the most damage."""
    gems = _normalize_gems(load_gems())
    details = engine.skill_details(build_xml) if gems else None
    if not gems or not details:
        return {"ok": False, "error": "not_available", "message": "Path of Building 2 could not calculate this build."}
    found = _find_build_skills(details, gems)
    names = [_gem_name(active) for _, active in found]
    chosen, problem = _select_skills(found, skill, names)
    if problem is not None or chosen is None:
        return problem or {"ok": False, "error": "unknown_skill", "skills": names}
    skills, not_measured = _advise_selected(chosen, build_xml, engine, gems, max_tier=max_tier)
    return _build_advice_result(skills, not_measured, names, max_tier)
