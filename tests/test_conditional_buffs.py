"""Buffs a build has only some of the time are left out of Boss DPS (src/exalt_engine/lua/conditional_buffs.lua)."""

import copy
import re
import shutil
import subprocess

import pytest

from exalt_engine import pob, server, tuning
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
    assert "all the time" not in (server._summarise(given).get("unverified") or "")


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
           "conditionalBuffs": [{"id": "FreezingMarkPlayer", "with": 1199.0}, {"id": "VoltaicMarkPlayer", "with": 1000.1},
                                {"id": "ManaTempestPlayer"}, {"id": "Another"}, None]}
    summary = server._summarise(copy.deepcopy(raw))
    assert summary["stats"]["combined_dps"] == 1000.0 and "unverified" not in summary
    notes = [w for w in summary["warnings"] if w.startswith(server._LEFT_OUT_NOTES)]
    assert len(notes) == 2 and "about 1,199 (+20%)" in notes[0] and "Frozen" in notes[0]
    assert notes[1].startswith("Mana Tempest: ") and "up to about" not in notes[1]  # still said without the figure
    minion = {**raw, "minionDamage": {"kind": "companion", "name": "X"}}
    assert not any(w.startswith(server._LEFT_OUT_NOTES) for w in server._summarise(minion)["warnings"])


def test_a_build_that_cant_be_played_doesnt_show_its_damage_through_a_note():
    raw = {"level": 90, "mainSkill": "Ice Shot", "stats": {"CombinedDPS": 1000.0},
           "passivePointsUsed": 200, "passivePointsAvailable": 100,
           "conditionalBuffs": [{"id": "FreezingMarkPlayer", "with": 1199.0}],
           "barrage": {"multiplier": 1.9, "empowered": 1900.0, "repeats": 2}}
    shown = server._summarise(copy.deepcopy(raw))
    assert "1,199" in str(shown["warnings"]) and "1,900" in str(shown["warnings"])
    hidden = server._no_damage_if_unplayable(shown)
    assert "combined_dps" not in hidden["stats"]
    notes = [w for w in hidden["warnings"] if w.startswith((*server._LEFT_OUT_NOTES, server._BARRAGE_NOTE))]
    assert len(notes) == 2 and notes[0].startswith("Barrage") and notes[1].endswith("counts it all the time")
    assert not re.search(r"1,199|1,900|20%", str(hidden))
    assert server._notes_without_damage(None) == []


def test_a_broken_attempt_in_a_run_hides_it_too():
    summary = server._summarise({"level": 90, "mainSkill": "Spark", "stats": {"CombinedDPS": 1000.0},
                                 "passivePointsUsed": 200, "passivePointsAvailable": 100,
                                 "conditionalBuffs": [{"id": "ManaTempestPlayer", "with": 1510.0}]})
    attempt = server._attempt({"build": CandidateBuild.model_validate(build("Mana Tempest")), "summary": summary, "score": 1000.0,
                               "pob_code": "", "changes": [], "conditions": [], "runners_up": []})
    assert attempt.broken and attempt.score == 0
    note, = [w for w in attempt.warnings if w.startswith("Mana Tempest: ")]
    assert "up to about" not in note and "1,510" not in str(attempt)


def test_a_long_reply_keeps_the_note():
    # (a reply shows 15 warnings: without the note, a mark that adds nothing has no reason)
    for note in ("Freezing Mark: x", "Mana Battery: x", server._BARRAGE_NOTE + "x"):
        assert note in server._shown_warnings([f"note {i}" for i in range(20)] + [note])


@needs_pob
def test_a_failure_while_working_out_the_figure_leaves_nothing_counted(monkeypatch, tmp_path):
    lua = tmp_path / "lua"
    shutil.copytree(LUA_DIR, lua)
    text = (lua / "driver.lua").read_text(encoding="utf-8")
    line = "buff.with = num("
    assert text.count(line) == 1
    (lua / "driver.lua").write_text(text.replace(line, 'error("broken") ' + line), encoding="utf-8")
    monkeypatch.setattr(pob, "LUA_DIR", lua)
    broken = PobEngine()
    try:
        data = CandidateBuild.model_validate(build("Voltaic Mark")).to_driver()
        first = broken.score(data)
        assert "with" not in first["conditionalBuffs"][0] and len(notes_of(first)) == 1
        assert broken.score(data)["stats"] == first["stats"] == score(build("Voltaic Mark"))["stats"]
    finally:
        broken.close()


def test_a_buff_that_wasnt_found_makes_the_number_unverified():
    summary = server._summarise({"stats": {"CombinedDPS": 100.0}, "mainSkill": "Ice Shot",
                                 "conditionalBuffs": [{"id": "FreezingMarkPlayer", "counted": True}]})
    assert "may count the extra damage of Freezing Mark all the time" in summary["unverified"]
    assert tuning.other_reason(summary["unverified"])  # not a mana reason


@needs_pob
def test_path_of_building_still_names_these_buffs_the_same():
    # a rename would leave the buff counted (and every such build unverified)
    assert all(not b.get("counted") for b in score(build(*GEMS))["conditionalBuffs"])


@needs_pob
def test_no_other_skill_gives_one_of_these_buffs():
    # one a Path of Building update adds would be counted with no note
    ours = dict(re.findall(r'(\w+) = \{ stat = "([^"]+)"', (LUA_DIR / "conditional_buffs.lua").read_text(encoding="utf-8")))
    assert ours.keys() == server._LEFT_OUT_BUFFS.keys() and len(ours) == 4
    found = {}
    for path in (engine.pob_dir / "src" / "Data" / "Skills").glob("*.lua"):
        skill = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if m := re.match(r'skills\["(\w+)"\]', line):
                skill = m[1]
            for stat in set(ours.values()):
                if f'"{stat}"' in line:
                    found[skill] = stat
    assert found == ours


@needs_pob
@pytest.mark.parametrize("skill,figure", [("Mana Tempest", "would be up to about "), ("Mana Battery", "would be about ")])
def test_an_item_that_grants_the_skill_leaves_it_out_too(skill, figure):
    # (a build can have Mana Battery only from an item)
    def with_ring(*mods):
        data = build()
        return score({**data, "items": [*data["items"], {"base": "Iron Ring", "slot": "Ring 1", "mods": list(mods)}]})

    without, granted = with_ring(), with_ring(f"Grants Skill: Level 20 {skill}")
    assert granted["stats"]["CombinedDPS"] == without["stats"]["CombinedDPS"]
    note, = notes_of(granted)
    assert note.startswith(f"{skill}: ") and f"{figure}{granted['conditionalBuffs'][0]['with']:,.0f} (+" in note
    assert figure not in server._notes_without_damage([note])[0]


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
