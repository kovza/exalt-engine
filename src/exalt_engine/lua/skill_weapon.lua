-- Skills that give charges and can be used only with a weapon (or shield) of their own: without it they aren't a way to
-- get charges. Which types will do is Path of Building's own list, but for one; the words are for the message. Either hand of either
-- weapon set counts, as the game changes sets for a skill by itself.

local M = {}

M.NEEDS = {
	EngagePlayer = "sword",
	DisengagePlayer = "spear",
	SiphoningStrikePlayer = "quarterstaff",
	BoneshatterPlayer = "mace",
	WingBlastPlayer = "talisman",
	MagmaBarrierPlayer = "shield",
}

-- In the game (and Path of Building's gem data) any shield will do for Magma Barrier; the skill's list has only two types.
local TYPES = {
	MagmaBarrierPlayer = { ["Buckler"] = true, ["Targe"] = true, ["Tower Shield"] = true, ["Crest Shield"] = true },
}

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

-- The weapon this skill can't be used without, when the build has none.
function M.missing(build, effect)
	local needs = effect and M.NEEDS[effect.id]
	local types = needs and (TYPES[effect.id] or effect.weaponTypes)
	if not types then
		return nil
	end
	for _, set in ipairs(SETS) do
		local empty = true
		for _, name in ipairs(set) do
			local slot = build.itemsTab.slots[name]
			local item = slot and build.itemsTab.items[slot.selItemId]
			if item then
				empty = false
				local weapon = item.weaponData and item.weaponData[1]
				local oneHanded = types["One Hand Sword"] or types["One Hand Mace"] or types["Spear"]
				if types[item.base and item.base.type] or oneHanded and weapon and weapon.countsAsAll1H then
					return nil
				end
			end
		end
		if empty then
			for name in pairs(emptyHands(build)) do
				if types[name] then
					return nil
				end
			end
		end
	end
	return needs
end

return M
