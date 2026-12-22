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
		print(M.convert(out, skill("FlameblastPlayer"), {}).reason)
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
