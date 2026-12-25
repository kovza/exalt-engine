"""Per-second Boss DPS for skills Path of Building shows per use (src/exalt_engine/lua/per_second.lua).

The Lua cases run the module on stand-in PoB tables (skipped when no LuaJIT is available). The data cases
read the bundled PoB's skill data: a skill PoB marks "show average damage" that this list hasn't seen
fails here, so a PoB update that adds one gets looked at before it's scored.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from exalt_engine.pob import LUA_DIR, PobEngine

ENGINE = PobEngine()
LUAJIT = ENGINE.luajit
SKILLS_DIR = ENGINE.pob_dir / "src" / "Data" / "Skills"
REVIEWED = Path(__file__).parent / "fixtures" / "per_use_skill_ids.txt"

needs_lua = pytest.mark.skipif(shutil.which(LUAJIT) is None, reason="LuaJIT not available")
needs_pob = pytest.mark.skipif(not SKILLS_DIR.is_dir(), reason="run scripts/setup_pob.sh first")

PRELUDE = f"""
package.path = {str(LUA_DIR / "?.lua")!r} .. ";" .. package.path
SkillType = {{ Channel = 1 }}
local M = require("per_second")
local function skill(id, extra)
	local s = {{ skillData = {{ showAverage = true }}, activeEffect = {{ grantedEffect = {{ id = id, name = id }} }},
		skillFlags = {{}}, skillTypes = {{}} }}
	for k, v in pairs(extra or {{}}) do s.skillData[k] = v end
	return s
end
local function near(a, b) return math.abs(a - b) <= 1e-9 * math.max(1, math.abs(b)) end
"""


def run_lua(body: str) -> str:
    proc = subprocess.run([LUAJIT, "-e", PRELUDE + body], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


@needs_lua
def test_a_skill_shown_per_second_is_left_alone():
    assert run_lua("""
		local s = skill("ArcPlayer"); s.skillData.showAverage = nil
		print(M.convert({ CombinedDPS = 10 }, s, {}) == nil)
	""") == "true"


@needs_lua
def test_an_attack_converts_at_its_rate_with_damage_over_time_added_once():
    assert run_lua("""
		-- 100 per use at 0.5 a second; 3 impale per use; 40 of bleed a second; cull 1.1, reservation 0.9
		local out = { CombinedDPS = 103, AverageDamage = 100, Speed = 0.5, TotalDPS = 50, ImpaleDPS = 3,
			TotalDotDPS = 40, CullMultiplier = 1.1, ReservationDpsMultiplier = 0.9 }
		local info = M.convert(out, skill("LeapSlamPlayer"), {})
		assert(info.source == "attack time" and near(info.rate, 0.5), "rate")
		assert(near(info.hit, 50) and near(info.impale, 1.5), "hit and impale")
		assert(near(info.converted, (50 + 1.5 + 40) * 1.1 * 0.9), "converted " .. info.converted)
		assert(info.perUse == 103 and info.reason == nil)
		print("ok")
	""") == "ok"


@needs_lua
def test_own_attack_time_needs_the_hook_to_have_used_it():
    assert run_lua("""
		local out = { CombinedDPS = 80, AverageDamage = 80, Speed = 0.5, TotalDPS = 40 }
		local info = M.convert(out, skill("WorldcutterPlayer", { attackTime = 2000 }), {}, 2.0)
		assert(near(info.rate, 0.5) and near(info.converted, 40) and info.ownAttackTime == 2.0)
		local missing = M.convert(out, skill("WorldcutterPlayer"), {})
		assert(missing.converted == nil and missing.reason:find("no attack time"))
		print("ok")
	""") == "ok"


@needs_lua
def test_hits_per_use_beyond_one_are_reported():
    assert run_lua("""
		-- PoB counts 2 hits per use (DpsMultiplier): TotalDPS = 100 x 0.5 x 2
		local info = M.convert({ CombinedDPS = 100, AverageDamage = 100, Speed = 0.5, TotalDPS = 100 },
			skill("LeapSlamPlayer"), {})
		assert(near(info.multiplier, 2) and near(info.converted, 100))
		assert(M.convert({ CombinedDPS = 100, AverageDamage = 100, Speed = 0.5, TotalDPS = 50 },
			skill("LeapSlamPlayer"), {}).multiplier == nil)
		print("ok")
	""") == "ok"


@needs_lua
def test_the_max_hit_warcry_setting_is_never_converted():
    out = run_lua("""
		local s = skill("SunderPlayer")
		s.skillModList = { Flag = function(self, cfg, name) return name == "Condition:WarcryMaxHit" end }
		local info = M.convert({ CombinedDPS = 500, AverageDamage = 500, Speed = 1, TotalDPS = 500 }, s, {})
		print(info.converted == nil, info.reason)
	""")
    assert out.startswith("true\t") and "Max Hit warcry setting" in out


@needs_lua
def test_a_missing_or_broken_rate_is_unverified_never_inf_or_nan():
    assert run_lua("""
		local cases = {
			{ Speed = 0, TotalDPS = 0 }, { Speed = nil, TotalDPS = 5 }, { Speed = 0/0, TotalDPS = 5 },
			{ Speed = math.huge, TotalDPS = 5 }, { Speed = 1, TotalDPS = 0/0 }, { Speed = -1, TotalDPS = 5 },
			{ Speed = 1, TotalDPS = 1/0 },
		}
		for i, out in ipairs(cases) do
			out.CombinedDPS = 7
			local info = M.convert(out, skill("LeapSlamPlayer"), {})
			assert(info.converted == nil and type(info.reason) == "string", "case " .. i)
		end
		-- faster than any real per-use skill: a sign PoB's number means something else
		local fast = M.convert({ CombinedDPS = 7, Speed = M.MAX_RATE + 1, TotalDPS = 7 }, skill("LeapSlamPlayer"), {})
		assert(fast.converted == nil and fast.reason:find("believable"))
		print("ok")
	""") == "ok"


@needs_lua
def test_a_skill_without_a_checked_rate_says_why():
    out = run_lua("""
		local out = { CombinedDPS = 7, Speed = 1, TotalDPS = 7 }
		print(M.convert(out, skill("BladeVortexPlayer"), {}).reason)
		print(M.convert(out, skill("SomeNewSkillPlayer"), {}).reason)
	""").splitlines()
    assert "Channelled" in out[0]
    assert out[1] == "Exalt Engine hasn't checked how often it can be used"


@needs_lua
def test_the_hook_installs_once_and_only_converts_the_players_main_skill():
    assert run_lua("""
		local calls = 0
		local calcs = {}
		calcs.offence = function(env, actor, activeSkill)
			calls = calls + 1
			actor.output = { CombinedDPS = 100, AverageDamage = 100, Speed = 0.5, TotalDPS = 50 }
		end
		M.install(calcs); M.install(calcs)
		local main = skill("LeapSlamPlayer")
		local player = { mainSkill = main }
		local env = { player = player }
		calcs.offence(env, player, main)
		assert(calls == 1, "wrapped twice")
		assert(near(player.output.CombinedDPS, 50) and player.output.ExaltPerUse.perUse == 100)
		-- another skill of the player's, or a minion's, keeps PoB's number
		calcs.offence(env, player, skill("LeapSlamPlayer"))
		assert(player.output.CombinedDPS == 100 and player.output.ExaltPerUse == nil)
		local minion = { mainSkill = main }
		calcs.offence(env, minion, main)
		assert(minion.output.CombinedDPS == 100)
		-- a convert that errors leaves PoB's number
		local broken = skill("LeapSlamPlayer"); broken.skillFlags = 5
		player.mainSkill = broken
		calcs.offence(env, player, broken)
		assert(player.output.CombinedDPS == 100)
		print("ok")
	""") == "ok"


@needs_lua
def test_the_hook_swings_at_the_skills_own_attack_time_and_puts_the_weapon_back():
    assert run_lua("""
		local seen = {}
		local calcs = {}
		calcs.offence = function(env, actor, activeSkill)
			seen[#seen + 1] = actor.weaponData1.AttackRate
			if activeSkill.fail then error("boom") end
			local speed = actor.weaponData1.AttackRate * 1.1  -- 10% attack speed
			actor.output = { CombinedDPS = 90, AverageDamage = 90, Speed = speed, TotalDPS = 90 * speed }
		end
		M.install(calcs)
		local main = skill("WorldcutterPlayer", { attackTime = 2500 })
		local player = { mainSkill = main, weaponData1 = { AttackRate = 1.3 } }
		local env = { player = player }
		calcs.offence(env, player, main)
		assert(near(seen[1], 0.4) and player.weaponData1.AttackRate == 1.3, "swung at 1 / 2.5 s, then put back")
		local info = player.output.ExaltPerUse
		assert(near(info.rate, 0.44) and info.ownAttackTime == 2.5 and near(player.output.CombinedDPS, 90 * 0.44))
		-- another skill of the player's swings at the weapon's rate
		calcs.offence(env, player, skill("WorldcutterPlayer", { attackTime = 2500 }))
		assert(seen[2] == 1.3)
		-- an error inside PoB still puts the weapon back, and is passed on
		main.fail = true
		local ok, err = pcall(calcs.offence, env, player, main)
		assert(not ok and tostring(err):find("boom") and player.weaponData1.AttackRate == 1.3)
		print("ok")
	""") == "ok"


CHANNEL = """
	-- 0.2 s a stage, 10 stages, 0.6 s of release: 2.6 s a use, 100 damage a use and 40 of burning a second
	local function channelled(extra)
		local s = skill("FlameblastPlayer", { channelTimeMultiplier = 10, hitTimeMultiplier = 10, minChannelTime = 0.49 })
		for k, v in pairs(extra or {}) do s.skillData[k] = v end
		return s
	end
	local function out(hitTime, extra)
		local o = { CombinedDPS = 100, AverageDamage = 100, Speed = 5, Time = 0.2, HitTime = hitTime,
			HitSpeed = 1 / hitTime, TotalDPS = 100 / hitTime, TotalDotDPS = 40 }
		for k, v in pairs(extra or {}) do o[k] = v end
		return o
	end
"""


@needs_lua
def test_a_full_channel_counts_its_release_or_is_unverified():
    assert run_lua(CHANNEL + """
		local info = M.convert(out(2.6), channelled(), {})
		assert(info.reason == nil and near(info.rate, 1 / 2.6) and near(info.converted, 100 / 2.6 + 40))
		local full = info.fullChannel
		assert(full.stages == 10 and full.release == 0.6 and near(full.channelTime, 2))
		-- Path of Building's own timing (no release) gives a higher number, so it's never used instead
		local own = M.convert(out(2), channelled(), {})
		assert(own.converted == nil and own.reason:find("release"))
		-- another hit rate than its hit time's (a cooldown), a totem's, or a Channel that isn't full
		assert(M.convert(out(2.6, { HitSpeed = 1 }), channelled(), {}).converted == nil)
		-- (where Path of Building keeps a skill's flags)
		local totem = channelled(); totem.activeEffect.statSet = { skillFlags = { totem = true } }
		assert(M.convert(out(2.6), totem, {}).reason:find("Channel it yourself"))
		-- with a cooldown Path of Building shows it per second, at the cooldown for every stage
		local cooled = channelled(); cooled.skillData.showAverage = nil
		local slow = M.convert(out(100.6, { Cooldown = 10 }), cooled, {})
		assert(slow.converted == nil and slow.mistimed and slow.reason:find("cooldown"))
		local short = channelled({ channelTimeMultiplier = 1 })
		assert(M.convert(out(1.09), short, {}).reason:find("full Channel"))
		-- (one stage is only scored to show beside the full channel: the minimum channel time applies)
		M.comparing = true
		assert(near(M.convert(out(1.09), short, {}).rate, 1 / 1.09))
		print("ok")
	""") == "ok"


@needs_lua
def test_the_hook_puts_the_release_into_path_of_buildings_hit_time():
    assert run_lua("""
		local calcs = {}
		-- PoB's own steps: the skill's function sets the stages, then hit time = time x stages, at least the minimum
		calcs.offence = function(env, actor, activeSkill)
			assert(actor.breakdown == nil, "the breakdown would write the stages out")
			activeSkill.activeEffect.grantedEffect.preDamageFunc(activeSkill, {})
			if activeSkill.fail then error("boom") end
			local data = activeSkill.skillData
			local hitTime = math.max(0.2 * data.hitTimeMultiplier, data.minChannelTime)
			actor.output = { CombinedDPS = 100, AverageDamage = 100, Speed = 5, Time = 0.2, HitTime = hitTime,
				HitSpeed = 1 / hitTime, TotalDPS = 100 / hitTime }
		end
		M.install(calcs)
		local main = skill("FlameblastPlayer", { minChannelTime = 0.49 })
		local function stages(activeSkill)
			activeSkill.skillData.channelTimeMultiplier, activeSkill.skillData.hitTimeMultiplier = 10, 10
		end
		local effect = main.activeEffect.grantedEffect
		effect.preDamageFunc = stages
		local breakdown = {}
		local player = { mainSkill = main, breakdown = breakdown }
		calcs.offence({ player = player }, player, main)
		assert(near(player.output.HitTime, 2.6) and near(player.output.CombinedDPS, 100 / 2.6))
		-- everything is put back, after an error too
		local function back()
			return effect.preDamageFunc == stages and main.skillData.hitTimeMultiplier == 10 and player.breakdown == breakdown
		end
		assert(back())
		main.fail = true
		assert(not pcall(calcs.offence, { player = player }, player, main) and back())
		print("ok")
	""") == "ok"


@needs_lua
def test_what_grows_while_channelling_gets_the_channels_own_time():
    # Burgeon's damage grows with PoB's "Channeling for # seconds", which nobody sets: a full channel counted none
    assert run_lua("""
		local calcs, seen = {}, nil
		local setting = 0
		local main = skill("FlameblastPlayer", { minChannelTime = 0.49 })
		main.activeEffect.grantedEffect.preDamageFunc = function(activeSkill)
			activeSkill.skillData.channelTimeMultiplier, activeSkill.skillData.hitTimeMultiplier = 10, 10
		end
		main.skillModList = { Sum = function(_, _, _, name) return name == "Multiplier:ChannellingTime" and setting or 0 end,
			Flag = function() end }
		local modDB = { multipliers = {} }
		local perStage, early = 0.2, false
		calcs.offence = function(env, actor, activeSkill)
			actor.output = {}
			if early then assert(modDB.multipliers.ChannellingTime == nil, "read before the channel's time is known") end
			activeSkill.activeEffect.grantedEffect.preDamageFunc(activeSkill, {})
			if activeSkill.fail then error("boom") end
			local hitTime = math.max(perStage * activeSkill.skillData.hitTimeMultiplier, 0.49)
			actor.output.HitTime = hitTime
			seen = (modDB.multipliers.ChannellingTime or 0) + setting -- (as PoB adds the setting to it)
			assert(modDB.multipliers.SomethingElse == nil)
			actor.output = { CombinedDPS = 100, AverageDamage = 100, Speed = 5, Time = perStage, HitTime = hitTime,
				HitSpeed = 1 / hitTime, TotalDPS = 100 / hitTime }
		end
		M.install(calcs)
		local player = { mainSkill = main, modDB = modDB }
		local function run() calcs.offence({ player = player }, player, main) return player.output.ExaltPerUse.fullChannel end
		-- 10 stages of 0.2 s, without the 0.6 s release; the setting is replaced, not added to
		local full = run()
		assert(near(seen, 2) and full.countedSeconds == 2 and full.settingSeconds == 0)
		setting = 4
		full = run()
		assert(near(seen, 2) and full.countedSeconds == 2 and full.settingSeconds == 4)
		-- it follows the cast speed of the calculation it's in, and PoB counts whole seconds
		perStage = 0.17
		full = run()
		assert(near(seen, 1.7) and full.countedSeconds == 1)
		early = true
		run()
		-- Path of Building's own number keeps the build's own setting
		M.ownChannelTime, early = true, false
		assert(run().countedSeconds == nil and seen == 4)
		M.ownChannelTime = nil
		-- nothing is left behind, after an error too
		main.fail = true
		assert(not pcall(run) and getmetatable(modDB.multipliers) == nil and next(modDB.multipliers) == nil)
		print("ok")
	""") == "ok"


@needs_lua
def test_builds_are_set_to_full_channels_and_their_own_stages_kept():
    assert run_lua("""
		local function gem(id, stages) return { gemData = { grantedEffect = { id = id } }, skillStageCount = stages } end
		local flame, set, other = gem("FlameblastPlayer"), gem("FlameblastPlayer", 4), gem("SparkPlayer")
		local build = { skillsTab = { socketGroupList = { { gemList = { flame, other } }, { gemList = { set } } } } }
		assert(M.useFullChannels(build) == true and M.useFullChannels(build) == false)
		assert(flame.skillStageCount == 10 and flame.skillStageCountCalcs == 10 and set.skillStageCount == 10)
		assert(other.skillStageCount == nil and M.ownStages(flame) == 1 and M.ownStages(set) == 4)
		print("ok")
	""") == "ok"


@needs_pob
def test_flameblasts_game_data_is_what_the_full_channel_assumes():
    # a Path of Building update that changes any of these needs the full channel (and the mana cost) looked at again
    text = (SKILLS_DIR / "act_int.lua").read_text(encoding="utf-8")
    block = text[text.index('skills["FlameblastPlayer"]'):]
    block = block[:block.index("\n}\n")]
    assert '{ "flameblast_maximum_stages", 10 }' in block
    assert '{ "channel_skill_end_animation_duration_override_ms", 600 }' in block
    assert '"cast_speed_modifiers_apply_to_over_time_cost"' in block
    assert "skillData.hitTimeMultiplier = activeSkill.skillData.channelTimeMultiplier" in block


def _module_ids(name: str) -> set[str]:
    text = (LUA_DIR / "per_second.lua").read_text(encoding="utf-8")
    block = text[text.index(f"M.{name} = {{"):]
    block = block[: block.index("\n}")]
    return set(re.findall(r"^\s*\[?\"?(\w+)\"?\]?\s*=", block, re.M))


def _per_use_ids_in_pob() -> set[str]:
    ids = set()
    for path in SKILLS_DIR.glob("*.lua"):
        current = None
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r'^skills\["(\w+)"\]\s*=', line)
            if m:
                current = m.group(1)
            elif current and "base_skill_show_average_damage_instead_of_dps" in line:
                ids.add(current)
    return ids


def _all_ids_in_pob() -> set[str]:
    ids = set()
    for path in SKILLS_DIR.glob("*.lua"):
        ids.update(re.findall(r'^skills\["(\w+)"\]\s*=', path.read_text(encoding="utf-8"), re.M))
    return ids


@needs_pob
def test_every_per_use_skill_in_path_of_building_has_been_reviewed():
    reviewed = {line.strip() for line in REVIEWED.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")}
    found = _per_use_ids_in_pob()
    assert found, "the PoB skill data changed shape: this test reads nothing"
    new = sorted(found - reviewed)
    assert not new, (f"Path of Building now shows these skills per use: {new}. Check each one's use rate, add it to "
                     "RATES or NO_RATE in per_second.lua if it needs to be, then add it to " + REVIEWED.name)


@needs_pob
def test_the_rate_tables_name_real_skills():
    rates, no_rate = _module_ids("RATES"), _module_ids("NO_RATE")
    assert rates and no_rate and not rates & no_rate
    missing = sorted((rates | no_rate) - _all_ids_in_pob())
    assert not missing, f"per_second.lua names skills Path of Building doesn't have: {missing}"
