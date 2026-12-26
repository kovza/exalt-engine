-- Skills used by a totem: the main skill of a build when a totem uses it instead of the player.
--
-- A totem gem can hold another skill (Ancestral Warrior Totem, Spell Totem, Mortar Cannon), or be one gem with a
-- part that places the totem and a part that hits (Shockwave Totem, the ballistae). Path of Building scores what one
-- totem does, but leaves out or mixes up some of the rest. This module puts right:
--   * the wait between an Ancestral Warrior Totem's attacks. The gem says "Conjures a spirit warrior every 150% of
--     socketed Attack time"; Path of Building has that number and uses it nowhere;
--   * the "50% less cost" Mortar Cannon gives the grenade it holds, which Path of Building doesn't count;
--   * how many totems are counted. Path of Building counts bonuses per totem for as many as are allowed, hits for one,
--     and bleeding and poison for none with Ancestral Warrior Totem. Here it is one everywhere;
--   * the mana. "The costs of skills used by Totems now must be spent by the player each time they are used" (patch
--     1.0.0 notes); Path of Building charges it once for every totem it could place, nonstop;
--   * the mana Font of Mana gives back (Path of Building counts no leech from it).
-- It also works out how many totems the build's Spirit and mana could keep up, to say beside the number (never in it).

local M = {}

M.SOURCE = "Exalt Engine"

-- The gems that hold another skill: the support each puts on the skill it holds, by granted effect id.
M.HOLDERS = {
	AncestralWarriorTotemPlayer = "SupportAncestralWarriorTotemPlayer",
	SummonMetaTotemSpellTotemPlayer = "SupportMetaTotemSpellTotemPlayer",
	MetaMortarCannonPlayer = "SupportMortarCannonPlayer",
}

local FONT_STAT = "allies_in_font_of_mana_radius_leech_%_of_my_physical_damage_as_mana"

local function finite(v)
	return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge and v or nil
end

-- Whether a totem uses this skill (or it is one), as Path of Building has it. The skill's flags are with its stat set;
-- which of the two has them depends on the calculation.
function M.isTotem(skill)
	local effect = skill and skill.activeEffect
	for _, set in ipairs({ effect and effect.statSet or false, effect and effect.statSetCalcs or false }) do
		if set and set.skillFlags then
			return set.skillFlags.totem and true or false
		end
	end
	return false
end

-- A stat of a granted effect that is the same at every level.
local function constantStat(effect, name)
	for _, set in ipairs(effect and effect.statSets or {}) do
		for _, stat in ipairs(set.constantStats or {}) do
			if stat[1] == name and finite(stat[2]) then
				return stat[2]
			end
		end
	end
	return nil
end

-- The totem's own skill (the part that places it), for a main skill a totem uses, and whether it's another gem.
function M.placing(env)
	local skill = env and env.player and env.player.mainSkill
	if not M.isTotem(skill) then
		return nil
	end
	if skill.skillTypes and skill.skillTypes[SkillType.SummonsTotem] then
		return skill, false
	end
	local supports = {}
	for _, effect in ipairs(skill.effectList or {}) do
		supports[effect.grantedEffect and effect.grantedEffect.id or ""] = true
	end
	local mine = skill.activeEffect.srcInstance
	for _, other in ipairs(env.player.activeSkillList or {}) do
		local effect = other.activeEffect
		if other.socketGroup == skill.socketGroup and other ~= skill and effect and other.skillTypes
			and other.skillTypes[SkillType.SummonsTotem] then
			local holds = M.HOLDERS[effect.grantedEffect.id]
			if holds and supports[holds] then
				return other, true
			elseif not holds and effect.srcInstance == mine then
				return other, false
			end
		end
	end
	return nil
end

-- Before Path of Building works out the main skill's damage: what it leaves out of a held skill's rate and cost.
function M.beforeOffence(env, skill)
	local mods = skill and skill.skillModList
	if not (mods and M.isTotem(skill)) then
		return
	end
	local placing, held = M.placing(env)
	if not held then
		return
	end
	local idle = constantStat(placing.activeEffect.grantedEffect, "ancestral_warrior_totem_total_use_time_%_as_idle_after_animation")
	if idle then
		mods:ReplaceMod("SkillAttackTime", "MORE", idle, M.SOURCE)
	end
	for _, effect in ipairs(skill.effectList or {}) do
		local less = constantStat(effect.grantedEffect, "meta_totem_support_mana_cost_+%_final")
		if less then
			mods:ReplaceMod("Cost", "MORE", less, M.SOURCE)
		end
	end
end

-- Before a calculation: one totem, whatever the build's own "# of Summoned Totems" is.
function M.beforePerform(env)
	if env and env.modDB and M.isTotem(env.player and env.player.mainSkill) then
		env.modDB.mods["TotemsSummoned"] = nil
		env.modDB:NewMod("TotemsSummoned", "OVERRIDE", 1, M.SOURCE)
	end
end

-- How long one totem stands, in seconds, by its own gem (its quality and supports included).
local function lifetime(placing, output)
	local mods, cfg = placing.skillModList, placing.skillCfg
	local base = mods and mods:Sum("BASE", cfg, "TotemDuration") or 0
	local seconds = base > 0 and base * math.max(calcLib.mod(mods, cfg, "TotemDuration"), 0) or finite(output.TotemDuration)
	return seconds and seconds > 0 and seconds or nil
end

-- What placing one totem costs, by Path of Building's rules (CalcOffence, "Calculate costs"): mana, and life when a
-- support or passive makes it cost that. The base cost is what moves to life; each then has its own modifiers.
local function placingCost(placing)
	local mods, cfg = placing.skillModList, placing.skillCfg
	local level = placing.activeEffect.grantedEffectLevel
	local base = level and level.cost and finite(level.cost.Mana) or 0
	if base <= 0 or not mods or mods:Flag(cfg, "HasNoCost") then
		return 0, 0
	end
	base = math.floor(base * floor(mods:More(cfg, "SupportManaMultiplier"), 4))
	local function paid(kind, cost, flat)
		local inc = 1 + mods:Sum("INC", cfg, kind .. "Cost", "Cost") / 100
		for _, by in ipairs({ inc, mods:More(cfg, kind .. "Cost"), mods:More(cfg, "Cost") }) do
			cost = math.max(0, by < 1 and math.ceil(by * cost) or math.floor(by * cost))
		end
		return math.max(0, round(cost / calcLib.mod(mods, cfg, kind .. "CostEfficiency", "CostEfficiency")) + flat)
	end
	local flatMana = mods:Sum("BASE", cfg, "ManaCost")
	local moved = mods:Flag(cfg, "CostLifeInsteadOfMana") and 1
		or math.min(mods:Sum("BASE", cfg, "HybridManaAndLifeCost_Life"), 100) / 100
	local extra = mods:Sum("BASE", cfg, "BaseManaCostAsLifeCost") / 100
	local mana = math.floor((1 - moved) * paid("Mana", base, mods:Sum("BASE", cfg, "ManaCost", "Cost")))
	if moved <= 0 and extra <= 0 then
		return mana, 0
	end
	return mana, paid("Life", round(round(base * moved) + base * extra),
		mods:Sum("BASE", cfg, "LifeCost", "Cost") + round(math.max(0, flatMana) * moved))
end

-- What Path of Building's cost a second of the main skill is multiplied by to be what is really paid, and what
-- placing its totem costs a second on top (mana, life). A held skill, or the part of a totem gem that hits, pays its
-- cost at every use; Path of Building charges it at every placement. A cost that is already per second (a channelled
-- spell) stays as it is. Placing costs once in a totem's time.
function M.cost(env, output)
	local skill = env.player.mainSkill
	local placing = M.placing(env)
	local placed = finite(output.TotemPlacementSpeed)
	if not M.isTotem(skill) or not (placed and placed > 0) then
		return 1, 0, 0
	end
	local seconds = placing and lifetime(placing, output) or finite(output.TotemDuration)
	seconds = seconds and seconds > 0 and seconds or nil
	if placing == skill then
		-- (only the placing: Path of Building divides by how often it repeats, so that's put back)
		return seconds and math.min(1, (finite(output.Repeats) or 1) / seconds / placed) or 1, 0, 0
	end
	local level = skill.activeEffect.grantedEffectLevel
	local share = 1
	if not (level and level.cost and level.cost.ManaPerMinute) then
		share = (finite(output.Speed) or 0) / placed
	end
	if not (placing and seconds) then
		return share, 0, 0
	end
	local mana, life = placingCost(placing)
	return share, mana / seconds, life / seconds
end

-- Font of Mana on the totem's gem: the mana a hit gives back and the hits a second, or nil. By Path of Building's leech
-- rules (CalcOffence): from the physical damage of a hit up to the most a hit can leech from, less the enemy's leech
-- resistance, over the leech's time; one leech at a time counts.
function M.font(env, output)
	local placing = M.placing(env)
	local percent
	for _, effect in ipairs(placing and placing.effectList or {}) do
		percent = percent or constantStat(effect.grantedEffect, FONT_STAT)
	end
	if not percent then
		return nil
	end
	local from = output.MainHand and finite(output.MainHand.PhysicalHitAverage) and output.MainHand or output
	local function leeched(kind)
		local total = 0
		for _, element in ipairs({ "Physical", "Fire", "Cold", "Lightning", "Chaos" }) do
			total = total + (finite(from[element .. kind .. "Average"]) or 0)
		end
		if total <= 0 then
			return 0
		end
		local physical = finite(from["Physical" .. kind .. "Average"]) or 0
		return math.min(data.misc.LeechDmgCap, total) * physical / total * percent / 100
	end
	local crit = math.max(0, math.min(1, (finite(output.CritChance) or 0) / 100))
	local resisted = math.max(0, 1 - (data.monsterLeechResistanceTable[env.enemyLevel] or 0) / 10000)
	return {
		perHit = ((1 - crit) * leeched("Hit") + crit * leeched("Crit")) * resisted / data.misc.LeechBaseDuration,
		hits = (finite(output.HitChance) or 100) / 100 * (finite(output.HitSpeed) or finite(output.Speed) or 0)
			* (finite(output.DpsMultiplier) or 1),
		duration = data.misc.LeechBaseDuration,
	}
end

-- What Font of Mana gives a second with this many totems hitting.
function M.fontIncome(font, totems)
	return font and font.perHit * math.min(font.hits * totems * font.duration, 1) or 0
end

-- How many totems the build's Spirit leaves room for: with Ancestral Bond each holds Spirit while it stands. nil when
-- that can't be read.
local function spiritRoom(env, output, placing)
	local held = finite(placing.skillData and placing.skillData.SpiritReservedBase)
	local calcs = package.loaded["Modules.CalcBase"]
	local count = calcs and calcs.getActiveSkillCount and finite((calcs.getActiveSkillCount(placing))) or 1
	local free = finite(output.SpiritUnreserved)
	if not (held and held > 0 and free) then
		return nil
	end
	local each = held / math.max(count, 1)
	return 1 + math.max(0, math.floor((free + held - each) / each + 1e-9))
end

-- What to say about the totem beside the number. sustain: this calculation's mana check (mana_sustain.lua), nil when the
-- skill costs nothing. `keeps`: the totems the build can keep up, by its limit, Spirit and mana, only counted with
-- Ancestral Bond (without it each takes charges, which aren't counted). A Mortar Cannon's grenade has one cooldown for
-- all cannons, so more of them add nothing.
function M.describe(env, output, sustain, tolerance)
	local skill = env.player.mainSkill
	if not M.isTotem(skill) then
		return nil
	end
	local placing, held = M.placing(env)
	local effect = placing and placing.activeEffect.grantedEffect
	local info = { held = held or nil, name = effect and effect.name or nil, id = effect and effect.id or nil, keeps = 1,
		bond = env.player.modDB:Flag(nil, "AncestralBond") and true or nil, limit = finite(output.ActiveTotemLimit),
		dot = finite(output.TotalDotDPS) or 0,
		-- (what Boss DPS multiplies the hits by, not rounded)
		times = (finite(output.CullMultiplier) or 1) * (finite(output.ReservationDpsMultiplier) or 1) }
	if not placing then
		return info
	end
	if not held and placing ~= skill then
		-- (the limit is the placing part's: the part that hits has none of its own)
		local mods, cfg = placing.skillModList, placing.skillCfg
		info.limit = finite(mods:Override(cfg, "ActiveTotemLimit", "ActiveBallistaLimit"))
			or finite(mods:Sum("BASE", cfg, "ActiveTotemLimit", "ActiveBallistaLimit") * calcLib.mod(mods, cfg, "ActiveTotemLimit"))
	end
	if info.id == "MetaMortarCannonPlayer" then
		-- one cannon has no gap while it stands at least as long as it takes to be ready again: its own cooldown and the
		-- grenade's, without any faster recovery
		info.ready = (finite(placing.skillData.cooldown) or 0) + (finite(skill.skillData.cooldown) or 0)
		info.lasts = lifetime(placing, output)
		return info
	end
	if not info.bond then
		return info
	end
	local short = sustain and (sustain.deficit or 0) > 0
	info.short = short or nil
	if short then
		return info -- (its mana doesn't even pay for one)
	end
	local most = math.max(1, math.floor(info.limit or 1))
	most = math.min(most, spiritRoom(env, output, placing) or 1)
	while most > 1 do
		local pays = true
		if sustain and (sustain.costPerSecond or 0) > 0 then
			local font = sustain.font
			local income = sustain.income - (font and font.perSecond or 0) + M.fontIncome(font, most)
			pays = sustain.costPerSecond * most - income <= tolerance
		end
		for _, key in ipairs({ "life", "energyShield" }) do
			local part = sustain and sustain[key]
			pays = pays and (not part or part.costPerSecond * most - part.income <= tolerance)
		end
		if pays then
			break
		end
		most = most - 1
	end
	info.keeps = most
	return info
end

return M
