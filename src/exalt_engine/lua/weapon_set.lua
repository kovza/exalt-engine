-- The weapon set a build is used in. Exalt Engine's own slot names ("Weapon 1", "Weapon 2") are always the
-- scored weapons'; its "Weapon 1 Swap" and "Weapon 2 Swap" are the other set's. For a build used in weapon set 2
-- Path of Building has them the other way round, and the set's number matters: Rigwald's Ferocity gives other
-- bonuses in each set. So such a build is put together in Path of Building's own set 2, and slot names are
-- turned round wherever they go to Path of Building or come from it.
local M = { used = 1 }

local ROUND = {
	["Weapon 1"] = "Weapon 1 Swap",
	["Weapon 2"] = "Weapon 2 Swap",
	["Weapon 1 Swap"] = "Weapon 1",
	["Weapon 2 Swap"] = "Weapon 2",
}

-- An engine slot name as Path of Building has it, or the other way (it's the same turn).
function M.slot(name)
	return M.used == 2 and ROUND[name] or name
end

-- The engine's set number (1 is the scored set) as Path of Building's, or the other way.
function M.set(n)
	return M.used == 2 and (n == 1 and 2 or n == 2 and 1) or n
end

return M
