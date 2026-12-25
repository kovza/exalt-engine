"""Integration tests against a real headless Path of Building (skipped if not set up)."""

import json
import re
import sys
from pathlib import Path

import pytest

from exalt_engine import pobcode, server
from exalt_engine.build_format import CandidateBuild
from exalt_engine.pob import PobCrash, PobEngine, PobError
from exalt_engine.pob_import import import_pob_xml

engine = PobEngine()
pytestmark = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)

SPARK = {
    "name": "Spark test",
    "class": "Sorceress",
    "ascendancy": "Stormweaver",
    "level": 90,
    "main_skill": {"name": "Spark", "supports": ["Controlled Destruction"]},
    "passives": ["Chaos Inoculation", "Lightning Rod"],
    "ascendancy_nodes": ["Heavy Snows"],
    "attribute_preference": "intelligence",
    "items": [
        {"unique": "Adonia's Ego"},
        {"base": "Sapphire Ring", "mods": ["+40% to Cold Resistance"], "slot": "Ring 1"},
    ],
}


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def score(data):
    return engine.score(CandidateBuild.model_validate(data).to_driver())


def test_score_spark():
    r = score(SPARK)
    assert r["mainSkill"] == "Spark"
    assert r["ascendancy"] == "Stormweaver"
    assert r["stats"]["CombinedDPS"] > 0
    assert r["stats"]["Life"] == 1  # Chaos Inoculation
    assert r["stats"]["ColdResist"] > r["stats"]["LightningResist"]  # ring applied
    assert {t["name"] for t in r["pathedTargets"]} == {"Chaos Inoculation", "Lightning Rod", "Heavy Snows"}
    assert r["warnings"] == []
    assert {i["slot"] for i in r["items"]} == {"Weapon 1", "Ring 1"}


def test_unknown_names_become_warnings():
    r = score({**SPARK, "passives": ["Not A Real Node"], "main_skill": {"name": "Spark", "supports": ["Nope Support"]}})
    assert "unknown passive 'Not A Real Node'" in r["warnings"]
    assert "unknown gem 'Nope Support'" in r["warnings"]


def test_builds_do_not_leak_state():
    first = score(SPARK)["stats"]["CombinedDPS"]
    score({**SPARK, "class": "Warrior", "ascendancy": "Titan", "main_skill": {"name": "Boneshatter"}, "items": [], "passives": [], "ascendancy_nodes": []})
    assert score(SPARK)["stats"]["CombinedDPS"] == first


def test_xml_roundtrip_through_code():
    r = score(SPARK)
    again = engine.score_xml(pobcode.decode(pobcode.encode(r["xml"])))
    assert again["stats"]["CombinedDPS"] == r["stats"]["CombinedDPS"]
    assert again["mainSkill"] == "Spark"


def test_bad_class_is_an_error():
    with pytest.raises(PobError, match="unknown class"):
        score({**SPARK, "class": "Necromancer"})


def test_wrong_ascendancy_for_class():
    with pytest.raises(PobError, match="does not belong"):
        score({**SPARK, "ascendancy": "Titan"})


def test_bad_xml_fails_cleanly_and_engine_recovers():
    xml = score(SPARK)["xml"].replace('treeVersion="1_0"', 'treeVersion="9_9"')
    with pytest.raises(PobError):
        engine.score_xml("<PathOfBuilding2><Build></PathOfBuilding2>")
    with pytest.raises(PobError):
        engine.score_xml(xml)
    assert score(SPARK)["stats"]["CombinedDPS"] > 0  # engine restarted and works again


def test_wrong_and_duplicate_slots_warn():
    r = score({**SPARK, "items": [
        {"base": "Sapphire Ring", "mods": ["+40% to Cold Resistance"], "slot": "Helmet"},
        {"base": "Sapphire Ring", "name": "A", "mods": ["+10% to Fire Resistance"], "slot": "Ring 1"},
        {"base": "Sapphire Ring", "name": "B", "mods": ["+20% to Fire Resistance"], "slot": "Ring 1"},
    ]})
    joined = " | ".join(r["warnings"])
    assert "cannot go in slot 'Helmet'" in joined
    assert "replaces 'A, Sapphire Ring' in Ring 1" in joined
    slots = {i["name"]: i.get("slot") for i in r["items"]}
    assert slots["B, Sapphire Ring"] == "Ring 1" and slots["A, Sapphire Ring"] is None
    assert r["stats"]["ColdResist"] == r["stats"]["LightningResist"]  # the helmet ring did nothing


def test_duplicate_node_names_pick_the_nearest_copy():
    warrior = {"class": "Warrior", "main_skill": {"name": "Boneshatter"}}
    r = score({**warrior, "passives": ["Devastation"]})
    one = min(score({**warrior, "passives": [nid]})["passivePointsUsed"] for nid in (1155, 48006))
    assert r["passivePointsUsed"] == one


def test_unknown_config_and_low_level_warn():
    r = score({**SPARK, "level": 2, "config": {"definitelyNotAnOption": 1}})
    joined = " | ".join(r["warnings"])
    assert "unknown config option 'definitelyNotAnOption'" in joined
    assert "need about level" in joined
    assert r["passivePointsAvailable"] >= 1


def test_the_leagues_bonus_passive_point_is_accepted_with_a_note():
    # the example at the level its tree just fits (67 or 68, by Path of Building version), then one and two lower
    example = json.loads((Path(__file__).parents[1] / "examples" / "candidate-build.json").read_text(encoding="utf-8"))
    r = score(example)
    fits = example["level"] - (r["passivePointsAvailable"] - r["passivePointsUsed"])
    for over in (0, 1, 2):
        r = score({**example, "level": fits - over})
        assert r["passivePointsUsed"] - r["passivePointsAvailable"] == over
        summary = server._summarise(r)
        kinds = [p["kind"] for p in summary["playability"]["problems"]]
        assert ("passive_points" in kinds) == (over == 2)
        assert (server.playability.LEAGUE_POINT_NOTE in summary["warnings"]) == (over == 1)
        assert any("need about level" in w for w in summary["warnings"]) == (over == 2)


# What the search below ends with (it tries hundreds of trees, about five minutes)
ONE_POINT_OVER = [
    "A Debt to Darkness", "A Thirst for More", "Abasement", "Anger Management", "Anticipation",
    "Aspect of the Sisters", "Calculated Hunter", "Call Upon the Deep", "Commandments of Silence", "Comradery",
    "Corruption Endures", "Cower Before the First Ones", "Deadly Thorns", "Echoes of Ferocity",
    "Endlessly Soaring", "Everlasting Bloom", "Exhaust All Power", "First Sting", "Flesh Withstands",
    "Forbidden Path", "Friend to Many", "Gift of the Plains", "Give Up Your Essence", "Her Final Bite",
    "Hidden Forms", "Inherited Strength ", "Innate Rune", "Known by All", "Limitless Pursuit", "Lunar Boon",
    "Master of the Arena", "Meditative Focus", "Mentorship", "Mighty Trunk", "Night's Bite", "Nurturing Nature",
    "Path of the Renegade", "Power of the Storm", "Powerful Casting", "Prize of the Hunt",
    "Relinquish Your Life", "Rough Carapace", "Rustle of the Leaves", "Scent of Blood", "Self Sacrificing",
    "Shelter from the Rain", "Shuriken ", "Sigil of Lightning",
]


def test_the_bonus_point_at_level_100_has_no_too_many_points_warning():
    # Path of Building's own warning compares with 123 points: a level 100 tree of 124 would get both messages
    example = json.loads((Path(__file__).parents[1] / "examples" / "candidate-build.json").read_text(encoding="utf-8"))
    base = {**example, "level": 100}
    data = json.loads((Path(server.__file__).parent / "data" / "passives.json").read_text(encoding="utf-8"))
    names = list(example["passives"])
    r = score({**base, "passives": [*names, *ONE_POINT_OVER]})
    over = r["passivePointsUsed"] - r["passivePointsAvailable"]
    for node in data if over != 1 else []:  # (the tree changed) add notables until it's exactly one over
        if node.get("type") != "Notable" or node.get("ascendancy") or node["name"] in names:
            continue
        r = score({**base, "passives": [*names, node["name"]]})
        over = r["passivePointsUsed"] - r["passivePointsAvailable"]
        if over <= 1:
            names.append(node["name"])
        if over == 1:
            break
    assert over == 1
    assert server.playability.POB_TOO_MANY_POINTS in r["pobWarnings"]
    summary = server._summarise(r)
    assert server.playability.POB_TOO_MANY_POINTS not in summary["pob_warnings"]
    assert server.playability.LEAGUE_POINT_NOTE in summary["warnings"]


def test_config_values_are_type_checked():
    r = score({**SPARK, "config": {"enemyLevel": "abc", "enemyIsBoss": "Nonsense", "buffOnslaught": "yes"}})
    joined = " | ".join(r["warnings"])
    assert "'enemyLevel' expects a number" in joined
    assert "'enemyIsBoss' expects one of" in joined
    assert "'buffOnslaught' expects true or false" in joined
    assert score({**SPARK, "config": {"enemyIsBoss": "Pinnacle", "buffOnslaught": True}})["warnings"] == []


EXAMPLES = sorted((Path(__file__).resolve().parent.parent / "examples").glob("candidate-build*.json"))


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_examples_score_cleanly(path):
    """The example builds double as canaries for Path of Building updates."""
    result = score(json.loads(path.read_text()))
    assert result["stats"]["CombinedDPS"] > 0
    assert result["stats"]["Life"] > 0
    assert not result.get("pobWarnings"), result.get("pobWarnings")


TITAN = json.loads((Path(__file__).parent.parent / "examples" / "candidate-build-titan.json").read_text())


def _problems(data):
    from exalt_engine import playability, server

    r = score(data)
    return {p["kind"]: p["text"] for p in playability.problems(server._summarise(r), r["playability"])}


def test_playability_readout_from_path_of_building():
    assert _problems({**TITAN, "level": 90}) == {}
    no_weapon = _problems({**TITAN, "level": 90, "items": [i for i in TITAN["items"] if "Greathammer" not in i["base"]]})
    assert "Boneshatter needs One Hand Mace or Two Hand Mace, and the main hand holds nothing" in no_weapon["weapon"]
    spark = _problems({**TITAN, "level": 90, "main_skill": {"name": "Spark"}})
    assert spark["attributes"].startswith("Spark needs") and "intelligence" in spark["attributes"]
    low = _problems({**TITAN, "level": 10})
    assert "Boneshatter costs" in low["cost"] and "mana per use" in low["cost"]
    assert "needs character level 90, but the build is level 10" in low["gem_level"]
    assert "passive_points" in low


@pytest.mark.parametrize("path", sorted((Path(__file__).parent.parent / "examples").glob("candidate-build*.json")))
def test_examples_are_playable(path):
    assert _problems(json.loads(path.read_text())) == {}


QUEST_RESISTANCES = {"FireResist": -50, "ColdResist": -50, "LightningResist": -50}  # -60 at the end of the campaign, +10


def _without_quest_rewards(xml: str, inputs: str = "") -> str:
    """The build as an older Path of Building would have saved it: no quest passives on its tree (0.26.0 has none
    to take off), and `inputs` in its Configuration tab."""
    ids = {str(q["id"]) for q in json.loads((server.DATA_DIR / "meta.json").read_text(encoding="utf-8")).get("questNodes") or []}
    xml = re.sub(r'(<Spec [^>]*?\bnodes=")([\d,]*)"',
                 lambda m: m[1] + ",".join(n for n in m[2].split(",") if n not in ids) + '"', xml)
    changed = re.sub(r"(<ConfigSet [^>]*?)(/?)>", lambda m: f"{m[1]}>{inputs}" + ("</ConfigSet>" if m[2] else ""), xml, count=1)
    assert not inputs or changed != xml
    return changed


def test_every_build_has_the_campaigns_usual_quest_rewards():
    """Path of Building 0.27.0 moved them from the Configuration tab (on by default) to passives (off by default)."""
    build = {"class": "Sorceress", "ascendancy": "Stormweaver", "level": 90, "main_skill": {"name": "Spark"}}
    r = score(build)
    assert r["stats"]["Spirit"] == 100
    assert {k: r["stats"][k] for k in QUEST_RESISTANCES} == QUEST_RESISTANCES
    assert not r["warnings"]
    assert r["passivePointsUsed"] == 0  # they are free
    # our own code scores the same again, and an older code (none on its tree) is given them
    again = engine.score_xml(r["xml"])
    assert again["stats"] == r["stats"] and not again["warnings"]
    older = engine.score_xml(_without_quest_rewards(r["xml"]))
    assert older["stats"] == r["stats"]
    # one the player turned off in an older version stays off
    off = engine.score_xml(_without_quest_rewards(
        r["xml"], '<Input name="questInterlude 3Kriar VillageLythara" boolean="false"/>'))
    assert off["stats"]["Spirit"] == 60 and off["stats"]["Life"] == r["stats"]["Life"]


def _tree_version(xml: str, version: str) -> str:
    out = xml.replace(f'treeVersion="{json.loads((server.DATA_DIR / "meta.json").read_text(encoding="utf-8"))["treeVersion"]}"',
                      f'treeVersion="{version}"')
    assert out != xml
    return out


@pytest.mark.parametrize("version", ["0_1", "0_5"])
def test_a_code_on_an_older_tree_has_the_quest_rewards_too(version):
    """A code is scored on its own tree version, and the trees before 1_0 never have the rewards' passives."""
    build = {"class": "Sorceress", "ascendancy": "Stormweaver", "level": 90, "main_skill": {"name": "Spark"}}
    xml = score(build)["xml"]
    old = engine.score_xml(_tree_version(_without_quest_rewards(xml), version))
    assert old["stats"]["Spirit"] == 100
    assert {k: old["stats"][k] for k in QUEST_RESISTANCES} == QUEST_RESISTANCES
    again = engine.score_xml(old["xml"])  # our own export of it: counted once
    assert again["stats"] == old["stats"] and not again["warnings"]
    imported = import_pob_xml(old["xml"])
    assert not any("custom modifiers" in w for w in imported.warnings)


@pytest.mark.parametrize("version", [None, "0_5"])
def test_quest_rewards_all_turned_off_stay_off_in_our_own_export(version):
    from exalt_engine.pob import LUA_DIR

    text = (LUA_DIR / "quest_rewards.lua").read_text(encoding="utf-8")
    keys = re.findall(r'key = "([^"]+)"', text)
    assert len(keys) == 9
    build = {"class": "Sorceress", "ascendancy": "Stormweaver", "level": 90, "main_skill": {"name": "Spark"}}
    xml = _without_quest_rewards(score(build)["xml"], "".join(
        '<Input name="' + k.replace("'", "&apos;") + '" boolean="false"/>' for k in keys))
    off = engine.score_xml(_tree_version(xml, version) if version else xml)
    assert off["stats"]["Spirit"] <= 1 and off["stats"]["FireResist"] == -60 and not off["warnings"]
    again = engine.score_xml(off["xml"])
    assert again["stats"] == off["stats"] and not again["warnings"]


def test_a_build_cant_ask_for_more_quest_rewards():
    build = {"class": "Sorceress", "ascendancy": "Stormweaver", "level": 90, "main_skill": {"name": "Spark"}}
    plain = score(build)
    quest = json.loads((server.DATA_DIR / "meta.json").read_text(encoding="utf-8")).get("questNodes") or []
    names = [q["name"] for q in quest if not q["usual"]]
    asked = score({**build, "passives": names + [q["id"] for q in quest]})
    assert asked["stats"] == plain["stats"] and asked["passivePointsUsed"] == 0
    assert len(asked["warnings"]) == 2 * len(names)
    assert all("every build is given the same usual ones" in w for w in asked["warnings"])


def _linked_pob(tmp_path):
    """A Path of Building folder made of links to the real one, with a real Modules folder whose files
    can be taken away one by one (as an update or reinstall does under a running engine)."""
    real = engine.pob_dir
    copy = tmp_path / "pob"
    (copy / "src" / "Modules").mkdir(parents=True)
    for entry in real.iterdir():
        if entry.name != "src":
            (copy / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    for entry in (real / "src").iterdir():
        if entry.name != "Modules":
            (copy / "src" / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    for entry in (real / "src" / "Modules").iterdir():
        (copy / "src" / "Modules" / entry.name).symlink_to(entry)
    return copy


@pytest.mark.skipif(sys.platform == "win32", reason="needs symbolic links")
def test_pob_files_vanishing_mid_run_is_an_engine_fault(tmp_path):
    # An early Worldcutter attempt: the local copy was reinstalled while the server ran, and PoB
    # could not load Modules/BuildDisplayStats.lua. That is the engine's fault (retried, never charged),
    # not the build's.
    pob = _linked_pob(tmp_path)
    moved = PobEngine(pob_dir=pob)
    try:
        assert moved.score(CandidateBuild.model_validate(SPARK).to_driver())["stats"]["CombinedDPS"] > 0
        module = pob / "src" / "Modules" / "BuildDisplayStats.lua"
        target = module.readlink()
        module.unlink()
        with pytest.raises(PobCrash, match="missing from, or changed in, the installation.*BuildDisplayStats.lua: No such file"):
            moved.score(CandidateBuild.model_validate(SPARK).to_driver())
        module.symlink_to(target)
        assert moved.score(CandidateBuild.model_validate(SPARK).to_driver())["stats"]["CombinedDPS"] > 0
    finally:
        moved.close()


MASTER_AT_ARMS = {"name": "x", "class": "Duelist", "ascendancy": "Master at Arms", "level": 90,
                  "main_skill": {"name": "Charged Slash"}}


def test_ascendancy_nodes_behind_a_choice_set_the_choice():
    # A Charged Slash concept: Lightning Strikes, Deadly Current and The Storm Lord only exist once
    # "Lessons in War" is set to Brinerot, so they came back "cannot be reached".
    r = score({**MASTER_AT_ARMS, "ascendancy_nodes": ["Lightning Strikes", "Deadly Current", "The Storm Lord"]})
    assert r["warnings"] == []
    assert {t["name"] for t in r["pathedTargets"]} >= {"Lightning Strikes", "Deadly Current", "The Storm Lord"}
    assert '<VariantOverride effectId="20051" nodeId="635"/>' in r["xml"]  # the choice is kept in the code
    assert score({**MASTER_AT_ARMS, "ascendancy_nodes": ["Lessons in War", "Heat Mirage"]})["warnings"] == []


def test_conflicting_choices_and_other_ascendancies_say_why():
    r = score({**MASTER_AT_ARMS, "ascendancy_nodes": ["Lightning Strikes", "Forged in Pain"]})
    assert r["warnings"] == ["passive 'Forged in Pain' needs 'Lessons in War' set to Redblade, but 'Lightning Strikes' "
                             "needs it set to Brinerot: only one can be chosen"]
    r = score({**MASTER_AT_ARMS, "ascendancy_nodes": ["Heavy Snows"]})
    assert r["warnings"] == ["passive 'Heavy Snows' belongs to a different ascendancy (Stormweaver, not Master at Arms)"]


def test_gem_effects_path_of_building_does_not_model_are_named():
    # A Perforate round: Herald of Blood "added 0.0%" because PoB doesn't model its Bleeding bonus.
    from exalt_engine import server

    r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Perforate", "supports": ["Hit and Run"]},
               "other_skills": [{"gems": ["Herald of Blood"]}],
               "items": [{"base": "Corroded Longsword", "slot": "Weapon 1"}]})
    gems = {u["gem"]: u["lines"] for u in r["unmodelled"]}
    assert any("Magnitude of Bleeding" in line for line in gems["Herald of Blood"])
    assert "Hit and Run" in gems and "Perforate" not in gems  # the main skill's own mechanics aren't listed
    summary = server._summarise(r)
    assert [u["gem"] for u in summary["not_modelled"]] == ["Herald of Blood", "Hit and Run"]
    assert ["Path of Building doesn't model part of Herald of Blood, Hit and Run (see not_modelled): those parts "
            "aren't in these numbers"] == [w for w in summary["warnings"] if "doesn't model" in w]
    assert score(SPARK)["unmodelled"] == []


def test_only_missing_pob_files_count_as_an_engine_fault():
    from exalt_engine.pob import _missing_pob_file

    assert _missing_pob_file("Error:\n\nIn 'OnFrame': _SimpleGraphic.def.lua:482: LoadModule() error loading "
                             "'Modules/BuildDisplayStats.lua': Modules/BuildDisplayStats.lua: No such file or directory")
    assert _missing_pob_file("error loading module 'pob_boot' from file './pob_boot.lua':\n\tsyntax error")
    assert not _missing_pob_file("Path of Building error: could not read the build: No such file or directory")


def test_worldcutter_ranks_on_one_stage_with_full_stages_as_up_to():
    # Worldcutter: "150% more Damage per additional Stage", up to 3. PoB counts one stage, and Boss DPS (what it's
    # ranked on) stays that; all three stages every use (x4) is shown beside it as "up to", an estimate. The stage
    # line stays something PoB leaves out, so it's also likely understated (reserve, not dropped, at a cut).
    from exalt_engine import server, tuning

    full = score({**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": SWORD})
    stages = full["perUse"]["stages"]
    assert (stages["count"], stages["perStage"], stages["multiplier"]) == (3, 150, 4)
    assert stages["upTo"] == pytest.approx(full["stats"]["CombinedDPS"] * 4, rel=1e-3)  # stats are rounded
    assert full["stats"]["CombinedDPS"] == pytest.approx(full["perUse"]["converted"], abs=0.01)
    summary = server._summarise(full)
    main = summary["main_skill_not_modelled"]
    assert main["gem"] == "Worldcutter"
    assert any("per additional stage" in line.casefold() for line in main["lines"])  # left out of the number
    assert "Worldcutter" not in {u["gem"] for u in full["unmodelled"]}  # an assumption, not a gem to judge
    estimate = summary["damage_split"]["estimate"]
    assert estimate["stages"] == 3 and estimate["up_to"] == pytest.approx(stages["upTo"], abs=0.1)
    assert "up to about" in summary["damage_split"]["note"]
    attempt = tuning.Attempt(round=0, score=1.0, stats={}, damage_split=summary["damage_split"],
                             main_not_modelled=main)
    assert tuning.understated_lines(attempt)
    tags = server._tags(attempt)
    labels = [t["label"] for t in tags]
    assert "Estimate" in labels and "Likely understated" in labels
    assert next(t["text"] for t in tags if t["label"] == "Estimate").startswith(f"Up to about {stages['upTo']:,.0f}")


def test_the_up_to_figure_counts_only_the_stages_left():
    """Path of Building 0.27.0 counts the Worldcutter stages a code has set: "up to" must not add them twice."""
    text = (engine.pob_dir / "src" / "Data" / "Skills" / "act_str.lua").read_text(encoding="utf-8")
    if "Multiplier:WorldcutterMaxStages" not in text:
        pytest.skip("this Path of Building doesn't count stages")
    build = {**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": SWORD}
    one = score(build)
    xml = one["xml"]
    gem = re.search(r'<Gem [^>]*nameSpec="Worldcutter"', xml).group(0)

    def at(stages):
        return engine.score_xml(xml.replace(gem, f'{gem} skillStageCount="{stages}"'))

    two, three = at(2), at(3)
    assert one["perUse"]["stages"]["counted"] == 1 and two["perUse"]["stages"]["counted"] == 2
    assert two["perUse"]["stages"]["upTo"] == pytest.approx(one["perUse"]["stages"]["upTo"], rel=0.02)
    assert three["perUse"]["converted"] == pytest.approx(one["perUse"]["stages"]["upTo"], rel=0.02)
    assert "stages" not in three["perUse"]  # all of them counted: no estimate left, and no line left out
    lines = [" ".join((r.get("mainUnmodelled") or {}).get("lines") or []).casefold() for r in (one, two, three)]
    assert ["per additional stage" in x for x in lines] == [True, True, False]
    assert "at 2 stages" in server._summarise(two)["damage_split"]["note"]


def test_a_skill_that_spends_charges_says_where_they_come_from():
    # An Eviscerate build won on a number PoB gets by using it nonstop: it spends a Frenzy Charge per use,
    # which PoB doesn't count, and nothing in the build gave charges.
    sword = [{"base": "Corroded Longsword", "slot": "Weapon 1"}]
    need = score({**MASTER_AT_ARMS, "main_skill": {"name": "Eviscerate"}, "items": sword})["resourceNeed"]
    assert need["skill"] == "Eviscerate" and need["resource"] == "frenzy charge" and need["amount"] == 1
    assert need["sources"] == [] and need["glory"] is False
    with_gem = score({**MASTER_AT_ARMS, "main_skill": {"name": "Eviscerate"}, "items": sword,
                      "other_skills": [{"gems": ["Combat Frenzy"]}]})["resourceNeed"]
    assert with_gem["sources"] == ["Combat Frenzy"]
    # Frenzied Slicing only gives charges on dismembering killing blows: a boss gives none
    with_support = score({**MASTER_AT_ARMS, "main_skill": {"name": "Eviscerate", "supports": ["Frenzied Slicing"]},
                          "items": sword})["resourceNeed"]
    assert with_support["sources"] == []
    # a skill with no such cost has none
    assert score({**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": sword}).get("resourceNeed") is None


def test_a_glory_skill_is_always_limited():
    r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Hammer of the Gods"},
               "items": [{"base": "Wooden Club", "slot": "Weapon 1"}]})
    assert r["resourceNeed"]["glory"] is True and r["resourceNeed"]["resource"] == "Glory"


def test_charges_from_items_count_but_not_from_kills():
    sword = {"base": "Corroded Longsword", "slot": "Weapon 1"}

    def sources(line):
        ring = {"base": "Iron Ring", "slot": "Ring 1", "mods": [line]}
        return score({**MASTER_AT_ARMS, "main_skill": {"name": "Eviscerate"},
                      "items": [sword, ring]})["resourceNeed"]["sources"]

    assert sources("Gain a Frenzy Charge on Critical Hit") != []
    assert sources("10% chance to gain a Frenzy Charge on kill") == []  # a Pinnacle boss gives no kills
    assert sources("+1 to Maximum Frenzy Charges") == []


def test_the_optimizer_keeps_a_support_that_gives_the_charges():
    # it adds no damage, so tuning supports by damage alone dropped it (and the build went back to unverified)
    b = CandidateBuild.model_validate({**MASTER_AT_ARMS, "main_skill": {"name": "Eviscerate", "supports": [
        "Frenzied Riposte", "Brutality"]}, "items": [{"base": "Corroded Longsword", "slot": "Weapon 1"}]})
    assert score(b.model_dump(by_alias=True))["resourceNeed"]["sources"] == ["Frenzied Riposte"]
    result = engine.optimize(b.to_driver(), {"time_budget_s": 20, "top_n": 2, "max_evaluations": 1500})
    assert result["variants"] and all("Frenzied Riposte" in v["main_supports"] for v in result["variants"])


def test_boss_dps_is_split_into_its_parts():
    # An Eviscerate build showed 347,214 Boss DPS but only 233,564 of hit damage: the rest was a mystery.
    r = score({**SPARK, "main_skill": {"name": "Fireball", "supports": ["Searing Flame I"]}})
    split = r["damageSplit"]
    assert split["hit"] > 0 and split["ignite"] > 0
    parts = sum(split.get(k) or 0 for k in ("hit", "impale", "skillDot", "bleed", "ignite", "poison", "otherDot"))
    assert parts * split["cullMultiplier"] * split["reservationMultiplier"] == pytest.approx(split["combined"], rel=1e-3)
    assert split["combined"] == pytest.approx(r["stats"]["CombinedDPS"], rel=1e-3)


def test_a_per_use_skill_with_no_known_use_rate_stays_per_use():
    # Volcano's damage comes out of a Channel PoB doesn't time: no use rate, so Boss DPS stays damage per
    # use (hit and impale only: PoB leaves damage over time out of it) and the build is unverified.
    from exalt_engine import server

    r = score({"name": "x", "class": "Duelist", "level": 90, "main_skill": {"name": "Volcano"}})
    info = r["perUse"]
    assert info["id"] == "VolcanoPlayer" and "Channelled" in info["reason"] and "converted" not in info
    raw = r["damageSplit"]
    assert raw["hitIsAverage"] is True and raw["hit"] > 0 and "perUse" not in raw
    assert not {"skillDot", "bleed", "ignite", "poison", "otherDot"} & set(raw)
    parts = (raw["hit"] + (raw.get("impale") or 0)) * raw["cullMultiplier"] * raw["reservationMultiplier"]
    assert parts == pytest.approx(r["stats"]["CombinedDPS"], rel=1e-3)
    summary = server._summarise(r)
    assert summary["damage_split"]["per_use"] is True and "converted" not in summary["damage_split"]
    assert "Volcano's damage per use" in summary["unverified"] and "Channelled" in summary["unverified"]


FLAMEBLAST = {"name": "x", "class": "Sorceress", "level": 90, "main_skill": {"name": "Flameblast"}}


def test_flameblast_is_scored_as_full_channels_with_the_release():
    from exalt_engine import server

    r = score(FLAMEBLAST)
    info, raw = r["perUse"], r["damageSplit"]
    full = info["fullChannel"]
    assert full["stages"] == 10 and full["release"] == 0.6
    # 10 stages at its cast time, then the release, all in the hit time that ailments use
    assert full["channelTime"] == pytest.approx(10 * info["time"]) and info["rate"] == pytest.approx(
        1 / (full["channelTime"] + 0.6))
    assert raw["hit"] == pytest.approx(info["perUse"] * info["rate"], rel=1e-3)
    assert r["stats"]["CombinedDPS"] == pytest.approx(raw["hit"] + (raw["ignite"] or 0), rel=1e-3)
    # beside it: one stage every time, and Path of Building's own number (a use at the one stage it assumes)
    assert 0 < full["oneStage"] < info["converted"]
    assert full["pobStages"] == 1 and full["pobPerUse"] == pytest.approx(info["perUse"] * 1.75 / 8.5, rel=1e-3)
    summary = server._summarise(r)
    said = summary["damage_split"]["full_channel"]
    assert said["one_stage"] == pytest.approx(full["oneStage"], abs=0.1) and "our assumption" in said["text"]
    assert "use rate" not in (summary.get("unverified") or "")
    # the code Path of Building gets is at the full channel, and scores the same; its own stage count is said
    again = engine.score_xml(r["xml"])
    assert 'skillStageCount="10"' in r["xml"]
    assert again["stats"]["CombinedDPS"] == pytest.approx(r["stats"]["CombinedDPS"], rel=1e-6)
    three = engine.score_xml(r["xml"].replace('skillStageCount="10"', 'skillStageCount="3"'))
    assert three["perUse"]["fullChannel"]["pobStages"] == 3
    assert three["perUse"]["fullChannel"]["pobPerUse"] == pytest.approx(info["perUse"] * 3.25 / 8.5, rel=1e-3)
    assert three["stats"]["CombinedDPS"] == pytest.approx(r["stats"]["CombinedDPS"], rel=1e-6)


def test_burgeon_counts_the_full_channels_own_time():
    slow = {**FLAMEBLAST, "main_skill": {"name": "Flameblast", "supports": ["Burgeon II"]}}
    plain, r = score(FLAMEBLAST), score(slow)
    full = r["perUse"]["fullChannel"]
    assert full["countedSeconds"] == int(full["channelTime"] + 1e-4) >= 2 and full["settingSeconds"] == 0
    # 20% more damage a second, up to 40%
    assert r["perUse"]["perUse"] == pytest.approx(plain["perUse"]["perUse"] * 1.4, rel=1e-3)
    assert "countedSeconds" not in plain["perUse"]["fullChannel"]  # nothing in it grows while channelling
    # Path of Building's own number has the build's own setting, and the build's own setting changes nothing else
    assert full["pobPerUse"] == pytest.approx(plain["perUse"]["fullChannel"]["pobPerUse"], rel=1e-3)
    for seconds in (1, 9):
        again = engine.score_xml(r["xml"], {"multiplierChannelling": seconds})
        assert again["stats"]["CombinedDPS"] == pytest.approx(r["stats"]["CombinedDPS"], rel=1e-6)
        assert again["perUse"]["fullChannel"]["settingSeconds"] == seconds
        assert again["perUse"]["fullChannel"]["pobPerUse"] > full["pobPerUse"]
    # with a channel under 2 seconds only 1 is counted
    ring = {"base": "Gold Ring", "slot": "Ring 1", "mods": ["60% increased Cast Speed"]}
    fast, bare = score({**slow, "items": [ring]}), score({**FLAMEBLAST, "items": [ring]})
    assert 1 <= fast["perUse"]["fullChannel"]["channelTime"] < 2 and fast["perUse"]["fullChannel"]["countedSeconds"] == 1
    assert fast["perUse"]["perUse"] == pytest.approx(bare["perUse"]["perUse"] * 1.2, rel=1e-3)


@pytest.mark.parametrize(("support", "says"), [("Spell Totem", "when you Channel it yourself"),
                                                ("Hourglass", "it has a cooldown")])
def test_flameblast_that_isnt_channelled_back_to_back_is_unverified(support, says):
    from exalt_engine import server

    r = score({**FLAMEBLAST, "main_skill": {"name": "Flameblast", "supports": [support]}})
    assert says in r["perUse"]["reason"] and "converted" not in r["perUse"]
    summary = server._summarise(r)
    assert ("very different" in server._unverified_text(summary["unverified"])) == (support == "Hourglass")
    assert "at 10 stages" in summary["unverified"]  # what the number shown is worked out at
    assert says in summary["unverified"] and "full_channel" not in (summary.get("damage_split") or {})


def test_a_scored_code_can_list_what_its_own_configuration_assumes():
    r = score(FLAMEBLAST)
    xml = r["xml"]
    assert "conditions" not in engine.score_xml(xml)
    withered = engine.score_xml(xml, {"multiplierWitheredStackCount": 10})["xml"]
    listed = engine.score_xml(withered, {"enemyIsBoss": "Pinnacle"}, conditions=True)["conditions"]
    assert {c["key"]: c["value"] for c in listed}["multiplierWitheredStackCount"] == 10
    assert "enemyIsBoss" not in {c["key"] for c in listed}


def test_cast_speed_raises_flameblasts_mana_cost():
    ring = {"base": "Gold Ring", "slot": "Ring 1", "mods": ["20% increased Cast Speed"]}
    plain, fast = score(FLAMEBLAST), score({**FLAMEBLAST, "items": [ring]})

    def share(r):
        channel = r["perUse"]["fullChannel"]["channelTime"]
        return channel / (channel + 0.6)

    assert fast["perUse"]["fullChannel"]["channelTime"] == pytest.approx(
        plain["perUse"]["fullChannel"]["channelTime"] / 1.2, rel=1e-3)
    assert fast["manaSustain"]["costPerSecond"] == pytest.approx(
        1.2 * plain["manaSustain"]["costPerSecond"] * share(fast) / share(plain), rel=1e-3)
    # (the release isn't channelling, so it costs nothing)
    assert fast["manaSustain"]["channelShare"] == pytest.approx(share(fast), rel=1e-6)
    # another skill's cost isn't touched
    assert "castSpeedCost" not in score({**SPARK, "items": [ring]})["manaSustain"]


SWORD = [{"base": "Corroded Longsword", "slot": "Weapon 1"}]


def test_worldcutter_is_scored_per_second_from_its_own_attack_time():
    # PoB shows Worldcutter per use, and its main hand swings at the sword's rate (1.3 a second), ignoring the
    # skill's own 2.666 s attack time (its off hand uses it). Scored at its own time, sped up by attack speed,
    # so its hits, impale and ailments are all at the real rate; its bleed is added once.
    from exalt_engine import server

    plain = score({**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": SWORD})
    info = plain["perUse"]
    assert info["source"] == "own attack time" and info["ownAttackTime"] == pytest.approx(2.666)
    assert info["rate"] == pytest.approx(1 / 2.666, rel=1e-3) and info["rate"] == pytest.approx(info["speed"])
    assert info["converted"] == pytest.approx(info["perUse"] * info["rate"], rel=1e-3)  # damage per use x uses a second
    assert plain["stats"]["CombinedDPS"] == pytest.approx(info["converted"], abs=0.01)  # stats are rounded
    gloves = {"base": "Stocky Mitts", "slot": "Gloves", "mods": ["10% increased Attack Speed"]}
    faster = score({**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": [*SWORD, gloves]})["perUse"]
    assert faster["rate"] == pytest.approx(1.1 / 2.666, rel=1e-3)  # attack speed still applies
    bled = score({**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter", "supports": ["Bleed III"]}, "items": SWORD})
    split = bled["damageSplit"]
    assert split["bleed"] > 0 and split["perUse"]["rate"] == pytest.approx(info["rate"], rel=1e-6)
    whole = (split["hit"] + split["bleed"]) * split["cullMultiplier"] * split["reservationMultiplier"]
    assert bled["stats"]["CombinedDPS"] == pytest.approx(whole, abs=0.01)  # the bleed once, never times the rate
    summary = server._summarise(bled)
    assert "per use" not in summary.get("unverified", "")  # its rate is known (a bare build may not sustain its mana)
    converted = summary["damage_split"]["converted"]
    assert converted["rate_from"] == "own attack time" and converted["uses_per_second"] == pytest.approx(0.375, abs=1e-3)
    assert "per use" in summary["damage_split"]["note"]


def test_a_per_use_attack_is_scored_at_its_attack_rate():
    # Leap Slam: PoB's own per-second hit damage (damage per use x attacks a second) is the number
    r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Leap Slam"},
               "items": [{"base": "Felled Greatclub", "slot": "Weapon 1"}]})
    info = r["perUse"]
    assert info["source"] == "attack time" and info["rate"] == pytest.approx(info["speed"])
    assert r["stats"]["CombinedDPS"] == pytest.approx(r["stats"]["TotalDPS"], abs=0.01)
    assert r["stats"]["CombinedDPS"] == pytest.approx(info["perUse"] * info["speed"], rel=1e-3)
    assert info["perUse"] > r["stats"]["CombinedDPS"]  # slower than one use a second


def test_a_per_second_skill_is_unchanged():
    r = score(SPARK)
    assert "perUse" not in r and "perUse" not in r["damageSplit"] and "hitIsAverage" not in r["damageSplit"]


def test_a_converted_build_is_never_converted_twice():
    # scoring the same build twice, or its own exported code, gives the same per-second number
    b = {**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": SWORD}
    first = score(b)
    for r in (score(b), engine.score_xml(first["xml"])):
        assert r["stats"]["CombinedDPS"] == pytest.approx(first["stats"]["CombinedDPS"], rel=1e-9)
        assert r["perUse"]["perUse"] == pytest.approx(first["perUse"]["perUse"], rel=1e-9)


def test_the_optimizer_ranks_the_per_second_number():
    b = CandidateBuild.model_validate({**MASTER_AT_ARMS, "main_skill": {"name": "Worldcutter"}, "items": SWORD})
    result = engine.optimize(b.to_driver(), {"time_budget_s": 20, "top_n": 1, "max_evaluations": 300})
    best = result["variants"][0]
    again = engine.score_xml(best["xml"])
    assert best["objective"] == pytest.approx(again["stats"]["CombinedDPS"], abs=0.1)  # both rounded
    assert again["perUse"]["converted"] == pytest.approx(best["objective"], abs=0.1)
    assert best["objective"] < again["perUse"]["perUse"]  # the slower per-second number, not damage per use


def test_an_option_of_a_choice_passive_can_be_asked_for_by_name():
    # A run asked for Master at Arms' Bait and Switch: an option of the choice passive Defensive Styles. It
    # came back "unknown passive"; now the option is set, by its name or as "Choice: Option".
    import asyncio

    from exalt_engine import server

    for ask in ("Bait and Switch", "Defensive Styles: Bait and Switch", "bait and switch"):
        r = score({**MASTER_AT_ARMS, "ascendancy_nodes": [ask]})
        assert {"choice": "Defensive Styles", "option": "Bait and Switch"} in r["choices"]
        assert re.search(r'<VariantOverride (effectId="25284" nodeId="57008"|nodeId="57008" effectId="25284")',
                         r["xml"])
        summary = server._summarise(r)
        assert "Defensive Styles: Bait and Switch" in summary["choices"]
        # Formative Years lies on the path and gets PoB's first option: one warning, the details beside it
        assert summary["choice_passives"] == [
            "Formative Years has Path of Building's first option, Blackguard Training, as no option was asked for "
            "(ask for one as 'Formative Years: <option>')"]
        assert [w for w in summary["warnings"] if "choice passive" in w] == [
            "1 choice passive(s) have Path of Building's first option, as no option was asked for (see "
            "choice_passives): ask for the one wanted"]
    asyncio.run(server._precheck(CandidateBuild.model_validate(
        {**MASTER_AT_ARMS, "ascendancy_nodes": ["Bait and Switch", "Formative Years: Pit Fighter"], "items": SWORD})))
    r = score({**MASTER_AT_ARMS, "ascendancy_nodes": ["Bait and Switch", "Formative Years: Pit Fighter"]})
    assert r["warnings"] == [] and "choice_passives" not in server._summarise(r)
    # what can't be had is said, and refused before optimizing
    cases = {
        ("Bait and Switch", "Restraint"): "'Bait and Switch' and 'Restraint' are both options of 'Defensive Styles': "
                                          "only one can be chosen",
        ("Lightning Strikes", "Lessons in War: Redblade"): "passive 'Lightning Strikes' needs 'Lessons in War' set to "
            "Brinerot, but Redblade was asked for: only one can be chosen",
        ("Point Blank",): "passive 'Point Blank' belongs to a different ascendancy (Deadeye, not Master at Arms)",
        ("Defensive Styles: Nope",): "unknown passive 'Defensive Styles: Nope'",
    }
    for nodes, warning in cases.items():
        r = score({**MASTER_AT_ARMS, "ascendancy_nodes": list(nodes)})
        assert any(w.startswith(warning) for w in r["warnings"]), (nodes, r["warnings"])
        with pytest.raises(server.SetupRefused):
            asyncio.run(server._precheck(CandidateBuild.model_validate(
                {**MASTER_AT_ARMS, "ascendancy_nodes": list(nodes), "items": SWORD})))
    # the choice passive itself, with no option asked for, gets Path of Building's first option: said, not hidden
    r = score({**MASTER_AT_ARMS, "ascendancy_nodes": ["Defensive Styles"]})
    assert "Defensive Styles has Path of Building's first option, Restraint, as no option was asked for (ask for one " \
           "as 'Defensive Styles: <option>')" in server._summarise(r)["choice_passives"]
    # a passive that needs an option sets it on purpose: nothing to say
    for nodes in (["Lightning Strikes"], ["Lessons in War", "Heat Mirage"]):
        r = score({**MASTER_AT_ARMS, "ascendancy_nodes": nodes})
        assert r["warnings"] == [] and "choicesNotPicked" not in r and "choice_passives" not in server._summarise(r)


def test_options_with_the_passives_own_name_go_by_the_skill_they_grant():
    # Infiltrator's Target: Cadigan's Forge options all carry the passive's own name; they differ only by
    # the skill they grant, so that's how they are asked for, and a code's own option comes back as it was
    infiltrator = {"name": "x", "class": "Shadow", "ascendancy": "Infiltrator", "level": 90,
                   "main_skill": {"name": "Spark"}}
    for ask in ("Conductive Runes", "Target: Cadigan's Forge: Conductive Runes"):
        r = score({**infiltrator, "ascendancy_nodes": [ask]})
        assert {"choice": "Target: Cadigan's Forge", "option": "Conductive Runes"} in r["choices"], r["warnings"]
        assert re.search(r'<VariantOverride (effectId="9043" nodeId="15622"|nodeId="15622" effectId="9043")', r["xml"])
    from exalt_engine.pob_import import import_pob_xml

    imported = import_pob_xml(r["xml"]).candidate()
    assert "Target: Cadigan's Forge: Conductive Runes" in imported.ascendancy_nodes
    r = score({**infiltrator, "ascendancy_nodes": ["Target: Cadigan's Forge"]})
    assert any("first option, Leylines (ask for one as 'Target: Cadigan's Forge: <option>')" in w
               for w in r["warnings"])


def test_supports_whose_limit_pob_doesnt_count_make_the_number_unverified():
    # A Fangs build scored 425,436 with Hit and Run: PoB gives its 40% more speed on every use, though it can
    # only be used after moving 10 metres. Ferocity's speed needs a Frenzy Charge it spends every use.
    from exalt_engine import server

    for gem, words in (("Hit and Run", "moving 10 metres"), ("Ferocity", "Frenzy Charge")):
        r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash", "supports": [gem]}, "items": SWORD})
        assert [u["gem"] for u in r["limitedSupports"]] == [gem] and words in r["limitedSupports"][0]["reason"]
        summary = server._summarise(r)
        assert summary["limited_supports"] == [gem]
        assert summary["unverified"].startswith("Path of Building counts a support's bonus but not its limit")
    plain = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash", "supports": ["Heft"]}, "items": SWORD})
    assert "limitedSupports" not in plain


def test_a_support_whose_cost_isnt_counted_is_said_but_isnt_unverified():
    from exalt_engine import server

    r = score({**SPARK, "main_skill": {"name": "Spark", "supports": ["Extraction", "Hourglass", "Shock Conduction II"]}})
    # (Hourglass: a hit's own damage waits for its cooldown, and Spark burns for next to nothing)
    assert [u["gem"] for u in r["uncountedSupports"]] == ["Extraction", "Shock Conduction II"]
    summary = server._summarise(r)
    said = [w for w in summary["warnings"] if w.startswith("Path of Building doesn't count all that Extraction")]
    assert len(said) == 1 and "spends life" in said[0]
    assert "Extraction" not in (summary.get("unverified") or "")
    assert said[0] in server._assumptions([], None, None, summary["warnings"])  # (the card and the viewer show it)
    # one that's only gone from the game is a warning, not something the number assumes
    gone = [w for w in summary["warnings"] if "no longer obtainable" in w]
    assert gone == ["Path of Building marks Shock Conduction II as no longer obtainable, so the optimizer never adds it"]
    assert gone[0] not in server._assumptions([], None, None, summary["warnings"])
    assert "uncountedSupports" not in score(SPARK)
    # damage over time is counted as always on, whatever the cooldown
    ritual = score({**SPARK, "main_skill": {"name": "Profane Ritual", "supports": ["Hourglass"]}})
    assert [u["gem"] for u in ritual["uncountedSupports"]] == ["Hourglass"]
    # a hit skill's bleeding waits for it, like the hits: the support can be swapped, with nothing to say
    slam = {**MASTER_AT_ARMS, "main_skill": {"name": "Boneshatter", "supports": ["Bleed III", "Hourglass"]},
            "items": [{"base": "Oak Greathammer", "slot": "Weapon 1", "mods": []}]}
    bled = score(slam)
    assert bled["damageSplit"]["bleed"] > 0 and "uncountedSupports" not in bled


def test_a_totems_mana_is_its_upkeep_not_nonstop_placement():
    # Path of Building charges a totem skill as if totems were placed nonstop (a Shaman's Sunder: 813 mana a second).
    # One totem is placed again each time it runs out, as the hit damage shown is one totem's.
    import xml.etree.ElementTree as ET

    warrior = {"name": "x", "class": "Warrior", "ascendancy": "Titan", "level": 90,
               "items": [{"base": "Massive Greathammer", "slot": "Weapon 1"}]}
    own = score({**warrior, "main_skill": {"name": "Shockwave Totem"}})["manaSustain"]
    assert own["costPerSecond"] == pytest.approx(own["costPerUse"] / 12, rel=0.01)  # it lasts 12 s
    # a totem gem that holds another skill: Path of Building leaves its 8 s off the skill it holds
    alone = score({**warrior, "main_skill": {"name": "Sunder"}})
    root = ET.fromstring(alone["xml"])
    group = next(g for g in root.iter("Skill") if any(x.get("nameSpec") == "Sunder" for x in g))
    group.insert(0, ET.Element("Gem", {**group.find("Gem").attrib, "nameSpec": "Ancestral Warrior Totem",
                                       "skillId": "AncestralWarriorTotemPlayer", "variantId": "AncestralWarriorTotem",
                                       "gemId": "Metadata/Items/Gems/SkillGemAncestralWarriorTotem"}))
    group.set("mainActiveSkill", "2")
    held = engine.score_xml(ET.tostring(root, encoding="unicode"))
    assert held["mainSkill"] == "Sunder"
    assert held["manaSustain"]["costPerSecond"] == pytest.approx(held["manaSustain"]["costPerUse"] / 8, rel=0.01)
    # any other skill still pays on every use
    assert alone["manaSustain"]["costPerSecond"] > alone["manaSustain"]["costPerUse"] / 8 * 2


def test_a_mana_cost_it_cant_keep_paying_makes_the_number_unverified():
    # A Worldcutter build: 454 mana a swing from 487, 19.5 back a second, 0.36 swings a second (about 162 a second).
    # One mana flask is counted, at the rate its charges come back; with nothing refilling them, it gives nothing.
    from exalt_engine import server, tuning

    flask = {"name": "Ultimate Mana Flask", "default": True, "perUse": 372, "chargesPerUse": 10, "chargesPerSecond": 0,
             "perSecond": 0, "full": 2604}
    raw = {"costPerSecond": 161.78, "costPerUse": 454, "pool": 487, "regen": 19.5, "leech": 0, "flask": flask,
           "income": 19.5, "deficit": 142.28}
    summary = server._summarise({"manaSustain": raw})
    assert summary["cannot_sustain"] == (
        "Mana may not sustain by Path of Building's numbers: its main skill "
        "costs 161.8 mana a second (454 a use, from 487 mana) and gets back 19.5 "
        "(regeneration 19.5; one Ultimate Mana Flask (assumed: normal, 20% quality) 0, as nothing in the build "
        "refills its charges in a boss fight), so it can keep that up only about 12% of the time")
    assert summary["unverified"] == summary["cannot_sustain"]  # it can't win outright any more
    a = tuning.Attempt(round=0, score=1.0, stats={}, unverified=summary["unverified"],
                       cannot_sustain=summary["cannot_sustain"])
    # (the reason it's unverified is only that: one tag says it)
    tags = server._tags(a)
    assert [(t["label"], t["kind"]) for t in tags] == [("Mana may not sustain", "warn")]
    assert tags[0]["text"].endswith("of the time. So its number is unverified, and a build whose mana lasts normally "
                                    "goes before it.")
    assert [t["label"] for t in server._summary_notes(summary)["tags"]] == ["Mana may not sustain"]
    # a run scored before this step had the warning without it being a reason: no claim it's unverified
    old = server._tags(tuning.Attempt(round=0, score=1.0, stats={}, cannot_sustain=summary["cannot_sustain"]))
    assert old[0]["text"].endswith("of the time.")
    # a flask whose charges come back pays its share
    refilled = {**flask, "chargesPerSecond": 0.6, "perSecond": 22.32}
    text = server._sustain_verdict({**raw, "flask": refilled, "income": 41.82, "deficit": 119.96})
    assert "one Ultimate Mana Flask (assumed: normal, 20% quality) 22.3 (0.6 charges a second)" in text
    for paid in ({"leech": 150.0, "income": 169.5, "deficit": 0}, {"income": 161.8, "deficit": 0.0}):
        assert "cannot_sustain" not in (s2 := server._summarise({"manaSustain": {**raw, **paid}}))
        assert "unverified" not in s2
    # mana that's paid for isn't called short when the life cost is what isn't (deficit is the whole shortfall)
    both = {"costPerSecond": 10.0, "regen": 50.0, "leech": 0, "income": 50.0, "manaDeficit": 0, "deficit": 80.0,
            "life": {"costPerSecond": 100.0, "regen": 20.0, "leech": 0, "income": 20.0, "deficit": 80.0}}
    assert "numbers: its main skill costs 100.0 life a second" in server._sustain_verdict(both)
    # the tolerance is per check, in the verdict as in mana_sustain.lua's deficit
    assert server._sustain_verdict({"costPerSecond": 10.0, "income": 9.96, "manaDeficit": 0.04, "deficit": 0,
                                    "life": {"costPerSecond": 5.0, "income": 4.96, "deficit": 0.04}}) is None
    # Eldritch Battery: energy shield pays first, then mana; one check against both
    battery = {"costPerSecond": 120.0, "regen": 30.0, "leech": 0, "income": 70.0, "manaDeficit": 50.0, "deficit": 50.0,
               "battery": {"costPerSecond": 120.0, "regen": 40.0, "leech": 0}}
    assert server._sustain_verdict(battery) == (
        "Mana may not sustain by Path of Building's numbers: its main skill "
        "costs 120.0 mana a second (energy shield first, with Eldritch Battery) and "
        "gets back 70.0 (regeneration 30.0; energy shield regeneration 40.0; energy shield recharge not counted, as "
        "being hit stops it), so it can keep that up only about 58% of the time")
    # a cost paid in life instead (Lifetap) is checked the same way
    life = {"costPerSecond": 0, "deficit": 80.0,
            "life": {"costPerSecond": 100.0, "regen": 20.0, "leech": 0, "income": 20.0, "deficit": 80.0}}
    assert server._sustain_verdict(life) == (
        "Mana may not sustain by Path of Building's numbers: its main skill "
        "costs 100.0 life a second (paid instead of mana) and gets back 20.0 "
        "(regeneration 20.0), so it can keep that up only about 20% of the time")
    r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash"}, "items": SWORD})
    bare = r["manaSustain"]
    assert bare["costPerSecond"] > 0 and bare["leech"] == 0
    assert bare["flask"] == {"name": "Ultimate Mana Flask", "default": True, "perUse": pytest.approx(372),
                             "chargesPerUse": 10, "chargesPerSecond": 0, "perSecond": 0, "full": pytest.approx(2604)}
    assert bare["income"] == pytest.approx(bare["regen"])
    assert bare["deficit"] == pytest.approx(max(0, bare["costPerSecond"] - bare["income"]))
    # a belt's flask charges a second make the flask pay: 372 a use x 0.6 charges a second / 10 a use
    belt = {"base": "Heavy Belt", "slot": "Belt", "mods": ["Flasks gain 0.6 charges per Second"]}
    charged = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash"}, "items": [*SWORD, belt]})["manaSustain"]
    assert charged["flask"]["perSecond"] == pytest.approx(372 * 0.6 / 10)
    assert charged["income"] == pytest.approx(charged["regen"] + charged["flask"]["perSecond"])
    # the build's own mana flask is the one counted, at 20% quality like the default (a build can't give its
    # items quality): a Lesser Mana Flask gives 50 a use, 60 at 20%
    own = {"base": "Lesser Mana Flask", "slot": "Flask 2"}
    mine = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash"}, "items": [*SWORD, own, belt]})
    assert mine["manaSustain"]["flask"]["name"] == "Lesser Mana Flask" and "default" not in mine["manaSustain"]["flask"]
    assert mine["manaSustain"]["flask"]["perSecond"] == pytest.approx(60 * 0.6 / 10)
    assert "stripped" not in mine["manaSustain"]["flask"]
    # a flask's mods aren't checked against what can roll, so one that isn't unique counts as a normal one of its
    # base: a made-up 5 charges a second (the real best is 0.25), as a mod or an implicit, changes nothing
    for made_up in ({**own, "mods": ["Gains 5 Charges per Second"]}, {**own, "implicits": ["Gains 5 Charges per Second"]}):
        faked = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash"}, "items": [*SWORD, made_up, belt]})
        assert faked["manaSustain"]["flask"]["stripped"] is True
        assert faked["manaSustain"]["flask"]["perSecond"] == pytest.approx(60 * 0.6 / 10)
        assert "counted without its mods" in server._flask_text(faked["manaSustain"]["flask"])
    # Lifetap moves the cost to life: still checked
    tapped = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash", "supports": ["Lifetap"]},
                    "items": SWORD})["manaSustain"]
    assert tapped["costPerSecond"] == 0 and tapped["life"]["costPerSecond"] > 0
    assert tapped["deficit"] == pytest.approx(tapped["life"]["deficit"])
    # mana on hit counts once: Path of Building's leech gain already has it
    ring = {"base": "Iron Ring", "slot": "Ring 1", "mods": ["Gain 15 Mana per Enemy Hit with Attacks"]}
    hit = score({**MASTER_AT_ARMS, "main_skill": {"name": "Charged Slash"}, "items": [*SWORD, ring]})["manaSustain"]
    per_second = r["stats"]["Speed"] * 15
    assert hit["leech"] == pytest.approx(per_second, rel=0.05) and hit["income"] == pytest.approx(
        hit["regen"] + hit["leech"])


def test_a_second_two_handed_weapon_is_equipped_with_giants_blood():
    # A Perforate build: the second Greatsword was refused, as PoB checks Giant's Blood against its last
    # calculation and the items went in before the passives, so dual wield was never tested
    swords = [{"base": "Greatsword", "slot": "Weapon 1"}, {"base": "Greatsword", "slot": "Weapon 2"}]
    r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Perforate"}, "passives": ["Giant's Blood"], "items": swords})
    assert [i["slot"] for i in r["items"]] == ["Weapon 1", "Weapon 2"]
    assert not any("equipped" in w or "cannot go in slot" in w for w in r["warnings"])
    r = score({**MASTER_AT_ARMS, "main_skill": {"name": "Perforate"}, "items": swords})  # without it, still refused
    assert any("cannot go in slot 'Weapon 2'" in w for w in r["warnings"])


def test_a_jewel_is_said_to_be_left_out_not_refused():
    # the build format has no jewel sockets: a jewel isn't a slot the build got wrong, so it's no unfair test
    from exalt_engine import server

    r = score({**MASTER_AT_ARMS, "items": [*SWORD, {"base": "Ruby", "mods": ["+10 to Strength"]}]})
    assert any(w.startswith("jewel '") and "no jewel sockets" in w for w in r["warnings"])
    assert not any("isn't equipped" in x for x in server._unfair_test(server._summarise(r)))
