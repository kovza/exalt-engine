"""An imported Mageblood keeps its own four Legacies (build_format.py: unique_rolls; pob_import.py _belt_legacies;
lua/driver.lua applyLegacies)."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from exalt_engine import playability, server
from exalt_engine.build_format import CandidateBuild
from exalt_engine.optimize import apply_variant
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import _uniques, import_pob_xml

BASE = {"name": "x", "class": "Warrior", "level": 90, "main_skill": {"name": "Boneshatter"}}
BELT = {"unique": "Mageblood", "slot": "Belt"}
ROLL = "All Mage's Legacies have (25-50)% increased effect per duplicate Mage's Legacy you have"
DEFAULT = ["Amethyst", "Basalt", "Bismuth", "Diamond"]
MINE = ["Silver", "Quicksilver", "Jade", "Silver"]
ALL = [x.removeprefix("Legacy of ") for x in _uniques()["mageblood"]["legacies"]]

_engine = None


@pytest.fixture
def engine():
    global _engine
    _engine = _engine or PobEngine()
    return _engine


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    if _engine:
        _engine.close()


def of(names):
    return [f"Legacy of {n}" for n in names]


def owned(names, roll=None, slot="Belt"):
    return {"unique": "Mageblood", "slot": slot, "legacies": of(names), "rolls": [] if roll is None else [{"line": ROLL, "roll": roll}]}


def build(*unique_rolls, items=(BELT,), **over):
    return CandidateBuild.model_validate({**BASE, "items": list(items), "unique_rolls": list(unique_rolls), **over})


def score(engine, *unique_rolls, **over):
    return engine.score(build(*unique_rolls, **over).to_driver())


def sent(engine, names):
    """Straight to the engine, past the build format's own checks."""
    payload = build().to_driver()
    payload["items"][0]["legacies"] = names
    return engine.score(payload)


# -- the format


def test_the_data_lists_its_fourteen():
    assert len(ALL) == 14 and set(DEFAULT + MINE) <= set(ALL)
    assert [u["name"] for u in _uniques().values() if u.get("legacies")] == ["Mageblood"]


@pytest.mark.parametrize("bad", [
    owned(MINE[:3]), owned([*MINE, "Gold"]), {**owned([]), "legacies": []}, owned(["Silver\nRarity: RARE", *MINE[:3]]),
    {**owned(MINE), "legacies": ["+500 to Strength"] * 4}, {**owned(MINE), "unique": "Headhunter"}, {"unique": "Mageblood", "slot": "Belt"}])
def test_the_format_takes_four_legacies_on_a_mageblood_only(bad):
    with pytest.raises(ValidationError):
        build(bad)


# -- the engine


def test_the_belt_has_the_four_it_is_given(engine):
    plain = score(engine)
    assert plain["legacies"] == {"own": False, "names": of(DEFAULT)}
    for i in range(0, len(ALL), 4):
        four = (ALL[i:i + 4] + ALL)[:4]
        got = score(engine, owned(four))
        assert got["legacies"] == {"own": True, "names": of(four)}
        assert not any("Legac" in w or "Mageblood" in w for w in got["warnings"])
    assert score(engine)["stats"] == plain["stats"]  # the next build has its default again


def test_a_double_raises_every_legacy_by_the_belts_roll(engine):
    def speed(names, roll=None):
        return score(engine, owned(names, roll), items=[BELT, {"base": "Wooden Club", "slot": "Weapon 1"}])["stats"]["Speed"]

    none, one = speed(["Gold", "Jade", "Ruby", "Topaz"]), speed(["Silver", "Jade", "Ruby", "Topaz"])
    low, high, four = speed(MINE, 0.0), speed(MINE, 1.0), speed(["Silver"] * 4, 1.0)
    assert none < one < low < high < four
    assert speed(["Silver", "Silver", "Quicksilver", "Jade"], 1.0) == high  # in any order


@pytest.mark.parametrize("names", [of(MINE[:3]), of([*MINE[:3], "Copper"]), of([*MINE, "Gold"]), of(["Copper", *MINE[:3]]), []])
def test_all_four_or_none(engine, names):
    got = sent(engine, names)
    assert got["legacies"] == {"own": False, "names": of(DEFAULT)} and got["stats"] == score(engine)["stats"]
    assert any("keeps the default ones" in w for w in got["warnings"])


def test_no_other_unique_takes_them(engine):
    payload = build(items=[{"unique": "Morior Invictus", "slot": "Body Armour"}]).to_driver()
    plain = engine.score(payload)
    payload["items"][0]["legacies"] = of(MINE)
    got = engine.score(payload)
    assert got["stats"] == plain["stats"] and "legacies" not in got and any("keeps the default ones" in w for w in got["warnings"])


# -- what the result says


def test_the_result_names_them(engine):
    def notes(result):
        return [w for w in server._summarise(result)["warnings"] if "Legac" in w]

    assert notes(score(engine, owned(MINE))) == [playability.LEGACIES_OWN + "Silver (twice), Quicksilver, Jade"]
    note, = notes(score(engine))
    assert note.startswith(playability.LEGACIES_DEFAULT + "Amethyst, Basalt, Bismuth and Diamond (") and "four at random" in note
    assert notes(score(engine, items=[])) == []
    assert playability.legacies_note({"own": True, "names": of(["Silver"] * 4)}) == [playability.LEGACIES_OWN + "Silver (four times)"]
    assert playability.legacies_note(None) == playability.legacies_note({}) == []


# -- the import


def _import(text, attributes="", more=""):
    return import_pob_xml(
        '<PathOfBuilding2><Build level="90" className="Warrior" ascendClassName="None" mainSocketGroup="1"/>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        '<Gem nameSpec="Boneshatter" skillId="BoneshatterPlayer" level="20" enabled="true"/></Skill></SkillSet></Skills>'
        f'<Items activeItemSet="1"><Item id="1" {attributes}>{text}</Item>{more}<ItemSet id="1"><Slot name="Belt" itemId="1"/>'
        '<Slot name="Body Armour" itemId="2"/></ItemSet></Items></PathOfBuilding2>')


def written(names, roll=36):
    """A code with the belt's lines as the game shows them."""
    return "\n".join(["Rarity: UNIQUE", "Mageblood", "Utility Belt", "Implicits: 1", "Has 1 Charm Slot", ROLL.replace("(25-50)", str(roll)), *of(names)])


def listed(selected=(11, 8, 7, 11), double=True, text_numbers=True):
    """Path of Building's own copy: every Legacy it can have, and the four as numbers."""
    keys = ["Selected Variant", "Selected Alt Variant", "Selected Alt Variant Two", "Selected Alt Variant Three"]
    return "\n".join(["Rarity: UNIQUE", "Mageblood", "Utility Belt", *(f"Variant: {x}" for x in of(ALL)),
                      *(f"{k}: {n}" for k, n in zip(keys, selected) if text_numbers), "Has Alt Variant: true", "Has Alt Variant Two: true",
                      "Has Alt Variant Three: true", *(["Allow Duplicate Variants: true"] if double else []), "Implicits: 0",
                      "{range:0.5}" + ROLL, *(f"{{variant:{i}}}{x}" for i, x in enumerate(of(ALL), 1))])


def kept(got):
    return next((u.legacies for u in got.candidate().unique_rolls if u.legacies), None)


def about(got):
    return [w for w in got.warnings if "Mageblood" in w and "Legacy of" in w]


@pytest.mark.parametrize("names", [MINE, DEFAULT, ["Granite"] * 4, *(ALL[i:i + 4] for i in range(0, 11, 5))])
def test_an_import_keeps_the_belts_own(names):
    got = _import(written(names))
    assert kept(got) == of(names) and about(got) == []


def test_the_numbers_say_which_in_path_of_buildings_own_copy(engine):
    in_text = _import(listed())
    assert kept(in_text) == of(MINE) and about(in_text) == []
    # the text's numbers win over the item's own, and its last line over one before it, as in Path of Building
    xml = engine.score(build(owned(MINE, 1.0), items=[BELT, {"base": "Wooden Club", "slot": "Weapon 1"}]).to_driver())["xml"]
    speed = engine.score_xml(xml)["stats"]["Speed"]
    odd = xml.replace('variantAlt3="11"', 'variantAlt3="5"').replace("\nSelected Alt Variant Three: ", "\nSelected Alt Variant Three: 5\nSelected Alt Variant Three: ")
    assert odd.count("Selected Alt Variant Three: ") == 2 and 'variantAlt3="5"' in odd
    assert engine.score_xml(odd)["stats"]["Speed"] == speed
    got = import_pob_xml(odd)
    assert kept(got) == of(MINE) and about(got) == []
    assert kept(_import(listed(text_numbers=False), 'variant="6" variantAlt="6" variantAlt2="6" variantAlt3="6"')) == of(["Granite"] * 4)


def test_legacies_without_a_readable_roll_are_kept(engine):
    got = _import(written(MINE).replace("36% increased effect", "more effect").replace("Has 1 Charm Slot", "Has a Charm Slot"))
    record, = got.candidate().unique_rolls
    assert record.legacies == of(MINE) and record.rolls == []
    assert engine.score(got.candidate().to_driver())["legacies"]["own"]


@pytest.mark.parametrize("text", [
    written(MINE[:3]), written([*MINE, "Gold"]), written([*MINE[:3], "Copper"]), written([]),
    listed((11, 8, 7, 99)), listed((11, 8, 7)), listed(double=False)])
def test_four_that_cant_be_told_stay_the_default_and_are_said(text):
    got = _import(text)
    assert kept(got) is None and about(got)


def test_a_rune_of_that_name_on_another_item_isnt_the_belts():
    armour = '<Item id="2">Rarity: UNIQUE\nKaom\'s Heart\nConqueror Plate\nImplicits: 0\nLegacy of Silver</Item>'
    got = _import(written(MINE[:3]), more=armour)
    assert kept(got) is None


def test_a_code_and_that_code_imported_again_score_the_same(engine):
    for names in (MINE, ["Diamond"] * 4):
        mine = _import(written(names)).candidate()
        first = engine.score(mine.to_driver())
        again = import_pob_xml(first["xml"])
        assert kept(again) == of(names) and about(again) == []
        assert again.candidate().unique_rolls == mine.unique_rolls
        assert engine.score(again.candidate().to_driver())["stats"] == first["stats"]


# -- saved builds and runs


def test_a_saved_build_keeps_them():
    mine = build(owned(MINE, 0.4))
    assert CandidateBuild.model_validate(server._compact(mine)) == mine
    assert build(owned(MINE)).without_import_only().unique_rolls == []


def _run(mode):
    return SimpleNamespace(request={"mode": mode}, starter_build=server._compact(build(owned(MINE, 0.4))))


def _legacies(b):
    return [x.get("legacies") for x in b.to_driver()["items"]]


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_every_mageblood_of_the_run_has_the_players(mode):
    for version in (build(), build(items=[{"unique": "Mageblood"}], **{"class": "Witch"}), build(owned(DEFAULT))):
        assert _legacies(server._with_starter_data(_run(mode), version)) == [of(MINE)]
    assert _legacies(server._with_starter_data(_run(mode), build(items=[{"unique": "Headhunter", "slot": "Belt"}]))) == [None]


def test_an_open_run_has_the_default_and_says_what_it_left_out():
    mine = build(owned(MINE))
    opened = server._with_starter_data(_run("open"), mine)
    assert _legacies(opened) == [None] and "(and Legacies)" in server._import_only_dropped(mine, opened)[0]


@pytest.mark.slow
def test_the_optimizer_scores_with_them_and_keeps_them(engine):
    mine = build(owned(MINE, 0.4))
    got = engine.optimize(mine.to_driver(), {"max_evaluations": 300})
    best = apply_variant(mine, got["variants"][0])
    assert best.unique_rolls == mine.unique_rolls
    again = engine.score(best.to_driver())
    assert again["legacies"] == {"own": True, "names": of(MINE)}
    assert again["stats"]["CombinedDPS"] == pytest.approx(got["variants"][0]["objective"], rel=0.005)
