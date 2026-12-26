"""Rune advice: measured in PoB2 without socketing anything."""

import pytest

from app.agent import BASE_SYSTEM_PROMPT
from app.pob_engine import PobEngine, find_pob2_install
from app.rune_advice import rune_advice, try_runes

GAIN = {"Lesser Storm Rune": 2, "Storm Rune": 5, "Perfect Storm Rune": 10, "Iron Rune": 4, "Hunt Rune": 30, "Bound Rune": 90,
        "Locked Rune": 90, "High Rune": 90, "Heavy Rune": 90}


def _rune(name, **extra):
    return {"name": name, "type": "Rune", "lines": [f"{GAIN[name]}% more"], "level": 1, **extra}


OPTIONS = [
    _rune("Lesser Storm Rune"), _rune("Storm Rune"), _rune("Perfect Storm Rune", limit=1), _rune("Iron Rune"),
    {**_rune("Hunt Rune"), "lines": ["30% increased Damage against Rare or Unique Enemies"]},
    _rune("Bound Rune", bound=True), _rune("Locked Rune", blocked=True), _rune("High Rune", level=90), _rune("Heavy Rune"),
]


class FakeEngine:
    def __init__(self, runes=("Iron Rune", "None"), slots=None):
        self.slots = slots if slots is not None else [
            {"slot": "Weapon 1", "item": "Test Bow", "runes": list(runes), "options": OPTIONS}
        ]
        self.tried = []

    def _stats(self, runes):
        stats = {"DPS": 1000 + 10 * sum(GAIN.get(r, 0) for r in runes), "TotalEHP": 500, "Life": 100, "Str": 10, "ReqStr": 5}
        if "Heavy Rune" in runes:
            stats["ReqStr"] = 50
        return stats

    def rune_slots(self, _xml):
        return {"level": 50, "base": self._stats(["Iron Rune"]), "slots": self.slots}

    def try_runes(self, _xml, variants, _budget):
        self.tried += variants
        now = [r for s in self.slots for r in s["runes"]]
        return {"base": self._stats(now), "results": [self._stats(v.get("Weapon 1", now)) for v in variants]}


def test_advice_names_the_best_rune_and_its_cheaper_tiers():
    slot = rune_advice("<x/>", FakeEngine())["slots"][0]
    best = slot["for_damage"][0]
    assert (best["take_out"], best["put_in"]) == ("None", "Perfect Storm Rune")
    assert list(best["cheaper_tiers"]) == ["Storm Rune", "Lesser Storm Rune"]
    assert slot["for_damage"][-1]["put_in"] == "Hunt Rune" and slot["for_damage"][-1]["conditional"]


def test_runes_the_player_cannot_use_are_not_advised():
    out = str(rune_advice("<x/>", FakeEngine())["slots"])
    for name in ("Bound Rune", "Locked Rune", "High Rune", "Heavy Rune"):
        assert name not in out


def test_the_set_for_several_sockets_respects_the_limit():
    engine = FakeEngine()
    best = rune_advice("<x/>", engine)["slots"][0]["best_damage_set"]["runes"]
    assert sorted(best) == ["Perfect Storm Rune", "Storm Rune"]
    assert all(v["Weapon 1"].count("Perfect Storm Rune") < 2 for v in engine.tried)


def test_a_what_if_uses_exactly_the_named_runes():
    engine = FakeEngine()
    out = try_runes("<x/>", engine, ["weapon 1=storm rune, None"])
    assert engine.tried == [{"Weapon 1": ["Storm Rune", "None"]}]
    assert out["runes_before"] == {"Weapon 1": ["Iron Rune", "None"]}
    assert out["dps_percent"] == pytest.approx(1.0, abs=0.05)


def test_a_what_if_explains_what_is_wrong():
    engine = FakeEngine()
    assert try_runes("<x/>", engine, ["Weapon 1=Storm Rune"])["error"] == "wrong_count"
    assert try_runes("<x/>", engine, ["Boots=Storm Rune"])["error"] == "unknown_slot"
    unknown = try_runes("<x/>", engine, ["Weapon 1=Mega Storm Rune, None"])
    assert unknown["error"] == "unknown_rune" and "Storm Rune" in unknown["similar"]
    assert not engine.tried
    assert any("limited to 1" in w for w in try_runes("<x/>", engine, ["Weapon 1=Perfect Storm Rune, Perfect Storm Rune"])["warnings"])


def test_build_without_sockets_or_pob2():
    assert rune_advice("<x/>", FakeEngine(slots=[]))["error"] == "no_sockets"
    engine = FakeEngine()
    engine.rune_slots = lambda _xml: None
    assert rune_advice("<x/>", engine)["error"] == "not_available"


def test_the_assistant_has_to_measure_runes():
    assert "Required before you recommend, swap or rate a rune" in BASE_SYSTEM_PROMPT
    assert "NO shell" in BASE_SYSTEM_PROMPT


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_tries_runes_and_puts_the_build_back():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        '<Build level="50" className="Ranger" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
        '<Items activeItemSet="1"><Item id="1">Rarity: RARE\nTest Bow\nShortbow\nSockets: S S\nRune: Iron Rune\nRune: None\nImplicits: 0\n'
        'Adds 10 to 20 Physical Damage</Item><ItemSet id="1"><Slot name="Weapon 1" itemId="1"/></ItemSet></Items>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        '<Gem enabled="true" level="5" quality="0" nameSpec="Lightning Arrow"/></Skill></SkillSet></Skills><Tree/><Config/></PathOfBuilding2>'
    )
    engine = PobEngine()
    try:
        slot = engine.rune_slots(xml)["slots"][0]
        assert slot["runes"] == ["Iron Rune", "None"]
        same, more, unknown, again = engine.try_runes(
            xml, [{"Weapon 1": r} for r in (slot["runes"], ["Iron Rune", "Storm Rune"], ["No Such Rune", "None"], slot["runes"])], 20
        )["results"]
        assert more["DPS"] > same["DPS"] > 0
        assert unknown is None
        assert again == same
        assert engine.rune_slots(xml)["slots"][0]["runes"] == ["Iron Rune", "None"]
    finally:
        engine.shutdown()
