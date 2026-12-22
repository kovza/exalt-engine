-- Export which picture in PoB's gem icon sheet each skill uses, as JSON on stdout.
-- Usage: scripts/pob-lua.sh src/exalt_engine/lua/export_gem_icons.lua
--
-- Only positions: no images. scripts/export_gem_icons.py adds the sheet's fingerprint and writes
-- src/exalt_engine/data/gem_icon_art.json. The art itself is (c) Grinding Gear Games and stays out
-- of this repository and its releases; icons.py fetches it onto the user's computer.
--
-- Output: { sheet, skills = { [skillId] = { icon, layer } } }. The sheet is one texture array:
-- layer n (from 1) is one icon. Skills whose icon isn't in it are left out.
local boot = require("pob_boot")

local SHEET = "gem-icons_64_64_BC1.dds.zst"
local layers = assert(data.skillAssets and data.skillAssets.ddsCoords and data.skillAssets.ddsCoords[SHEET],
	"no " .. SHEET .. " in Data/Skills/SkillAssets.lua")

-- SkillAssets.lua names icons as the skills do; its exporter lowercases some, so look both up
local lower = {}
for path, layer in pairs(layers) do
	lower[path:lower()] = layer
end

local skills = {}
for id, skill in pairs(data.skills) do
	local icon = type(skill) == "table" and skill.icon
	if type(icon) == "string" then
		local layer = layers[icon] or lower[icon:lower()]
		if type(layer) == "number" then
			skills[id] = { icon = icon, layer = layer }
		end
	end
end

boot.emit({ sheet = SHEET, skills = skills })
