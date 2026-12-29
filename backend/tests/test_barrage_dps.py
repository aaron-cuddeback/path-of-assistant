"""PoB2 counts Barrage's repeats on every shot: the DPS without them is shown next to its number."""
from __future__ import annotations

import re

import pytest

from app import pob_parser as pp
from app._agent_build_format import format_pob_calculated_stats
from app.item_compare import character_impact_from_pob
from app.pob_engine import PobEngine, find_pob2_install, pob_engine

_BOW = "Rarity: RARE\nTest Song\nCrude Bow\n--------\nItem Level: 80\n--------\nAdds {low} to {high} Lightning Damage"


def _xml(barrage: bool, dps: float = 0) -> str:
    gem = '<Skill enabled="true"><Gem enabled="{on}" level="12" quality="0" nameSpec="{name}" skillId="{id}"/></Skill>'
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        '<Build level="52" className="Ranger" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1">'
        f'<PlayerStat stat="CombinedDPS" value="{dps}"/></Build>'
        '<Items/><Skills activeSkillSet="1"><SkillSet id="1">'
        + gem.format(on="true", name="Lightning Arrow", id="LightningArrowPlayer")
        + gem.format(on=str(barrage).lower(), name="Barrage", id="BarragePlayer")
        + "</SkillSet></Skills><Tree/><Config/></PathOfBuilding2>"
    )


def _import(monkeypatch, answer, dps=15176.6):
    monkeypatch.setattr(pob_engine, "dps_without_barrage", lambda xml: answer)
    return pp._parse_import(_xml(True, dps), "")[1]["pob_stats"]


def test_an_import_carries_both_numbers_and_the_model_reads_them(monkeypatch):
    stats = _import(monkeypatch, {"dps_stat": "CombinedDPS", "dps": 7588.3})
    assert stats["offence"]["dps"] == 15176.6 and stats["offence"]["dps_without_barrage"] == 7588.3
    text = "\n".join(format_pob_calculated_stats(stats, None))
    assert "15,176.6" in text and "DPS without Barrage: 7,588.3" in text


@pytest.mark.parametrize(
    "answer",
    [None, {"dps_stat": "CombinedDPS", "dps": 15100}, {"dps_stat": "CombinedDPS", "dps": 0}, {"dps_stat": "FullDPS", "dps": 7588}],
)
def test_no_second_number_without_a_comparable_gap(monkeypatch, answer):
    assert "dps_without_barrage" not in _import(monkeypatch, answer)["offence"]


def _calc(**extra):
    slot = {"slot": "Weapon 1", "stats": {"CombinedDPS": 12000}}
    return {"ok": True, "dps_stat": "CombinedDPS", "base": {"CombinedDPS": 10000}, "slots": [slot], **extra}


def test_a_comparison_carries_both_numbers():
    impact = character_impact_from_pob(_calc(without_barrage={"before": 5000, "after": {"Weapon 1": 6000}}), "mainHand")
    assert (impact["dps_before"], impact["dps_after"]) == (10000, 12000)
    assert (impact["dps_before_without_barrage"], impact["dps_after_without_barrage"]) == (5000, 6000)
    assert "dps_after_without_barrage" not in character_impact_from_pob(_calc(), "mainHand")


def test_a_build_without_barrage_never_asks_pob2(monkeypatch):
    engine = PobEngine()
    monkeypatch.setattr(engine, "_run_item_op", lambda *a: pytest.fail("PoB2 was asked"))
    assert engine.dps_without_barrage("<PathOfBuilding2/>") is None


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_calculates_without_barrage():
    engine = PobEngine()
    try:
        worn = engine.equip_item(_xml(True), _BOW.format(low=10, high=20), "Weapon 1")
        assert worn, engine.last_error
        off_xml = re.sub(r'enabled="true"(?=[^>]*skillId="BarragePlayer")', 'enabled="false"', worn["xml"])
        new_bow = _BOW.format(low=30, high=60)

        off = engine.dps_without_barrage(worn["xml"])
        with_barrage = engine.compare_item(worn["xml"], new_bow)
        plain = engine.compare_item(off_xml, new_bow)
        # Asking for it leaves the loaded build as it was
        assert with_barrage["base"]["CombinedDPS"] == pytest.approx(worn["stats"]["CombinedDPS"])
        assert off and off["dps"] == pytest.approx(with_barrage["without_barrage"]["before"])
        # Exactly what PoB2 says when the gem is unticked by hand
        assert off_xml != worn["xml"], "the gem was not switched off"
        assert off["dps"] == pytest.approx(plain["base"]["CombinedDPS"])
        assert with_barrage["without_barrage"]["after"]["Weapon 1"] == pytest.approx(plain["slots"][0]["stats"]["CombinedDPS"])
        assert "without_barrage" not in plain
    finally:
        engine.shutdown()
