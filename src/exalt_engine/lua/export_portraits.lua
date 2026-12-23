-- Export where each class and ascendancy picture sits in PoB's passive tree art, as JSON on stdout.
-- Usage: scripts/pob-lua.sh src/exalt_engine/lua/export_portraits.lua
--
-- Only positions: no images. scripts/export_portraits.py adds the sheets' fingerprints and writes
-- src/exalt_engine/data/portrait_art.json. The art itself is (c) Grinding Gear Games and stays out
-- of this repository and its releases; portraits.py fetches it onto the user's computer.
--
-- Output: { treeVersion, portraits = [ {class, ascendancy?, sheet, x, y, w, h} ] }, or with `layer`
-- instead of the rectangle when the sheet is a texture array (Path of Building 0.27.0 and later).
-- Art in a layout this script doesn't know gives { treeVersion, unknown = "why" } instead.
-- Taken before pob_boot sandboxes file access: the raw tree file keeps the art positions.
local rawLoadfile = loadfile
local boot = require("pob_boot")

local version = build.spec.treeVersion

local function positions()
	local chunk = assert(rawLoadfile("TreeData/" .. version .. "/tree.lua"))
	local raw = chunk()

	-- picture name -> its sheet file and place. To 0.26.0: "classWitch:Class1" -> a rectangle in a WebP
	-- sheet. From 0.27.0: "ClassesInfernalist" -> a layer of the texture array.
	local where = {}
	for sheet, sprites in pairs(raw.spriteCoords or {}) do
		if type(sheet) == "string" and sheet:match("^background%-[%w%-]+%.webp$") then
			for name, r in pairs(sprites) do
				where[name] = { sheet = sheet, x = r.x, y = r.y, w = r.w, h = r.h }
			end
		end
	end
	for sheet, layers in pairs(raw.ddsCoords or {}) do
		if type(sheet) == "string" and sheet:match("^ascendancy%-background_%d+_%d+_BC7%.dds%.zst$") then
			for name, layer in pairs(layers) do
				if type(name) == "string" and name:match("^Classes") then
					assert(type(layer) == "number", "no layer number for " .. name)
					assert(not where[name], "two pictures called " .. name)
					where[name] = { sheet = sheet, layer = layer }
				end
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
			layer = spot.layer,
		}
	end

	for _, class in ipairs(raw.classes) do
		add(class.name, nil, class.background)
		for _, asc in ipairs(class.ascendancies or {}) do
			add(class.name, asc.name, asc.background)
		end
	end
	assert(#portraits > 0, "no classes in the passive tree file")
	return portraits
end

local ok, result = pcall(positions)
if ok then
	boot.emit({ treeVersion = version, portraits = result })
else
	-- without the script's own path and line in front of the reason
	boot.emit({ treeVersion = version, unknown = (tostring(result):gsub("^.-%.lua:%d+: ", "")) })
end
