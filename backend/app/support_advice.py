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
from typing import Any

from app.pob_gems import can_support, load_gems

MAX_TIER = 5
MIN_GAIN = 0.01  # smaller differences are not worth a gem
UTILITY_BELOW = 0.005  # a support that changes the damage by less was put in for something else
SKILLS_WITHOUT_NAME = 3
SHORTLIST = 25  # best supports of the first look that are tried in every socket
MAX_SOCKETS = 5
TRY_BUDGET_S = 20.0

# Text of supports PoB2 rates too high: a condition it takes as met, or a price it does not see
_CONDITION_RE = re.compile(
    r"unusable|only usable|become usable|cannot|consume|within \d|or further|further than|each second|recently|until|"
    r"\bagainst\b|enemies (?:that|affected|with|on)|\bif\b|\bwhen\b|\blost\b|low life|full life|one in every|"
    r"while (?!using supported)|after |\bper\b|for each|sacrifice|chance to not",
    re.IGNORECASE,
)


def _dps(stats: dict[str, Any] | None) -> float:
    stats = stats or {}
    return float(stats.get("CombinedDPS") or 0) or float(stats.get("MinionDPS") or 0)


def _effects(gem: dict[str, Any]) -> str:
    return " / ".join(gem.get("effects") or [])


def _is_conditional(gem: dict[str, Any]) -> bool:
    return bool(_CONDITION_RE.search(_effects(gem)))


def _families(gem: dict[str, Any] | None) -> set[str]:
    return set((gem or {}).get("family") or [])


def _wearable(stats: dict[str, Any], base: dict[str, Any]) -> bool:
    """False when the change is what breaks an attribute requirement or overspends Spirit."""
    for attribute in ("Str", "Dex", "Int"):
        short = stats.get(f"Req{attribute}", 0) - stats.get(attribute, 0)
        if short > 0 and short > base.get(f"Req{attribute}", 0) - base.get(attribute, 0):
            return False
    spirit = stats.get("SpiritUnreserved", 0)
    return spirit >= 0 or spirit >= base.get("SpiritUnreserved", 0)


def _percent(new: float, old: float) -> float:
    return round((new / old - 1) * 100, 1) if old else 0.0


def _summary(stats: dict[str, Any]) -> dict[str, float]:
    out = {"dps": round(_dps(stats))}
    for key, label in (("Speed", "uses_per_second"), ("ManaPerSecondCost", "mana_per_second"), ("ManaCost", "mana_cost"), ("AreaOfEffectRadiusMetres", "area_radius_m")):
        if stats.get(key):
            out[label] = round(stats[key], 2)
    return out


class _Skill:
    """One skill of the build and the supports that can go into it."""

    def __init__(self, build_xml: str, engine: Any, entry: dict[str, Any], active: dict[str, Any], gems: list[dict[str, Any]]):
        self.build_xml, self.engine, self.entry, self.active = build_xml, engine, entry, active
        by_name = {g["name"]: g for g in gems if g.get("support")}
        # Place in the skill's gem list -> the support there now
        self.sockets = {
            place: by_name.get(gem["name"]) or {"name": gem["name"]}
            for place, gem in enumerate(entry["gems"], start=1)
            if gem.get("support")
        }
        self.free_place = len(entry["gems"]) + 1

    def measure(self, variants: list[dict[int, dict[str, Any] | None]]) -> list[dict[str, Any] | None]:
        """Stats of the skill for each {place: support, or None for an empty socket}."""
        payload = [
            [{"index": place, **({"gem": gem["id"]} if gem else {})} for place, gem in variant.items()] for variant in variants
        ]
        answer = self.engine.try_supports(self.build_xml, self.entry["index"], payload, TRY_BUDGET_S)
        if answer is None:
            raise RuntimeError("PoB2 did not answer")
        self.base = answer["base"]
        return [r if r and _wearable(r, self.base) else None for r in answer["results"]]

    def waiting(self) -> dict[int, tuple[list[str], float]]:
        """{place: (conditions, share of the damage with them on)} of the supports whose condition PoB2 has off."""
        out = {}
        for entry in self.engine.support_conditions(self.build_xml, self.entry["index"]) or []:
            if _dps(entry["without"]):
                out[entry["index"]] = (entry["conditions"], _dps(entry["with"]) / _dps(entry["without"]) - 1)
        return out

    def fits(self, gem: dict[str, Any], place: int, sockets: dict[int, dict[str, Any]]) -> bool:
        """One support of a family per skill, and no gem twice."""
        others = [other for at, other in sockets.items() if at != place]
        return not any(other["name"] == gem["name"] or _families(other) & _families(gem) for other in others)


def _advise(skill: _Skill, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    places = list(skill.sockets)
    removed = skill.measure([{place: None} for place in places])
    base_dps = _dps(skill.base)
    waiting = skill.waiting()
    current, left_in = [], set()
    for place, stats in zip(places, removed):
        gem = skill.sockets[place]
        share = base_dps / _dps(stats) - 1 if _dps(stats) else None
        row: dict[str, Any] = {"name": gem["name"], "effects": _effects(gem)}
        if gem.get("not_calculated"):
            row["not_calculated"] = gem["not_calculated"]
        if gem.get("nothing_calculated"):
            left_in.add(place)
            row["nothing_calculated"] = True
        if share is not None:
            row["dps_percent"] = round(share * 100, 1)
            conditions, share_if_met = waiting.get(place, ([], share))
            if share_if_met - share >= UTILITY_BELOW:
                left_in.add(place)
                row["condition_off"] = conditions
                row["dps_percent_if_met"] = round(share_if_met * 100, 1)
            elif abs(share) < UTILITY_BELOW and place not in left_in:
                left_in.add(place)
                row["utility"] = True
        current.append(row)

    # First look: every support on top of the current ones, or in place of its own family
    first: list[tuple[dict[str, Any], dict[int, dict[str, Any] | None]]] = []
    for gem in candidates:
        same = [place for place, now in skill.sockets.items() if now["name"] == gem["name"] or _families(now) & _families(gem)]
        if any(skill.sockets[place]["name"] == gem["name"] for place in same) or len(same) > 1:
            continue
        first.append((gem, {same[0] if same else skill.free_place: gem}))
    looks = [
        (gem, variant, stats)
        for (gem, variant), stats in zip(first, skill.measure([variant for _, variant in first]))
        if stats and _dps(stats) > base_dps * (1 + MIN_GAIN)
    ]
    looks.sort(key=lambda look: -_dps(look[2]))
    # The best tier of a family says enough
    looks = [look for i, look in enumerate(looks) if not any(_families(look[0]) & _families(better[0]) for better in looks[:i])]
    steady = [look for look in looks if not _is_conditional(look[0]) and look[0].get("tier")]

    def row(gem: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any]:
        out = {"name": gem["name"], "tier": gem.get("tier"), "dps_percent": _percent(_dps(stats), base_dps), "effects": _effects(gem)}
        if not gem.get("tier"):
            out["not_from_uncut_gems"] = True
        return out

    # Swaps, best first, each on top of the one before; sockets whose support is there for something else, or is
    # worth more than PoB2 shows, are left alone
    sockets, stats_now, swaps = dict(skill.sockets), skill.base, []
    shortlist = [gem for gem, _, _ in steady[:SHORTLIST]]
    open_places = [place for place in places if place not in left_in]
    for _ in open_places:
        changes = [
            (place, gem)
            for place in open_places
            for gem in shortlist
            if skill.fits(gem, place, sockets) and gem["name"] != sockets[place]["name"]
        ]
        kept = {place: gem for place, gem in sockets.items() if gem is not skill.sockets[place]}
        results = skill.measure([{**kept, place: gem} for place, gem in changes])
        best = max(zip(changes, results), key=lambda pair: _dps(pair[1]), default=None)
        if best is None or _dps(best[1]) <= _dps(stats_now) * (1 + MIN_GAIN):
            break
        (place, gem), stats = best
        swaps.append(
            {
                "take_out": sockets[place]["name"],
                "put_in": gem["name"],
                "tier": gem.get("tier"),
                "effects": _effects(gem),
                "gain_percent": _percent(_dps(stats), _dps(stats_now)),
                "after": _summary(stats),
            }
        )
        open_places.remove(place)
        sockets[place], stats_now = gem, stats

    out: dict[str, Any] = {
        "skill": skill.active["name"],
        "now": _summary(skill.base),
        "current_supports": current,
        "swaps": swaps,
    }
    if swaps:
        out["after_all_swaps"] = {**_summary(stats_now), "dps_percent": _percent(_dps(stats_now), base_dps)}
    if len(places) < MAX_SOCKETS:
        out["if_a_support_socket_is_free"] = [row(gem, s) for gem, variant, s in steady if skill.free_place in variant][:6]
    out["only_under_a_condition"] = [row(gem, s) for gem, _, s in looks if _is_conditional(gem)][:6]
    other = [row(gem, s) for gem, _, s in looks if not _is_conditional(gem) and not gem.get("tier")][:4]
    if other:
        out["not_from_uncut_gems"] = other
    return out


def support_advice(build_xml: str, engine: Any, skill: str | None = None, max_tier: int | None = None) -> dict[str, Any]:
    """Measured support swaps for one skill, or for the skills with the most damage."""
    gems = load_gems()
    details = engine.skill_details(build_xml) if gems else None
    if not gems or not details:
        return {"ok": False, "error": "not_available", "message": "Path of Building 2 could not calculate this build."}
    actives = {g["name"]: g for g in sorted(gems, key=lambda g: not (g.get("from_item") or g.get("from_tree"))) if not g.get("support")}
    found = []
    for entry in details:
        active = next((actives.get(g["name"]) for g in entry["gems"] if not g.get("support") and g.get("enabled", True)), None)
        if entry.get("enabled") and active and not active.get("unsupportable"):
            found.append((entry, active))
    names = [active["name"] for _, active in found]
    if skill:
        wanted = skill.strip().lower()
        chosen = [f for f in found if f[1]["name"].lower() == wanted] or [f for f in found if wanted in f[1]["name"].lower()]
        if not chosen:
            return {"ok": False, "error": "unknown_skill", "message": f"The build has no active skill '{skill}'.", "skills": names}
        chosen = chosen[:1]
    else:
        # A skill without supports is the weapon's own attack or not in use
        chosen = [f for f in found if any(g.get("support") for g in f[0]["gems"]) and _dps(f[0].get("stats"))]
        chosen.sort(key=lambda f: (not f[0].get("main"), -_dps(f[0].get("stats"))))
        chosen = chosen[:SKILLS_WITHOUT_NAME]

    usable = [
        g for g in gems
        if g.get("support") and not any(g.get(k) for k in ("legacy", "hidden", "from_item", "from_tree", "lineage"))
        and (max_tier is None or 0 < (g.get("tier") or 0) <= max_tier)
    ]
    skills, not_measured = [], []
    for entry, active in chosen:
        if not _dps(entry.get("stats")):
            not_measured.append(active["name"])
            continue
        try:
            skills.append(_advise(_Skill(build_xml, engine, entry, active, gems), [g for g in usable if can_support(g, active)]))
        except RuntimeError:
            not_measured.append(active["name"])
    done = {s["skill"] for s in skills} | set(not_measured)
    return {
        "ok": True,
        "source": "Path of Building 2",
        "max_tier": max_tier,
        "skills": skills,
        "not_measured": not_measured,
        "other_skills": [name for name in names if name not in done],
        "note": (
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
        ),
    }
