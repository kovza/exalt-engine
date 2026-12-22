-- Export where each class and ascendancy picture sits in PoB's passive tree art, as JSON on stdout.
-- Usage: scripts/pob-lua.sh src/exalt_engine/lua/export_portraits.lua
--
-- Only positions: no images. scripts/export_portraits.py adds the sheets' fingerprints and writes
-- src/exalt_engine/data/portrait_art.json. The art itself is (c) Grinding Gear Games and stays out
-- of this repository and its releases; portraits.py fetches it onto the user's computer.
--
-- Output: { treeVersion, portraits = [ {class, ascendancy?, sheet, x, y, w, h} ] }
-- Taken before pob_boot sandboxes file access: the raw tree file keeps the art positions.
local rawLoadfile = loadfile
local boot = require("pob_boot")

local version = build.spec.treeVersion
local chunk = assert(rawLoadfile("TreeData/" .. version .. "/tree.lua"))
local raw = chunk()

-- sprite name ("classWitch:Class1") -> sheet file and rectangle
local where = {}
for sheet, sprites in pairs(raw.spriteCoords or {}) do
	if type(sheet) == "string" and sheet:match("^background%-[%w%-]+%.webp$") then
		for name, r in pairs(sprites) do
			where[name] = { sheet = sheet, x = r.x, y = r.y, w = r.w, h = r.h }
		end
	end
end

local portraits = {}
local function add(className, ascName, background)
	local spot = background and where[background.image]
	assert(spot, "no art for " .. (ascName or className))
	portraits[#portraits + 1] = {
		class = className,
		ascendancy = ascName,
		sheet = spot.sheet,
		x = spot.x,
		y = spot.y,
		w = spot.w,
		h = spot.h,
	}
end

for _, class in ipairs(raw.classes) do
	add(class.name, nil, class.background)
	for _, asc in ipairs(class.ascendancies or {}) do
		add(class.name, asc.name, asc.background)
	end
end

boot.emit({ treeVersion = version, portraits = portraits })
