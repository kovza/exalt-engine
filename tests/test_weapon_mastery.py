"""Master at Arms' Weapon Mastery passives: one free for each weapon set (src/exalt_engine/lua/weapon_mastery.lua)."""

import re
import shutil

import pytest

from exalt_engine import pobcode, server
from exalt_engine.build_format import CandidateBuild
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import import_pob_code, import_pob_xml
from test_pob_import import two_set_xml

engine = PobEngine()
needs_pob = pytest.mark.skipif(not engine.pob_dir.is_dir() or shutil.which(engine.luajit) is None,
                               reason="run scripts/setup_pob.sh first")
CONVICTION, RUIN, MALICE = "Weapon Mastery: Conviction", "Weapon Mastery: Ruin", "Weapon Mastery: Malice"
CONVICTION_ID, MALICE_ID = 13437, 8478


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def build(*asc, **extra):
    return CandidateBuild.model_validate({
        "class": "Duelist", "ascendancy": "Master at Arms", "level": 90, "main_skill": {"name": "Sunder"},
        "ascendancy_nodes": list(asc), "items": [{"slot": "Weapon 1", "base": "Giant Maul", "mods": []}], **extra})


def score(*asc, **extra):
    return engine.score(build(*asc, **extra).to_driver())


def notes(result):
    return [w for w in server._summarise(result)["warnings"] if w.startswith("Weapon Mastery: ")]


@needs_pob
@pytest.mark.parametrize("weapon_set", [None, 2])
def test_a_mastery_is_free_and_counts_for_the_scored_set(weapon_set):
    without, given = score("Manifold Master", weapon_set=weapon_set), score(CONVICTION, weapon_set=weapon_set)
    assert not [w for w in given["warnings"] if "passive" in w]
    assert given["stats"]["CombinedDPS"] > without["stats"]["CombinedDPS"] * 1.05  # its physical hits are Lucky
    for key in ("passivePointsUsed", "ascendancyPointsUsed", "levelNeededForPassives"):
        assert given[key] == without[key], key
    assert "weaponSetPointsUsed" not in given
    asked = score("Manifold Master", CONVICTION, weapon_set=weapon_set)
    assert {t["name"]: t["cost"] for t in asked["pathedTargets"]} == {"Manifold Master": 2, CONVICTION: 0}


@needs_pob
def test_a_second_mastery_is_refused_and_the_first_kept():
    for first, second in ((CONVICTION, RUIN), (RUIN, CONVICTION)):
        result = score(first, second)
        problem, = [w for w in result["warnings"] if w.startswith("passive ")]
        assert "each weapon set gets one free Weapon Mastery" in problem and "another weapon set" in problem
        assert server._PASSIVE_PROBLEM.search(problem)  # so a concept asking for two is refused
        assert result["weaponMastery"]["name"] in (first, second) and result["weaponMastery"]["name"] in problem
    assert not [w for w in score(CONVICTION, CONVICTION)["warnings"] if w.startswith("passive ")]


@needs_pob
def test_each_set_has_its_own_and_neither_costs_a_point():
    """As in a character's own code: Path of Building counts a mastery as one of its set's points."""
    sets = {"set1_passives": [CONVICTION], "set2_passives": [MALICE]}
    both, one = score(CONVICTION, **sets), score(CONVICTION)
    assert not [w for w in both["warnings"] if "passive" in w]
    assert both["stats"]["CombinedDPS"] == one["stats"]["CombinedDPS"]  # set 2's isn't the scored set's
    tags = {int(n): set(ids.split(",")) for n, ids in re.findall(r'<WeaponSet(\d) nodes="([^"]*)"', both["xml"])}
    assert tags == {1: {str(CONVICTION_ID)}, 2: {str(MALICE_ID)}}
    pasted = engine.score_xml(both["xml"])
    for key in ("passivePointsUsed", "ascendancyPointsUsed", "levelNeededForPassives", "stats"):
        assert pasted[key] == both[key] and (key == "stats" or both[key] == one[key]), key
    assert "weaponSetPointsUsed" not in pasted

    # a code whose main skill is one of its other weapon set: that set's mastery is the one named
    mauls = [{"slot": slot, "base": "Giant Maul", "mods": []} for slot in ("Weapon 1", "Weapon 1 Swap")]
    two = score(CONVICTION, items=mauls, **sets)["xml"]
    other, n = re.subn(r'set1="true" (set2="true" set3="true">\s*<Gem [^>]*Sunder)', r'set1="false" \1', two)
    assert engine.score_xml(two)["weaponMastery"]["name"] == CONVICTION
    assert n == 1 and engine.score_xml(other)["weaponMastery"]["name"] == MALICE
    alone = re.sub(rf'(nodes="[^"]*)\b{MALICE_ID}\b,?', r"\1", other)  # and with none of its own, one is missing
    assert engine.score_xml(alone)["weaponMastery"] == {"missing": True}

    imported = import_pob_code(pobcode.encode(both["xml"]))  # and as imported: the active set's one is kept
    assert CONVICTION_ID in imported.candidate().ascendancy_nodes and MALICE_ID not in imported.candidate().ascendancy_nodes
    assert not any("cost main-tree points" in w for w in imported.warnings)
    again = engine.score(imported.candidate().to_driver())
    assert again["weaponMastery"]["name"] == CONVICTION and not [w for w in again["warnings"] if "passive" in w]
    assert again["passivePointsUsed"] == pasted["passivePointsUsed"]


@needs_pob
def test_a_refused_mastery_among_a_sets_own_passives_says_why():
    result = score(MALICE, set1_passives=[CONVICTION], passives=[])
    text = " ".join(result["warnings"])
    assert f"already has '{MALICE}'" in text and "lost their path" not in text


@needs_pob
def test_what_a_build_is_told_about_its_mastery():
    missing, = notes(score("Manifold Master"))
    assert "none is chosen" in missing and "for free" in missing and len(missing) <= 400
    assert server._assumptions([], None, None, [missing]) == [missing]  # the result, card and viewer show it
    partly, = notes(score(CONVICTION))
    assert "doesn't count these lines of Conviction" in partly and "Final Strikes can be performed twice in succession" in partly
    malice, = notes(score(MALICE))
    assert "Impale" in malice and "Darkness" not in malice
    assert notes(score(RUIN)) == []  # it misses splash and Glory on kill: nothing against one boss
    assert "Lucky" not in partly and "Killing Blow" not in partly and len(partly) <= 400
    assert notes(score()) == []  # it hasn't taken Manifold Master
    assert notes(engine.score({**build().to_driver(), "ascendancy": "Knight"})) == []


@needs_pob
def test_the_other_sets_mastery_never_costs_a_variation_points():
    """An improve run gives each variation the imported build's set 2 passives, whatever ascendancy it takes."""
    other = ["Avalanche", "Defensive Styles"]
    plain, given = score(*other), score(*other, set2_passives=[MALICE_ID])
    assert given["ascendancyPointsUsed"] == plain["ascendancyPointsUsed"] > 0
    assert given["stats"] == plain["stats"] and notes(given) == []
    assert "1 weapon-set 2 passives lost their path and are not counted" in given["warnings"]
    assert not any(server._PASSIVE_PROBLEM.search(w) for w in given["warnings"])
    titan = engine.score({**build(set2_passives=[MALICE_ID]).to_driver(), "class": "Warrior", "ascendancy": "Titan"})
    assert not any(server._PASSIVE_PROBLEM.search(w) for w in titan["warnings"]) and not titan.get("ascendancyPointsUsed")


@needs_pob
@pytest.mark.parametrize("asked", [CONVICTION, CONVICTION_ID])
def test_the_scored_set_keeps_a_mastery_the_other_set_had_too(asked):
    one, both = score("Manifold Master", asked), score("Manifold Master", asked, set2_passives=[CONVICTION_ID])
    assert both["stats"] == one["stats"] and both["weaponMastery"]["name"] == CONVICTION
    assert not [w for w in both["warnings"] if "passive" in w]


def test_every_mastery_named_in_the_note_exists():
    from exalt_engine.pob_import import _passives

    names = {p["name"].removeprefix("Weapon Mastery: ") for p in _passives().values() if p["name"].startswith("Weapon Mastery: ")}
    assert set(re.split(r", | or ", server._MASTERIES)) | {"Conviction"} == names


def test_odd_answers_from_the_driver_say_nothing():
    for raw in (None, [], {}, {"name": "x"}, {"name": 3, "uncounted": ["a"]}, {"name": "x", "uncounted": [3]}):
        assert server._mastery_note(raw) is None


@needs_pob
def test_an_import_with_both_sets_in_full_dps_keeps_both_masteries():
    xml = two_set_xml("1", 'set1="false" set2="true"').replace('<WeaponSet2 nodes="222"/>', f'<WeaponSet2 nodes="222,{MALICE_ID}"/>')
    result = import_pob_xml(xml.replace(",111,222", f",111,222,{MALICE_ID}"))
    assert MALICE_ID in result.candidate().set2_passives
    scored = engine.score(result.candidate().to_driver())  # a Stormweaver can't have one: it costs nothing and isn't refused
    assert not any("Weapon Mastery" in w for w in scored["warnings"])
