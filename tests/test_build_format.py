import pytest
from pydantic import ValidationError

from exalt_engine.build_format import CandidateBuild

BASE = {
    "class": "Sorceress",
    "ascendancy": "Stormweaver",
    "main_skill": {"name": "Spark", "supports": ["Controlled Destruction", {"name": "Lightning Penetration", "level": 1}]},
    "passives": ["Chaos Inoculation", 44566],
    "ascendancy_nodes": ["Heavy Snows"],
    "items": [
        {"unique": "Adonia's Ego"},
        {"base": "Sapphire Ring", "name": "Storm Loop", "mods": ["+40% to Cold Resistance"], "slot": "ring 1"},
    ],
    "why": "test",
}


def test_to_driver_shape():
    d = CandidateBuild.model_validate(BASE).to_driver()
    assert d["class"] == "Sorceress" and d["level"] == 90
    main = d["skills"][0]
    assert main["main"] is True
    assert [g["name"] for g in main["gems"]] == ["Spark", "Controlled Destruction", "Lightning Penetration"]
    assert main["gems"][0]["level"] == 20 and main["gems"][1]["level"] == 1
    assert d["passives"] == ["Heavy Snows", "Chaos Inoculation", 44566]
    assert d["items"][0] == {"unique": "Adonia's Ego", "slot": None}
    ring = d["items"][1]
    assert ring["slot"] == "Ring 1"
    assert ring["raw"].splitlines() == ["Rarity: RARE", "Storm Loop", "Sapphire Ring", "Implicits: 0", "+40% to Cold Resistance"]


def test_other_skills_default_levels():
    b = dict(BASE, other_skills=[{"gems": ["Archmage", "Clarity"]}])
    gems = CandidateBuild.model_validate(b).to_driver()["skills"][1]["gems"]
    assert [g["level"] for g in gems] == [20, 1]


@pytest.mark.parametrize(
    "patch",
    [
        {"items": [{"unique": "A", "base": "B"}]},
        {"items": [{}]},
        {"items": [{"base": "Gold Ring", "mods": ["+10 to Life\nRarity: UNIQUE"]}]},
        {"items": [{"base": "Gold Ring", "slot": "Pocket"}]},
        {"main_skill": {"name": "Spark\nFireball"}},
        {"config": {"bad key": 1}},
        {"level": 101},
        {"surprise": True},
    ],
)
def test_rejects_bad_input(patch):
    with pytest.raises(ValidationError):
        CandidateBuild.model_validate({**BASE, **patch})


@pytest.mark.parametrize(
    "patch",
    [
        {"main_skill": {"name": "Spark", "supports": ["Slot: Helmet"]}},
        {"main_skill": {"name": "Spark", "supports": ["!!!"]}},
        {"other_skills": [{"gems": ["Archmage", ""]}]},
        {"items": [{"base": "Feathered Robe", "mods": ["Quality: 1000"]}]},
        {"items": [{"base": "Feathered Robe", "implicits": ["Sockets: S S S S"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["Corrupted"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["Quality (Attack Modifiers): +50%"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["CatalystQuality: 50"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["{range:1}+(10-20) to Strength"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["+30 to Strength{tags:attribute}"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["My Quality (Attribute Modifiers): +500%"]}]},
        {"items": [{"base": "Gold Ring", "mods": ["[Quality] (Attribute Modifiers): +500%"]}]},
        {"items": [{"base": "Fortified Hammer", "mods": ["50% increased Attack Speed per 8% Quality"]}]},
        {"items": [{"base": "Fortified Hammer", "mods": ["Quality does not increase Physical Damage"]}]},
    ],
)
def test_rejects_directives_and_item_properties(patch):
    with pytest.raises(ValidationError):
        CandidateBuild.model_validate({**BASE, **patch})


@pytest.mark.parametrize("name", ["Spark Slot: Helmet", "Spark Weapon Set: Sets 1", "skillId:SparkPlayer Spark"])
def test_rejects_directives_anywhere_in_gem_names(name):
    with pytest.raises(ValidationError):
        CandidateBuild.model_validate({**BASE, "main_skill": {"name": "Spark", "supports": [name]}})


def test_attribute_split_counts_are_checked():
    b = CandidateBuild.model_validate({**BASE, "attribute_preference": "intelligence",
                                       "attribute_split": {"strength": 4, "dexterity": 0}})
    assert b.attribute_split == {"strength": 4}  # a zero says nothing
    assert b.to_driver()["attribute_split"] == {"strength": 4}
    for bad in ({"strength": -1}, {"strength": 301}, {"luck": 2}):
        with pytest.raises(ValidationError):
            CandidateBuild.model_validate({**BASE, "attribute_split": bad})


def test_the_weapon_set_is_the_importers_and_reaches_the_driver_only_when_set():
    build = CandidateBuild.model_validate({**BASE, "weapon_set": 2})
    assert build.to_driver()["weapon_set"] == 2
    assert build.without_import_only().weapon_set is None  # a build written by hand
    assert build.without_import_only(only_sets=True).weapon_set == 2  # the start of a refine-meta run
    assert "weapon_set" not in CandidateBuild.model_validate(BASE).to_driver()
    with pytest.raises(ValidationError):
        CandidateBuild.model_validate({**BASE, "weapon_set": 3})


def test_weapon_set_fields_are_the_importers_and_reach_the_driver_only_when_set():
    data = {"name": "x", "class": "Ranger", "main_skill": {"name": "Lightning Arrow", "full_dps": True},
            "other_skills": [{"gems": ["Boneshatter"], "full_dps": True, "weapon_sets": [2]},
                             {"gems": ["Archmage"], "weapon_sets": [2, 1]}],
            "passives": [1, 2], "set1_passives": [1], "set2_passives": [3]}
    build = CandidateBuild.model_validate(data)
    assert build.other_skills[1].weapon_sets is None  # both sets: the same as none
    assert build.two_sets()
    payload = build.to_driver()
    assert payload["set1_passives"] == [1] and payload["set2_passives"] == [3]
    assert payload["skills"][0]["full_dps"] is True
    assert [g.get("weapon_sets") for g in payload["skills"][1:]] == [[2], None]
    plain = build.without_import_only()
    assert not plain.two_sets() and plain.set1_passives == [] and plain.set2_passives == []
    assert plain.passives == [1, 2] and plain.other_skills[0].gems == ["Boneshatter"]
    payload = plain.to_driver()
    assert "set2_passives" not in payload and all("full_dps" not in g and "weapon_sets" not in g
                                                  for g in payload["skills"])
    # a set-2 skill that isn't in Full DPS adds nothing to it
    assert not CandidateBuild.model_validate({**data, "other_skills": [{"gems": ["Boneshatter"], "weapon_sets": [2]}]}
                                             ).two_sets()
    with pytest.raises(ValueError):
        CandidateBuild.model_validate({**data, "other_skills": [{"gems": ["Boneshatter"], "weapon_sets": [3]}]})
    with pytest.raises(ValueError):
        CandidateBuild.model_validate({**data, "set2_passives": list(range(61))})


FROM_NOTHING = {"jewel": "From Nothing", "of": "Resonance", "socket": 34483}
SPLIT = {"jewel": "Split Personality", "of": "Shadow", "socket": 11753}


def test_path_jewels_are_the_importers_and_one_of_each():
    build = CandidateBuild.model_validate({**BASE, "path_jewels": [FROM_NOTHING, SPLIT], "set1_passives": [1]})
    assert build.to_driver()["path_jewels"] == [FROM_NOTHING, SPLIT]
    assert "path_jewels" not in CandidateBuild.model_validate(BASE).to_driver()
    assert build.without_import_only().path_jewels == []
    kept = build.without_import_only(only_sets=True)
    assert kept.path_jewels == build.path_jewels and kept.set1_passives == []
    for bad in ([FROM_NOTHING, {**FROM_NOTHING, "socket": 7}],  # "Limited to: 1"
                [FROM_NOTHING, {**SPLIT, "socket": 34483}],  # one socket, two jewels
                [{**SPLIT, "of": "Monk"}], [{**FROM_NOTHING, "jewel": "Megalomaniac"}],
                [{**FROM_NOTHING, "of": "Resonance\n+500 to Strength"}], [{**FROM_NOTHING, "mods": ["x"]}]):
        with pytest.raises(ValidationError):
            CandidateBuild.model_validate({**BASE, "path_jewels": bad})
