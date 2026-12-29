-- Skills that give charges and can be used only with a weapon (or shield) of their own: without it they aren't a way to
-- get charges, and nor is a support on such a skill (Enduring Impact on Boneshatter). Which types will do is Path of
-- Building's own list, but for shields; the words are for the message. Either hand of either weapon set counts, as the
-- game changes sets for a skill by itself.

local M = {}

M.NEEDS = {
	EngagePlayer = "sword",
	DisengagePlayer = "spear",
	SiphoningStrikePlayer = "quarterstaff",
	BoneshatterPlayer = "mace",
	WingBlastPlayer = "talisman",
	MagmaBarrierPlayer = "shield",
}

-- Shields go by the game's requirement in Path of Building's gem data: its skills list only some of the types, and it
-- lets a shield attack use any shield. So does Duplicity: it lists the shield that goes with the dagger as if it were enough.
local RULES = {
	["Any Shield"] = { ["Buckler"] = true, ["Targe"] = true, ["Tower Shield"] = true, ["Crest Shield"] = true },
	["Armoured Shield"] = { ["Targe"] = true, ["Tower Shield"] = true, ["Crest Shield"] = true },
	["Buckler, Targe"] = { ["Buckler"] = true, ["Targe"] = true },
	["Dagger & Parrying Shield, Dual Daggers"] = { ["Dagger"] = true },
}

-- The same requirement in the message's words ("can be used only with a ..."), where they aren't just its own ("Spear,
-- Bow": "spear or bow"). One sword is enough here for a skill that needs two.
local WORDS = {
	["One Hand Mace, Two Hand Mace"] = "mace",
	["One Hand Sword, Two Hand Sword"] = "sword",
	["Dual Swords, Two Hand Sword"] = "sword",
	["Dagger & Parrying Shield, Dual Daggers"] = "dagger",
	["Dual Swords"] = "pair of swords",
	["One Hand Mace"] = "one-handed mace",
	["One Hand Sword"] = "one-handed sword",
	["Two Hand Mace"] = "two-handed mace",
	["Two Hand Sword"] = "two-handed sword",
	["Armoured Shield"] = "shield with armour",
	["Unarmed"] = "free main hand",
	["Any Martial Weapon, Unarmed"] = "martial weapon",
	["Any Melee Martial Weapon or Unarmed"] = "melee martial weapon",
}

function M.word(requirement)
	return WORDS[requirement] or requirement and requirement:lower():gsub("^any ", ""):gsub(", ", " or ")
		or "matching weapon"
end

local SETS = { { "Weapon 1", "Weapon 2" }, { "Weapon 1 Swap", "Weapon 2 Swap" } }

-- The types a set's empty hands can be used as: a quarterstaff (Hollow Palm Technique), a one-handed mace (Facebreaker).
local function emptyHands(build)
	local modDB = build.calcsTab.mainEnv.player.modDB
	local types = { ["One Hand Mace"] = modDB:Flag(nil, "CanAttackAsOneHandMaceUnarmed") or nil }
	for _, keystone in ipairs(modDB.mods.Keystone or {}) do
		if keystone.value == "Hollow Palm Technique" then
			types["Quarterstaff"] = true
		end
	end
	return types
end

local function typesOf(effect, gemData)
	return RULES[gemData and gemData.weaponRequirements] or effect.weaponTypes
end

-- Does either weapon set have one of these types, in either hand?
local function has(build, types)
	local oneHanded = types["One Hand Sword"] or types["One Hand Mace"] or types["One Hand Axe"] or types["Spear"]
		or types["Dagger"] or types["Claw"]
	for _, set in ipairs(SETS) do
		local empty = true
		for hand, name in ipairs(set) do
			local slot = build.itemsTab.slots[name]
			local item = slot and build.itemsTab.items[slot.selItemId]
			if item then
				empty = false
				local weapon = item.weaponData and item.weaponData[1]
				if types[item.base and item.base.type] or oneHanded and weapon and weapon.countsAsAll1H then
					return true
				end
			elseif hand == 1 and types["None"] then -- (used unarmed)
				return true
			end
		end
		if empty then
			for name in pairs(emptyHands(build)) do
				if types[name] then
					return true
				end
			end
		end
	end
	return false
end

-- The weapon this charge skill can't be used without, when the build has none.
function M.missing(build, effect, gemData)
	local needs = effect and M.NEEDS[effect.id]
	local types = needs and typesOf(effect, gemData)
	return types and not has(build, types) and needs or nil
end

-- Can the build use this skill, as far as weapons go? Path of Building looks only at the set in use, so when it turns the
-- skill off the other set is tried too. What RULES has is always checked here.
local function usable(build, skill)
	local effect, gemData = skill.activeEffect.grantedEffect, skill.activeEffect.gemData
	local types = typesOf(effect, gemData)
	return not types or not skill.disableReason and not RULES[gemData and gemData.weaponRequirements] or has(build, types)
end

-- The weapon the build lacks for a skill Path of Building has built (what a support is on). A gem's second skill needs
-- what its first does (Blade of Night's explosion a dagger). A minion's skill needs nothing of the player's, and a
-- build whose main skill lacks its weapon is refused elsewhere.
function M.missingFor(build, skill)
	local player = build.calcsTab.mainEnv.player
	if skill.summonSkill or skill == player.mainSkill then
		return nil
	end
	local gemData = skill.activeEffect.gemData
	local ok = usable(build, skill)
	for _, other in ipairs(ok and gemData and player.activeSkillList or {}) do
		local effect = other.activeEffect
		if effect.srcInstance == skill.activeEffect.srcInstance and effect.grantedEffect == gemData.grantedEffect then
			ok = usable(build, other)
		end
	end
	if ok then
		return nil
	end
	return M.word(gemData and gemData.weaponRequirements)
end

return M
