"""Item quality by one rule: 20% on every rare weapon and armour piece (lua/quality.lua)."""

import re
import shutil

import pytest

from exalt_engine import benchmark as bm
from exalt_engine.build_format import CandidateBuild
from exalt_engine.goal import get_goal
from exalt_engine.optimize import optimize_build
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import _QUALITY_TYPES, _item_bases, import_pob_xml

engine = PobEngine()
needs_pob = pytest.mark.skipif(not engine.pob_dir.is_dir() or shutil.which(engine.luajit) is None,
                               reason="Path of Building or LuaJIT isn't set up")
GOAL = get_goal("boss_dps")
BUILD = {
    "name": "quality", "class": "Warrior", "ascendancy": "Titan", "level": 90,
    "main_skill": {"name": "Boneshatter", "level": 20, "supports": ["Heft"]},
    "items": [{"base": "Fortified Hammer", "slot": "Weapon 1", "mods": ["+30 to Strength"]},
              {"base": "Rusted Cuirass", "name": "Old Vest", "slot": "Body Armour", "mods": ["+50 to maximum Life"]}],
}


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def qualities(xml):
    """{base or name: quality} of a saved build's items (None: no quality line)."""
    out = {}
    for text in re.findall(r"<Item\b[^>]*>(.*?)(?:<ModRange|</Item>)", xml, re.S):
        lines = [ln.strip() for ln in text.strip().splitlines()]
        found = [ln for ln in lines if ln.startswith("Quality: ")]
        out[lines[2]] = int(found[0].split(": ")[1]) if found else None
    return out


@needs_pob
def test_rare_weapons_and_armour_have_20_and_other_rares_dont():
    items = [*BUILD["items"], {"base": "Gold Ring", "slot": "Ring 1", "mods": ["+10 to Strength"]},
             {"base": "Ultimate Life Flask", "slot": "Flask 1", "mods": ["+1 to Strength"]}]
    made = CandidateBuild.model_validate({**BUILD, "items": items})
    found = qualities(engine.score(made.to_driver())["xml"])
    assert found["Fortified Hammer"] == found["Rusted Cuirass"] == 20
    assert not found["Gold Ring"] and not found["Ultimate Life Flask"]


@needs_pob
def test_quality_raises_physical_damage_and_armour():
    """The saved code scored with 0% and with 20%: the build's score is the one with 20%."""
    made = engine.score({**CandidateBuild.model_validate(BUILD).to_driver(), "config": GOAL.config})
    with_it = engine.score_xml(made["xml"], GOAL.config)
    # a corrupted item keeps the quality it says (so nothing lifts it back)
    bare = made["xml"].replace("Quality: 20", "Corrupted\nQuality: 0")
    assert bare != made["xml"]
    without = engine.score_xml(bare, GOAL.config)
    dps = [r["stats"]["CombinedDPS"] for r in (made, with_it, without)]
    assert dps[0] == pytest.approx(dps[1]) and dps[0] > dps[2] * 1.05
    armour = [r["stats"]["Armour"] for r in (made, without)]
    assert armour[0] > armour[1]


OPTIONS = {**GOAL.optimizer_options(), "top_n": 1, "max_evaluations": 400, "locked_mods": {}}


@needs_pob
def test_the_optimizers_number_is_the_final_one():
    best = optimize_build(engine, CandidateBuild.model_validate(BUILD), OPTIONS)["variants"][0]
    again = engine.score({**CandidateBuild.model_validate(best["build"]).to_driver(), "config": GOAL.config})
    assert again["stats"]["CombinedDPS"] == pytest.approx(best["objective"], abs=0.01)
    assert qualities(again["xml"])["Fortified Hammer"] == 20


@needs_pob
def test_a_re_tuned_codes_rares_have_it_too():
    """A pasted code's rares are re-rolled in the benchmark: the search's number is the final one there as well."""
    xml = engine.score(CandidateBuild.model_validate(BUILD).to_driver())["xml"].replace("Quality: 20\n", "")
    tuned = bm.score_re_tuned(engine, xml, GOAL)
    assert tuned["score"] == pytest.approx(tuned["optimizer_score"], abs=0.01) and tuned["score"] > 0
    found = qualities(tuned["xml"])
    assert found["Fortified Hammer"] == found["Rusted Cuirass"] == 20


@needs_pob
def test_the_importers_types_are_path_of_buildings_weapon_and_armour_bases():
    kinds = set()
    for path in (engine.pob_dir / "src" / "Data" / "Bases").glob("*.lua"):
        for entry in path.read_text(encoding="utf-8").split("itemBases[")[1:]:
            if re.search(r"\b(weapon|armour) = \{", entry):
                kinds.add(re.search(r'\ttype = "([^"]*)"', entry).group(1))
    assert kinds == _QUALITY_TYPES and kinds <= set(_item_bases().values())


@needs_pob
@pytest.mark.parametrize("line, said", [("Quality: 28\n", "quality 28% becomes 20%"), ("", "quality 0% becomes 20%"),
                                        ("Quality: 20\n", None)])
def test_an_import_says_when_a_rares_own_quality_changes(line, said):
    xml = engine.score(CandidateBuild.model_validate(BUILD).to_driver())["xml"].replace("Quality: 20\n", line, 1)
    notes = [w for w in import_pob_xml(xml).warnings if "quality" in w]
    assert (len(notes) == 1 and said in notes[0]) if said else not notes


@needs_pob
def test_an_import_knows_a_bases_name_from_before_1_0():
    """Path of Building reads "Armoured Vest" as Adorned Coat: it's armour, so its quality is 20%."""
    xml = engine.score(CandidateBuild.model_validate(BUILD).to_driver())["xml"].replace("Rusted Cuirass", "Armoured Vest")
    imported = import_pob_xml(xml)
    assert not [w for w in imported.warnings if "quality" in w or "known PoB base" in w]
    assert qualities(engine.score(imported.candidate().to_driver())["xml"])["Adorned Coat"] == 20
    low = import_pob_xml(xml.replace("Quality: 20\n", "Quality: 5\n")).warnings
    assert any("Old Vest" in w and "quality 5% becomes 20%" in w for w in low)


@needs_pob
def test_runes_swap_weapons_and_uniques_keep_20():
    made = CandidateBuild.model_validate({**BUILD, "items": [
        BUILD["items"][0], {"base": "Shortsword", "slot": "Weapon 1 Swap"}, {"unique": "Morior Invictus", "slot": "Body Armour"}],
        "runes": {"Weapon 1": ["Perfect Iron Rune"]}})
    result = engine.score(made.to_driver())
    assert next(s for s in result["sockets"] if s["slot"] == "Weapon 1")["runes"] == ["Perfect Iron Rune"]
    assert set(re.findall(r"Quality: (\d+)", result["xml"])) == {"20"} and result["xml"].count("Quality: 20") == 3
