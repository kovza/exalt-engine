"""Buffs a build has only some of the time are left out of Boss DPS (src/exalt_engine/lua/conditional_buffs.lua)."""

import copy
import shutil
import subprocess

import pytest

from exalt_engine import server, tuning
from exalt_engine.build_format import CandidateBuild
from exalt_engine.pob import LUA_DIR, PobEngine

engine = PobEngine()
needs_pob = pytest.mark.skipif(not engine.pob_dir.is_dir() or shutil.which(engine.luajit) is None,
                               reason="run scripts/setup_pob.sh first")
needs_lua = pytest.mark.skipif(shutil.which(engine.luajit) is None, reason="LuaJIT not available")
GEMS = ["Freezing Mark", "Voltaic Mark", "Mana Tempest"]


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def build(*gems, skill="Spark"):
    return {"class": "Sorceress", "ascendancy": "Stormweaver", "level": 90, "main_skill": {"name": skill},
            "items": [{"base": "Withered Wand", "slot": "Weapon 1"}], "other_skills": [{"gems": [g]} for g in gems]}


def score(data):
    return engine.score(CandidateBuild.model_validate(data).to_driver())


def notes_of(result):
    return [w for w in server._summarise(result)["warnings"] if w.startswith(server._LEFT_OUT_NOTES)]


@needs_pob
@pytest.mark.parametrize("gem", GEMS)
def test_the_buff_isnt_in_boss_dps_and_the_result_says_what_it_would_add(gem):
    without, given = score(build()), score(build(gem))
    dps = without["stats"]["CombinedDPS"]
    assert given["stats"]["CombinedDPS"] == dps > 0
    assert given["stats"]["TotalDPS"] == without["stats"]["TotalDPS"]
    assert "conditionalBuffs" not in without and notes_of(without) == []
    buff, = given["conditionalBuffs"]
    assert buff["name"] == gem and not buff.get("counted") and buff["with"] > dps * 1.05
    note, = notes_of(given)
    assert "isn't in Boss DPS" in note and f"up to about {buff['with']:,.0f} (+" in note
    assert server._assumptions([], None, None, [note]) == [note]  # the result and the card show it
    assert "unverified" not in given


@needs_pob
def test_each_has_its_own_figure_and_none_stays_counted():
    alone = {gem: score(build(gem))["conditionalBuffs"][0]["with"] for gem in GEMS}
    given = score(build(*GEMS))
    assert given["stats"]["CombinedDPS"] == score(build())["stats"]["CombinedDPS"]
    assert {b["name"]: b["with"] for b in given["conditionalBuffs"]} == pytest.approx(alone, rel=1e-6)


@needs_pob
def test_a_pasted_code_and_its_retune_leave_it_out_too():
    given = score(build("Freezing Mark"))
    pasted = engine.score_xml(given["xml"])
    assert pasted["stats"]["CombinedDPS"] == given["stats"]["CombinedDPS"]
    assert pasted["conditionalBuffs"] == given["conditionalBuffs"] and len(notes_of(pasted)) == 1
    assert "Freezing Mark" in given["xml"]  # the gem stays in the code


@needs_pob
def test_a_mark_that_adds_nothing_gets_no_note():
    given = score(build("Mana Tempest", skill="Leap Slam") | {
        "class": "Warrior", "ascendancy": "Titan", "items": [{"base": "Forge Maul", "slot": "Weapon 1"}]})
    assert given["conditionalBuffs"][0]["name"] == "Mana Tempest" and notes_of(given) == []


@pytest.mark.slow
@needs_pob
def test_the_optimizer_ranks_the_same_number():
    result = engine.optimize(CandidateBuild.model_validate(build(*GEMS)).to_driver(),
                             {"top_n": 1, "max_evaluations": 400})
    best = result["variants"][0]
    assert best["objective"] == pytest.approx(best["result"]["stats"]["CombinedDPS"], rel=1e-3)
    assert {b["name"] for b in best["result"]["conditionalBuffs"]} == set(GEMS)


def test_the_notes_are_never_a_score():
    raw = {"stats": {"CombinedDPS": 1000.0}, "mainSkill": "Ice Shot",
           "conditionalBuffs": [{"name": "Freezing Mark", "with": 1199.0}, {"name": "Voltaic Mark", "with": 1000.1},
                                {"name": "Mana Tempest"}, {"name": "Another"}, None]}
    summary = server._summarise(copy.deepcopy(raw))
    assert summary["stats"]["combined_dps"] == 1000.0 and "unverified" not in summary
    notes = [w for w in summary["warnings"] if w.startswith(server._LEFT_OUT_NOTES)]
    assert len(notes) == 2 and "about 1,199 (+20%)" in notes[0] and "Frozen" in notes[0]
    assert notes[1].startswith("Mana Tempest: ") and "up to about" not in notes[1]  # still said without the figure
    minion = {**raw, "minionDamage": {"kind": "companion", "name": "X"}}
    assert not any(w.startswith(server._LEFT_OUT_NOTES) for w in server._summarise(minion)["warnings"])


def test_a_buff_that_wasnt_found_makes_the_number_unverified():
    summary = server._summarise({"stats": {"CombinedDPS": 100.0}, "mainSkill": "Ice Shot",
                                 "conditionalBuffs": [{"name": "Freezing Mark", "counted": True}]})
    assert "may count the extra damage of Freezing Mark all the time" in summary["unverified"]
    assert tuning.other_reason(summary["unverified"])  # not a mana reason


@needs_pob
def test_path_of_building_still_names_these_buffs_the_same():
    # a rename would leave the buff counted (and every such build unverified)
    assert all(not b.get("counted") for b in score(build(*GEMS))["conditionalBuffs"])


@needs_lua
def test_a_renamed_stat_is_left_alone_and_said():
    body = """
        package.path = %r .. ";" .. package.path
        local M = require("conditional_buffs")
        local stat = M.BUFFS.FreezingMarkPlayer.stat
        local map = { "the buff" }
        local skills = {
            FreezingMarkPlayer = { statSets = { { statMap = { [stat] = map }, constantStats = { { stat, 30 } } } } },
            VoltaicMarkPlayer = { statSets = { { statMap = {}, constantStats = { { "renamed", 30 } } } } },
        }
        M.install(skills)
        M.install(skills)
        local set = skills.FreezingMarkPlayer.statSets[1]
        assert(#set.statMap[stat] == 0, "left out")
        M.count("FreezingMarkPlayer", true)
        assert(set.statMap[stat] == map, "counted")
        M.count("FreezingMarkPlayer", false)
        assert(#set.statMap[stat] == 0, "left out again")
        local function skill(id) return { activeEffect = { grantedEffect = { id = id, name = id } } } end
        local found = M.describe({ player = { activeSkillList = { skill("VoltaicMarkPlayer"), skill("Other"),
            skill("FreezingMarkPlayer"), skill("FreezingMarkPlayer") } } })
        assert(#found == 2 and found[1].id == "FreezingMarkPlayer" and not found[1].counted and found[2].counted)
        assert(M.describe(nil) == nil)
        print("ok")
    """ % str(LUA_DIR / "?.lua")
    proc = subprocess.run([engine.luajit, "-e", body], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"
