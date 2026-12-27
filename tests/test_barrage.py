"""Barrage's repeats are left out of Boss DPS (src/exalt_engine/lua/barrage.lua): it empowers only the next attack."""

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


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def build(skill="Ice Shot", base="Warmonger Bow", gem=True, **extra):
    return {"class": "Ranger", "ascendancy": "Deadeye", "level": 90, "main_skill": {"name": skill},
            "items": [{"base": base, "mods": ["Adds 20 to 40 Physical Damage"], "slot": "Weapon 1"}],
            "other_skills": [{"gems": ["Barrage"]}] if gem else [], **extra}


def score(data):
    return engine.score(CandidateBuild.model_validate(data).to_driver())


@needs_pob
@pytest.mark.parametrize(("skill", "base"), [("Ice Shot", "Warmonger Bow"), ("Snipe", "Warmonger Bow"),
                                             ("Lightning Spear", "Hardwood Spear")])
def test_barrage_adds_nothing_to_boss_dps_and_the_result_says_so(skill, base):
    without, given = score(build(skill, base, gem=False)), score(build(skill, base))
    assert given["stats"]["CombinedDPS"] == without["stats"]["CombinedDPS"] > 0
    assert given["stats"]["TotalDPS"] == without["stats"]["TotalDPS"]
    assert "barrage" not in without
    assert given["barrage"]["repeats"] == 2 and given["barrage"]["multiplier"] == pytest.approx(2)  # 2 at 50% less
    notes = [w for w in server._summarise(given)["warnings"] if w.startswith("Barrage: ")]
    assert len(notes) == 1 and "aren't in Boss DPS" in notes[0] and "about 2 times a normal one in all" in notes[0]
    assert server._assumptions([], None, None, notes) == notes  # the result and the card show it
    assert not any(w.startswith("Barrage: ") for w in server._summarise(without)["warnings"])


@needs_pob
def test_frenzy_charges_in_the_settings_dont_bring_the_repeats_back():
    charges = {"config": {"useFrenzyCharges": True}}
    without, given = score(build(gem=False, **charges)), score(build(**charges))
    assert given["stats"]["CombinedDPS"] == without["stats"]["CombinedDPS"]
    assert given["barrage"]["repeats"] == 5  # said beside it: 3 charges, one more repeat each
    plain = given["stats"]["TotalDPS"] / given["stats"]["Speed"]
    assert given["barrage"]["empowered"] == pytest.approx(plain * 3.5, rel=0.01)  # stats are rounded


@needs_pob
def test_an_attack_barrage_cant_empower_gets_no_note():
    assert "barrage" not in score(build("Rain of Arrows"))


@pytest.mark.slow
@needs_pob
def test_the_optimizer_ranks_the_same_number():
    result = engine.optimize(CandidateBuild.model_validate(build()).to_driver(), {"top_n": 1, "max_evaluations": 400})
    best = result["variants"][0]
    assert best["result"]["barrage"]["repeats"] == 2
    assert best["objective"] == pytest.approx(best["result"]["stats"]["CombinedDPS"], rel=1e-3)


def test_the_note_is_never_a_score():
    raw = {"stats": {"CombinedDPS": 100.0}, "mainSkill": "Ice Shot",
           "barrage": {"repeats": 2, "multiplier": 2.1, "empowered": 188_768.4}}
    summary = server._summarise(copy.deepcopy(raw))
    assert summary["stats"]["combined_dps"] == 100.0 and "unverified" not in summary
    note = next(w for w in summary["warnings"] if w.startswith("Barrage: "))
    assert "about 2.1 times a normal one in all (about 188,768), with 2 weaker repeats" in note
    longest = server._barrage_note({"repeats": 12, "multiplier": 12.75, "empowered": 123_456_789.0})
    assert len(longest) <= 400  # the card would cut it
    assert server._barrage_note({"repeats": 2}).startswith("Barrage: ")  # still said without the figures


def test_a_bonus_that_wasnt_found_makes_the_number_unverified():
    summary = server._summarise({"stats": {"CombinedDPS": 100.0}, "mainSkill": "Ice Shot", "barrage": {"counted": True}})
    assert "may count Barrage's repeats on every attack" in summary["unverified"]
    assert not any(w.startswith("Barrage: ") for w in summary["warnings"])
    assert tuning.other_reason(summary["unverified"])  # not a mana reason


STAND_IN = """
package.path = %r .. ";" .. package.path
SkillType = { Barrageable = 7 }
calcLib = { mod = function(mods, cfg, name) return mods.damage end }
local M = require("barrage")
local class = {}
class.__index = class
function class:Sum(kind, cfg, name) return name == "BarrageRepeats" and self.repeats or 0 end
function class:Flag(cfg, name) return self.flags and self.flags[name] end
function class:NewMod(name, kind, value, source) self[#self + 1] = name .. "/" .. tostring(source) end
local function skill(repeats, flags)
	return { skillTypes = { [7] = true },
		skillModList = setmetatable({ repeats = repeats, damage = 0.5, flags = flags }, class) }
end
"""


def run_lua(body):
    proc = subprocess.run([engine.luajit, "-e", STAND_IN % str(LUA_DIR / "?.lua") + body], capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


@needs_lua
def test_only_barrages_own_bonus_is_dropped_and_path_of_buildings_function_goes_back():
    assert run_lua("""
		local s = skill(2)
		local state = M.before(s)
		s.skillModList:NewMod("DPS", "MORE", 100, "Barrage Repeats")
		s.skillModList:NewMod("DPS", "MORE", 20, "Something else")
		s.skillModList:NewMod("Speed", "MORE", 20, "Barrage Repeats")
		M.after(state)
		assert(table.concat(s.skillModList, ",") == "DPS/Something else,Speed/Barrage Repeats", "kept")
		assert(rawget(s.skillModList, "NewMod") == nil, "put back")
		local said = M.describe(state, 10)
		assert(said.repeats == 2 and said.multiplier == 2 and said.empowered == 20)
		print("ok")
	""") == "ok"


@needs_lua
def test_the_hook_puts_everything_back_when_path_of_building_fails():
    assert run_lua("""
		local s, fail = skill(2), true
		local calcs = { offence = function(env, actor, activeSkill)
			activeSkill.skillModList:NewMod("DPS", "MORE", 100, "Barrage Repeats")
			if fail then error("PoB failed", 0) end
			actor.output.TotalDPS, actor.output.Speed, actor.output.CombinedDPS = 30, 2, 30
		end }
		s.skillData, s.activeEffect, s.skillFlags = {}, { grantedEffect = { id = "IceShotPlayer" } }, {}
		require("per_second").install(calcs)
		local player = { mainSkill = s, output = {} }
		local ok, why = pcall(calcs.offence, { player = player }, player, s)
		assert(not ok and why == "PoB failed" and rawget(s.skillModList, "NewMod") == nil, tostring(why))
		fail = false
		calcs.offence({ player = player }, player, s)
		assert(#s.skillModList == 0 and rawget(s.skillModList, "NewMod") == nil, "dropped both times")
		assert(player.output.CombinedDPS == 30 and player.output.ExaltBarrage.empowered == 30)
		print("ok")
	""") == "ok"


@needs_lua
def test_a_crossbows_own_barrage_keeps_its_bolts():
    # Path of Building names the bonus for bolts fired one by one the same way; there are no Barrage repeats then
    assert run_lua("""
		local s = skill(0)
		local state = M.before(s)
		s.skillModList:NewMod("DPS", "MORE", 300, "Barrage Repeats")
		M.after(state)
		assert(#s.skillModList == 1 and M.describe(state, 10) == nil)
		print("ok")
	""") == "ok"


@needs_lua
def test_repeats_that_were_expected_but_not_found_are_reported():
    assert run_lua("""
		local s = skill(2)
		local state = M.before(s)
		s.skillModList:NewMod("DPS", "MORE", 100, "Barrage (averaged)")
		M.after(state)
		assert(M.describe(state, 10).counted == true)
		local one = skill(2, { OneShotProj = true }) -- Path of Building doesn't apply it here
		local other = M.before(one)
		M.after(other)
		assert(M.describe(other, 10) == nil)
		print("ok")
	""") == "ok"
