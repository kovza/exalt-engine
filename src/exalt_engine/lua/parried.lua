-- Frenzy Charges that come from consuming Parried: Engage, Disengage and the support Frenzied Riposte.
--
-- Their text says they grant Frenzy Charges, but only on hitting a Parried enemy, and none of them applies Parried. So
-- they are a way to get charges only in a build with something that does. Path of Building lists its skills with the type
-- AppliesParried (Parry from a buckler, targe, dagger or sword, in either weapon set); what it doesn't know is here by
-- name. Its own "CanParry" flag isn't used: it misses the other weapon set.
--
-- Engage also needs a sword and Disengage a spear (Path of Building's own list of a skill's weapons). Either hand of either
-- weapon set will do.
--
-- This says only that the build has a way to parry, not how often a boss's hits can be.

local M = {}

M.STAT = "consume_parry_debuff_on_hit_to_gain_X_frenzy_charges"
-- Path of Building doesn't mark it: its hits and what it blocks while channelled inflict Parried (Makoto grants it)
local UNMARKED = { PerfectDrawPlayer = true }
local GREENTUSK = "engage applies parried on hit while in off%-hand"
local BASTION = "raise shield inflicts parried" -- the notable Bastion of Light

-- Does this gem give its Frenzy Charges only by consuming Parried?
function M.consumes(effect)
	for _, set in ipairs(effect and effect.statSets or {}) do
		for _, stat in ipairs(set.stats or {}) do
			if stat == M.STAT then
				return true
			end
		end
		for _, stat in ipairs(set.constantStats or {}) do
			if stat[1] == M.STAT then
				return true
			end
		end
	end
	return false
end

local function hasLine(lines, pattern)
	for _, line in ipairs(lines or {}) do
		local text = type(line) == "table" and line.line or line
		if type(text) == "string" and text:lower():find(pattern) then
			return true
		end
	end
	return false
end

-- Can this build apply Parried, for `effect` (one of the three) to consume?
function M.applied(build, effect)
	local env = build.calcsTab.mainEnv
	local raiseShield = false
	local function applies(skill)
		if not skill then
			return false
		end
		raiseShield = raiseShield or skill.name == "Raise Shield"
		if skill.id == "RefutationPlayer" then -- it spends all the Runic Ward
			return ((build.calcsTab.mainOutput or {}).Ward or 0) > 0
		end
		return UNMARKED[skill.id] or skill.skillTypes and skill.skillTypes[SkillType.AppliesParried] or false
	end
	for _, skill in ipairs(env.player.activeSkillList or {}) do
		if applies(skill.activeEffect and skill.activeEffect.grantedEffect) then
			return true
		end
	end
	-- (what an item grants is there even when the player switched its group off in Path of Building)
	for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
		local gem = group.source and group.gemList and group.gemList[1]
		if gem and applies(gem.grantedEffect or gem.gemData and gem.gemData.grantedEffect) then
			return true
		end
	end
	if raiseShield then
		for _, node in pairs(env.allocNodes or {}) do -- (an amulet's instilled notable too)
			if hasLine(node.sd, BASTION) then
				return true
			end
		end
	end
	if effect and effect.id == "EngagePlayer" then
		for _, name in ipairs({ "Weapon 2", "Weapon 2 Swap" }) do
			local slot = build.itemsTab.slots[name]
			local item = slot and build.itemsTab.items[slot.selItemId]
			if item and hasLine(item.explicitModLines, GREENTUSK) then
				return true
			end
		end
	end
	return false
end

-- The weapon `effect` (one of the three) can't be used without, when no hand in either set has it: "sword" or "spear".
function M.missingWeapon(build, effect)
	local types = effect and effect.weaponTypes
	if not types then -- Frenzied Riposte: its skill's weapon is that skill's matter
		return nil
	end
	for _, name in ipairs({ "Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap" }) do
		local slot = build.itemsTab.slots[name]
		local item = slot and build.itemsTab.items[slot.selItemId]
		local weapon = item and item.weaponData and item.weaponData[1]
		if weapon and (types[weapon.type] or weapon.countsAsAll1H and (types["One Hand Sword"] or types["Spear"])) then
			return nil
		end
	end
	return types["Spear"] and "spear" or "sword"
end

return M
