-- Choice passives (one passive, options to pick from): shared by the driver and the data exports.

local M = {}

-- A choice passive's option by name, or by the skill it grants when its name doesn't tell it apart:
-- Infiltrator's Target: Cadigan's Forge options all carry the passive's own name and differ only by
-- the skill they grant (Leylines, Conductive Runes, ...).
function M.optionName(choice, option)
	local name = option.dn or option.name
	local clash = name == (choice.dn or choice.name)
	for _, other in ipairs(choice.options or {}) do
		if other ~= option and (other.dn or other.name) == name then
			clash = true
		end
	end
	if clash then
		for _, line in ipairs(option.stats or option.sd or {}) do
			local skill = type(line) == "string" and line:match("^Grants Skill: (.+)$")
			if skill then
				return skill
			end
		end
	end
	return name
end

return M
