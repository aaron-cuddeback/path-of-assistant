"""Support gem advice: measured swaps instead of guesses from the gem text."""

import pytest

from app import support_advice as advice
from app.agent import BASE_SYSTEM_PROMPT
from app.pob_engine import PobEngine, find_pob2_install


def _gem(name, family=None, tier=1, effects=("Supported Skills deal more Damage",), **extra):
    return {"id": name, "name": name, "support": True, "tier": tier, "family": [family or name], "effects": list(effects), **extra}


GEMS = [
    {"id": "LA", "name": "Lightning Arrow", "support": False, "types": ["Attack"]},
    {"id": "Mark", "name": "Voltaic Mark", "support": False, "types": ["Attack"]},
    _gem("Speed I", "Speed"),
    _gem("Speed II", "Speed", tier=4),
    _gem("Penetration", tier=2),
    _gem("More Damage", tier=3),
    _gem("Freeze"),
    _gem("Hit and Run", effects=["Supported Skills become usable after you have moved 10 metres"]),
    _gem("Special", tier=0),
    _gem("Heavy"),
    _gem("Lineage", lineage=True),
    _gem("Vampirism", lineage=True, not_calculated=["Vampirically Boosted"], nothing_calculated=True),
    _gem("Long Fuse", lineage=True, not_calculated=["Detonations deal 30% more Damage"]),
    _gem("Spell Only", require=["Spell"]),
]
MORE = {"Speed I": 1.11, "Speed II": 1.15, "Penetration": 1.05, "More Damage": 1.2, "Hit and Run": 1.4, "Special": 1.3, "Heavy": 1.5, "Vampirism": 1.01, "Long Fuse": 1.02}


class FakePob:
    """Multiplies the damage of the supports in the skill; Heavy needs more Strength than there is."""

    def __init__(self, supports=("Speed I", "Freeze"), waiting=()):
        self.gems = ["Lightning Arrow", *supports]
        self.waiting = list(waiting)
        self.tried = []

    def _stats(self, gems):
        dps = 1000.0
        for name in gems[1:]:
            dps *= MORE.get(name, 1)
        return {"CombinedDPS": dps, "Str": 10, "ReqStr": 50 if "Heavy" in gems else 5, "SpiritUnreserved": 0}

    def skill_details(self, _xml):
        def entry(index, names, stats, main=False):
            gems = [{"name": n, "support": i > 0, "enabled": True} for i, n in enumerate(names)]
            return {"index": index, "main": main, "enabled": True, "gems": gems, "stats": stats}

        return [entry(1, self.gems, self._stats(self.gems), main=True), entry(2, ["Voltaic Mark", "Freeze"], {})]

    def support_conditions(self, _xml, group):
        assert group == 1
        return self.waiting

    def try_supports(self, _xml, group, variants, _budget):
        assert group == 1
        results = []
        for variant in variants:
            gems = [*self.gems, None]
            for change in variant:
                gems[change["index"] - 1] = change.get("gem")
            names = [g for g in gems if g]
            self.tried.append(names)
            results.append(self._stats(names))
        return {"base": self._stats(self.gems), "results": results}


@pytest.fixture(autouse=True)
def _gems(monkeypatch):
    monkeypatch.setattr(advice, "load_gems", lambda: GEMS)


def test_the_measured_best_swap_wins_and_a_utility_support_stays():
    pob = FakePob()
    out = advice.support_advice("<x/>", pob)
    skill = out["skills"][0]
    assert [(s["take_out"], s["put_in"], s["gain_percent"]) for s in skill["swaps"]] == [("Speed I", "More Damage", 8.1)]
    assert skill["after_all_swaps"]["dps"] == 1200
    current = {s["name"]: s for s in skill["current_supports"]}
    assert current["Speed I"]["dps_percent"] == 11.0 and current["Freeze"]["utility"] is True


def test_a_support_worth_less_than_the_current_one_is_never_a_swap():
    """The answer that started this: penetration for attack speed looked better on paper and lost 8% DPS."""
    out = advice.support_advice("<x/>", FakePob(("Speed II", "Freeze")), max_tier=2)
    skill = out["skills"][0]
    assert skill["swaps"] == [] and "after_all_swaps" not in skill
    assert [g["name"] for g in skill["if_a_support_socket_is_free"]] == ["Penetration"]


def _waiting(place, met, unmet=1000.0):
    return {
        "index": place, "conditions": ["Moved 2m during Skill use?"],
        "with": {"CombinedDPS": met}, "without": {"CombinedDPS": unmet},
    }


def test_a_support_whose_condition_is_off_in_pob2_is_labelled_and_not_swapped_out():
    """Momentum: 40% more damage in play, about 1% in PoB2, so every swap for it looked free."""
    skill = advice.support_advice("<x/>", FakePob(waiting=[_waiting(2, 1400.0)]))["skills"][0]
    row = next(s for s in skill["current_supports"] if s["name"] == "Speed I")
    assert row["condition_off"] == ["Moved 2m during Skill use?"]
    assert row["dps_percent"] == 11.0 and row["dps_percent_if_met"] == 40.0
    assert skill["swaps"] == []


def test_a_support_with_its_condition_off_is_not_called_utility():
    skill = advice.support_advice("<x/>", FakePob(waiting=[_waiting(3, 1400.0)]))["skills"][0]
    row = next(s for s in skill["current_supports"] if s["name"] == "Freeze")
    assert row["condition_off"] and "utility" not in row


def test_a_condition_that_would_not_add_damage_is_no_reason_to_keep_a_support():
    skill = advice.support_advice("<x/>", FakePob(waiting=[_waiting(2, 1110.0)]))["skills"][0]
    assert "condition_off" not in str(skill["current_supports"])
    assert [s["take_out"] for s in skill["swaps"]] == ["Speed I"]


def test_a_support_pob2_cannot_calculate_is_labelled_and_not_swapped_out():
    """Vampirism: its boost is not in PoB2, only a side effect on the cost shows, so it looked worth 1%."""
    skill = advice.support_advice("<x/>", FakePob(("Vampirism", "Freeze")))["skills"][0]
    row = skill["current_supports"][0]
    assert row["not_calculated"] == ["Vampirically Boosted"] and row["nothing_calculated"] is True
    assert skill["swaps"] == []


def test_a_support_pob2_cannot_calculate_is_not_called_utility(monkeypatch):
    monkeypatch.setitem(MORE, "Vampirism", 1)
    row = advice.support_advice("<x/>", FakePob(("Vampirism", "Freeze")))["skills"][0]["current_supports"][0]
    assert row["nothing_calculated"] is True and "utility" not in row


def test_a_partly_calculated_support_is_labelled_but_may_be_swapped():
    skill = advice.support_advice("<x/>", FakePob(("Long Fuse", "Freeze")))["skills"][0]
    row = skill["current_supports"][0]
    assert row["not_calculated"] == ["Detonations deal 30% more Damage"] and "nothing_calculated" not in row
    assert [s["take_out"] for s in skill["swaps"]] == ["Long Fuse"]


def test_conditional_special_unwearable_and_unfitting_supports_are_kept_apart():
    pob = FakePob()
    skill = advice.support_advice("<x/>", pob)["skills"][0]
    assert [g["name"] for g in skill["only_under_a_condition"]] == ["Hit and Run"]
    assert [g["name"] for g in skill["not_from_uncut_gems"]] == ["Special"]
    assert "Heavy" not in str(skill)  # breaks its Strength requirement
    tried = {name for names in pob.tried for name in names}
    assert not tried & {"Lineage", "Spell Only"}
    # Two tiers of one support never sit in the same skill
    assert not any({"Speed I", "Speed II"} <= set(names) for names in pob.tried)


@pytest.mark.parametrize(
    "text, conditional",
    [
        ("Supported Skills deal 20% more Damage / 30% more Movement Speed penalty while using Supported Skills", False),
        ("Supported Skills Penetrate 30% of Enemy Elemental Resistances", False),
        ("Supported Skills deal 25% more Elemental Damage / Supported Skills cannot inflict Elemental Ailments", True),
        ("20% more Attack Damage to enemies within 1 metre of you", True),
        ("more Damage while on Low Life", True),
    ],
)
def test_conditions_are_read_from_the_text(text, conditional):
    assert advice._is_conditional({"effects": [text]}) is conditional


def test_skills_that_deal_no_damage_unknown_skills_and_no_pob2_are_said_plainly(monkeypatch):
    out = advice.support_advice("<x/>", FakePob(), skill="voltaic")
    assert out["skills"] == [] and out["not_measured"] == ["Voltaic Mark"]
    unknown = advice.support_advice("<x/>", FakePob(), skill="Fireball")
    assert unknown["error"] == "unknown_skill" and unknown["skills"] == ["Lightning Arrow", "Voltaic Mark"]
    monkeypatch.setattr(advice, "load_gems", lambda: None)
    assert advice.support_advice("<x/>", FakePob())["ok"] is False


def test_the_agent_must_measure_supports():
    assert "NEVER recommend a support gem for damage from its text alone" in BASE_SYSTEM_PROMPT
    assert "`condition_off`" in BASE_SYSTEM_PROMPT and "dps_percent_if_met" in BASE_SYSTEM_PROMPT
    assert "`nothing_calculated`" in BASE_SYSTEM_PROMPT
    assert "NO shell" in BASE_SYSTEM_PROMPT


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_measures_a_support_and_puts_the_build_back():
    gem = '<Gem enabled="true" level="{}" quality="0" nameSpec="{}"/>'
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        '<Build level="50" className="Sorceress" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/><Items/>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        + gem.format(10, "Spark") + gem.format(1, "Fork")
        + "</Skill></SkillSet></Skills><Tree/><Config/></PathOfBuilding2>"
    )
    engine = PobEngine()
    try:
        gems = {g["name"]: g["id"] for g in engine.all_gems() or [] if g["support"]}
        extra = [{"index": 3, "gem": gems["Lightning Attunement"]}]
        out = engine.try_supports(xml, 1, [[], extra, [{"index": 1, "gem": gems["Fork"]}], []], 20)
        assert out is not None
        same, more, skill_itself, again = out["results"]
        assert same["CombinedDPS"] == again["CombinedDPS"] == out["base"]["CombinedDPS"] > 0
        assert more["CombinedDPS"] > same["CombinedDPS"]
        assert skill_itself is None
        assert [g["name"] for g in engine.skill_details(xml)[0]["gems"]] == ["Spark", "Fork"]
    finally:
        engine.shutdown()


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_knows_that_momentum_waits_for_a_config_option():
    gem = '<Gem enabled="true" level="{}" quality="0" nameSpec="{}"/>'
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        '<Build level="50" className="Sorceress" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/><Items/>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        + gem.format(10, "Spark") + gem.format(1, "Fork") + gem.format(1, "Momentum")
        + '</Skill></SkillSet></Skills><Tree/><Config activeConfigSet="1"><ConfigSet id="1" title="Default">{}</ConfigSet></Config>'
        "</PathOfBuilding2>"
    )
    engine = PobEngine()
    try:
        before = engine.skill_details(xml.format(""))
        [waiting] = engine.support_conditions(xml.format(""), 1)
        assert waiting["index"] == 3 and waiting["conditions"] == ["Moved 2m during Skill use?"]
        assert waiting["with"]["CombinedDPS"] == pytest.approx(waiting["without"]["CombinedDPS"] * 1.4, rel=0.01)
        assert engine.skill_details(xml.format("")) == before  # the Config is put back
        # Ticked in the Config, PoB2 counts it and its number can be trusted
        assert engine.support_conditions(xml.format('<Input name="momentumDamage" boolean="true"/>'), 1) == []
    finally:
        engine.shutdown()


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_says_which_support_effects_it_does_not_calculate():
    engine = PobEngine()
    try:
        gems = {g["name"]: g for g in engine.all_gems() or [] if g["support"]}
    finally:
        engine.shutdown()
    vampirism = gems["Vampirism"]
    assert vampirism["nothing_calculated"] is True
    assert vampirism["not_calculated"] == ["Supported Skills are Vampirically Boosted once every 6 seconds"]
    assert set(vampirism["not_calculated"]) < set(vampirism["effects"])  # the cost multiplier is no effect
    assert gems["Silas' Hunger"]["nothing_calculated"] is True
    assert gems["Long Fuse I"]["not_calculated"] and "nothing_calculated" not in gems["Long Fuse I"]
    # PoB2 calculates its attack speed from stats that have no line of their own
    assert "not_calculated" not in gems["Medved's Felling"]
    assert "not_calculated" not in gems["Heft"] and "not_calculated" not in gems["Momentum"]
