-- The tree jewels an imported build keeps (build_format.py: tree_jewels), as rolled, one per socket. A jewel is only
-- text from a stranger's code, so every line is checked against what the jewel can have, and the item is written
-- here, not taken from the code:
--
-- * a unique's lines must be its own (by Path of Building's list), with values in their ranges. Corrupting one can
--   take a rolled value to 0.78-1.22 times its range;
-- * a rare's (or magic's) must be mods its base can have: rolled, desecrated, or added with liquid emotions. Two
--   prefixes and two suffixes (magic: one of each), one of them desecrated, and one more on a corrupted rare;
-- * a corrupted jewel can have one line from its corruption (two when corrupted twice).
--
-- Many codes (all but those of Path of Building 0.28.0's own importer) write a Time-Lost jewel's lines without "Notable Passive Skills in Radius
-- also grant". Such a line is kept as written, so it counts once, as Path of Building counts it in that code.
--
-- A jewel's own catalyst raises its lines as Path of Building does, by the tags of the mods they are (catalyst.lua), but
-- not a line that shows the raised value already (`shown`).
--
-- A line that fits none of these is left out and said, not the whole jewel. Jewels that let passives be taken
-- without a path are the build's path_jewels, not these.

local lines = require("mod_lines")
local catalyst = require("catalyst")

local M = {}

local CORRUPTED_LOW, CORRUPTED_HIGH = 0.78, 1.22 -- (ItemsTab.lua CorruptDisplayItem)
local TIMELESS = "Historic" -- one of these jewels per character, whatever its name (CalcSetup.lua)

local function round(v, dec)
	local scale = 10 ^ dec
	return math.floor(v * scale + 0.5) / scale
end

-- Whether every number of a line is in its range.
local function fits(ranges, values, corrupted)
	if #ranges ~= #values then
		return false
	end
	for i, range in ipairs(ranges) do
		local lo, hi = range.lo, range.hi
		if corrupted and not range.fixed then
			lo, hi = round(lo * CORRUPTED_LOW, range.dec), round(hi * CORRUPTED_HIGH, range.dec)
		end
		if values[i] < lo - 1e-9 or values[i] > hi + 1e-9 then
			return false
		end
	end
	return true
end

local function sortedKeys(t)
	local keys = {}
	for k in pairs(t) do
		keys[#keys + 1] = k
	end
	table.sort(keys)
	return keys
end

-- Put a line in a pool by its template, and one for passives in a radius by its template without those words too.
local function addLine(pool, template, entry)
	pool[template] = pool[template] or {}
	table.insert(pool[template], entry)
	local bare, found = template:gsub("^%a+ passive skills in radius also grant ", "")
	if found > 0 then
		pool[bare] = pool[bare] or {}
		table.insert(pool[bare], setmetatable({ bare = true }, { __index = entry }))
	end
end

local function addMod(pool, id, mod, extra)
	for i, text in ipairs(mod) do
		local template, ranges = lines.poolTemplate(text)
		addLine(pool, template, { id = id, line = i, type = mod.type, group = mod.group or id, ranges = ranges,
			tags = mod.modTags, desecrated = extra and extra.desecrated })
	end
end

local function weight(tags, mod)
	for i, key in ipairs(mod.weightKey or {}) do
		if tags[key] then
			return mod.weightVal[i] or 0
		end
	end
	return 0
end

-- { template -> mods } a base's rare can have, and the same for the lines corruption adds.
local rareCache = {}
local function rarePool(base, baseName)
	if rareCache[baseName] then
		return rareCache[baseName]
	end
	local pool = {}
	for _, id in ipairs(sortedKeys(data.itemMods.Jewel)) do
		if weight(base.tags, data.itemMods.Jewel[id]) > 0 then
			addMod(pool, id, data.itemMods.Jewel[id])
		end
	end
	for _, id in ipairs(sortedKeys(data.itemMods.Desecrated)) do
		local mod = data.itemMods.Desecrated[id]
		if (mod.type == "Prefix" or mod.type == "Suffix") and weight(base.tags, mod) > 0 then
			addMod(pool, id, mod, { desecrated = true })
		end
	end
	-- liquid emotions add mods a base may not roll by itself
	local radius = base.subType == "Radius"
	local plain, seen = baseName:gsub("^Time%-Lost ", ""), {}
	for _, id in ipairs(sortedKeys(data.emotions)) do
		local emotion = data.emotions[id]
		for _, modId in pairs((emotion.radiusJewel == true) == radius and emotion.mods and emotion.mods[plain] or {}) do
			local mod = data.itemMods.Jewel[modId]
			if mod and not seen[modId] and weight(base.tags, mod) == 0 then
				seen[modId] = true
				addMod(pool, modId, mod)
			end
		end
	end
	rareCache[baseName] = pool
	return pool
end

local corruptionCache = {}
local function corruptionPool(base, baseName)
	if not corruptionCache[baseName] then
		local pool = {}
		for _, id in ipairs(sortedKeys(data.itemMods.Corruption)) do
			local mod = data.itemMods.Corruption[id]
			if mod.type == "Corrupted" and weight(base.tags, mod) > 0 then
				addMod(pool, id, mod)
			end
		end
		for _, id in ipairs(sortedKeys(data.itemMods.Exclusive)) do
			if id:match("^CorruptionUpgradeJewel") then
				addMod(pool, id, data.itemMods.Exclusive[id])
			end
		end
		corruptionCache[baseName] = pool
	end
	return corruptionCache[baseName]
end

local function words(s)
	local out = {}
	for word in (s or ""):gmatch("[^,]+") do
		out[#out + 1] = word
	end
	return out
end

local function numbers(s)
	local out = {}
	for n in (s or ""):gmatch("%d+") do
		out[#out + 1] = tonumber(n)
	end
	return out
end

-- What a unique jewel can have, from Path of Building's text of it: { pool = { template -> lines }, count = how many
-- lines one has beside those it has one of each group of, limit, radius }.
local uniqueCache = {}
local function uniqueLines(unique)
	local key = unique.title .. "|" .. unique.baseName
	if uniqueCache[key] then
		return uniqueCache[key]
	end
	local out = { pool = {}, count = 0 }
	local heartTags = {}
	local heart = {} -- Heart of the Well has two prefixes and two suffixes: which kind each of its lines is
	if unique.title == "Heart of the Well" then
		for _, id in ipairs(sortedKeys(data.itemMods.Desecrated)) do
			local kind = id:match("^UniqueHeart(%a%a%afix)")
			if kind then
				local template = lines.poolTemplate(data.itemMods.Desecrated[id][1])
				heart[template], heartTags[template] = kind, data.itemMods.Desecrated[id].modTags
			end
		end
	end
	local at = 0
	for raw in (unique.raw .. "\n"):gmatch("([^\n]*)\n") do
		local text = raw:gsub("{[^}]*}", ""):gsub("^%s+", ""):gsub("%s+$", "")
		if text == unique.title or text == unique.baseName or text:match("^Rarity: ") then
			at = at + 1
		elseif text:match("^Limited to: ") then
			out.limit = text
		elseif text:match("^Radius: ") then
			out.radius = text
		elseif text ~= "" and text ~= "Corrupted" and not text:match("^%u[%a ]*: ") then
			local template, ranges = lines.poolTemplate(text)
			addLine(out.pool, template, { id = text, line = 1, ranges = ranges, kind = heart[template],
				enchant = raw:find("{enchant}", 1, true) ~= nil, tags = heartTags[template] or words(raw:match("{tags:([^}]*)}")),
				groups = numbers(raw:match("{group:([%d,]+)}")), variants = numbers(raw:match("{variant:([%d,]+)}")) })
		end
	end
	for _, list in ipairs({ unique.enchantModLines or {}, unique.implicitModLines or {}, unique.explicitModLines or {} }) do
		for _, modLine in ipairs(list) do
			if not modLine.variantGroupList and unique:CheckModLineVariant(modLine) then
				out.count = out.count + 1
			end
		end
	end
	uniqueCache[key] = out
	return out
end

-- Path of Building's unique jewel of this name and base (Grand Spectrum has three bases).
local function findUnique(name, base)
	for _, item in pairs(main.uniqueDB.list) do
		if item.type == "Jewel" and item.title == name and item.baseName == base then
			return item
		end
	end
end

-- Pick what each line is. Returns the kept lines ({ text, flags }) and the ones left out ({ text, full: the jewel could have
-- it, but not beside its other lines }).
local function checkUnique(j, unique, corruption)
	local own = uniqueLines(unique)
	local kept, dropped, used, groups, kinds, count, corrupted = {}, {}, {}, {}, {}, 0, 0
	-- A line of a group can be one of several variants' (The Adorned's effect is written the same for Magic and Rare
	-- jewels): a group keeps every variant its lines so far allow, and each line narrows them.
	local function ofGroup(entries, values)
		for _, first in ipairs(entries) do
			for _, g in ipairs(first.groups) do
				local variants, match, any = {}, nil, false
				for _, mod in ipairs(entries) do
					if isValueInArray(mod.groups, g) and not used[mod.id] and fits(mod.ranges, values, j.corrupted) then
						for _, v in ipairs(mod.variants) do
							if not groups[g] or groups[g][v] then
								variants[v], match, any = true, match or mod, true
							end
						end
					end
				end
				if any then
					groups[g] = variants
					for _, mod in ipairs(entries) do -- (a line is there once, whatever version's range it is from)
						if isValueInArray(mod.groups, g) then
							used[mod.id] = true
						end
					end
					return match
				end
			end
		end
	end
	for _, text in ipairs(j.lines) do
		local template, values = lines.lineTemplate(text)
		local match
		for _, mod in ipairs(own.pool[template] or {}) do
			if not match and #mod.groups == 0 and count < own.count and not used[mod.id]
				and fits(mod.ranges, values, j.corrupted) and not (mod.kind and (kinds[mod.kind] or 0) >= 2) then
				match, count = mod, count + 1
				used[mod.id] = true
			end
		end
		match = match or ofGroup(own.pool[template] or {}, values)
		if match then
			if match.kind then
				kinds[match.kind] = (kinds[match.kind] or 0) + 1
			end
			kept[#kept + 1] = { text = text, enchant = match.enchant, bare = match.bare, own = match.tags }
		else
			local added = j.corrupted and corrupted < j.corruptions and corruption[template]
			local ok = false
			for _, mod in ipairs(added or {}) do
				ok = ok or fits(mod.ranges, values, false)
			end
			if ok then
				corrupted = corrupted + 1
				kept[#kept + 1] = { text = text, enchant = true }
			else
				dropped[#dropped + 1] = { text = text }
			end
		end
	end
	return kept, dropped, own
end

local ALLOWED = { ["# prefix modifier allowed"] = "Prefix", ["# suffix modifier allowed"] = "Suffix" }

local function checkRare(j, pool, corruption)
	local each = j.rarity == "MAGIC" and 1 or 2
	local room = { Prefix = each, Suffix = each }
	local total = 2 * each
	for _, text in ipairs(j.lines) do -- an emotion's "+1 Suffix Modifier allowed"
		local template = lines.lineTemplate(text)
		if ALLOWED[template] and pool[template] and total == 2 * each then
			room[ALLOWED[template]], total = each + 1, total + 1
		end
	end
	local desecrated = 0
	local spare = j.corrupted and j.rarity == "RARE" and 1 or 0
	local kept, dropped, groups, counts, corrupted = {}, {}, {}, { Prefix = 0, Suffix = 0 }, 0
	for _, text in ipairs(j.lines) do
		local template, values = lines.lineTemplate(text)
		local match, again, full
		for _, mod in ipairs(pool[template] or {}) do
			if not match and fits(mod.ranges, values, false) then
				local group = groups[mod.group]
				if group then -- another line of the same mod
					if group.id == mod.id and not group.lines[mod.line] then
						match, again = mod, true
					end
					full = not match
				elseif (counts[mod.type] < room[mod.type] or spare > 0) and not (mod.desecrated and desecrated > 0) then
					match = mod
				else
					full = true
				end
			end
		end
		if match then
			if again then
				groups[match.group].lines[match.line] = true
			else
				groups[match.group] = { id = match.id, lines = { [match.line] = true } }
				if counts[match.type] >= room[match.type] then
					spare = spare - 1
				end
				counts[match.type] = counts[match.type] + 1
				desecrated = desecrated + (match.desecrated and 1 or 0)
			end
			kept[#kept + 1] = { text = text, kind = match.type:lower(), desecrated = match.desecrated, tags = match.tags,
				bare = match.bare }
		else
			local ok = false
			for _, mod in ipairs(j.corrupted and corrupted < j.corruptions and corruption[template] or {}) do
				ok = ok or fits(mod.ranges, values, false)
			end
			if ok then
				corrupted = corrupted + 1
				kept[#kept + 1] = { text = text, enchant = true }
			else
				dropped[#dropped + 1] = { text = text, full = full }
			end
		end
	end
	return kept, dropped
end

local function jewelBase(name)
	for _, base in ipairs(data.itemBasesByName[name] or {}) do
		if base.type == "Jewel" and base.subType ~= "Charm" then
			return base
		end
	end
end

-- The Path of Building item for a jewel of the payload, the lines left out and how many lack their "in Radius" words; nil and why when it can't be one.
-- j: {rarity, name?, base, lines, corrupted, twice_corrupted, catalyst?}.
function M.make(j)
	local spec = { rarity = j.rarity, corrupted = j.corrupted == true, corruptions = j.twice_corrupted == true and 2 or 1,
		lines = {} }
	for _, text in ipairs(type(j.lines) == "table" and j.lines or {}) do
		text = tostring(text)
		if text:find("[%c{}]") then
			return nil, "one of its lines isn't a jewel's"
		end
		spec.lines[#spec.lines + 1] = text
	end
	local base = jewelBase(j.base)
	if not base then
		return nil, "its base isn't a jewel"
	end
	local corruption = corruptionPool(base, j.base)
	local kept, dropped
	local out = { "Rarity: " .. tostring(spec.rarity) }
	if spec.rarity == "UNIQUE" then
		local unique = findUnique(j.name, j.base)
		if not unique then
			return nil, "Path of Building has no such unique jewel"
		end
		local own
		kept, dropped, own = checkUnique(spec, unique, corruption)
		out[#out + 1], out[#out + 2] = unique.title, j.base
		out[#out + 1] = own.limit
		out[#out + 1] = own.radius
	elseif spec.rarity == "RARE" or spec.rarity == "MAGIC" then
		if base.subType == "Timeless" then
			return nil, "its base is only a unique's"
		end
		kept, dropped = checkRare(spec, rarePool(base, j.base), corruption)
		if spec.rarity == "RARE" then
			out[#out + 1] = "Kept Jewel" -- (its own name is only text)
		end
		out[#out + 1] = j.base
		if base.subType == "Radius" then
			out[#out + 1] = "Radius: Small" -- (its own line makes it larger)
		end
	else
		return nil, "its rarity isn't a jewel's"
	end
	if #kept == 0 then
		return nil, "none of its lines is one it can have"
	end
	local c, shown = j.catalyst, {}
	c = type(c) == "table" and catalyst.known(c.kind) and (tonumber(c.quality) or 0) > 0 and c or nil
	for _, text in ipairs(c and type(c.shown) == "table" and c.shown or {}) do
		shown[text] = true
	end
	if c then
		out[#out + 1] = "Catalyst: " .. c.kind
		out[#out + 1] = "CatalystQuality: " .. math.min(catalyst.QUALITY, math.floor(c.quality))
	end
	local enchants, rest = {}, {}
	for _, line in ipairs(kept) do
		if line.enchant then
			enchants[#enchants + 1] = "{enchant}" .. line.text
		else
			local text, tags = line.text, line.tags or c and line.own
			tags = not shown[text] and tags or nil
			if text:lower():find("increased effect of %a+fixes") then
				-- Path of Building applies this only to items with a line that has a range, and keeps the range only
				-- of a line that shows one: this one's is its rolled value
				text = "{range:1}" .. text:gsub("%d+%.?%d*", "(%0-%0)", 1)
			end
			rest[#rest + 1] = (tags and #tags > 0 and "{tags:" .. table.concat(tags, ",") .. "}" or "")
				.. (line.kind and "{" .. line.kind .. "}" or "") .. (line.desecrated and "{desecrated}" or "") .. text
		end
	end
	out[#out + 1] = "Implicits: " .. #enchants
	for _, list in ipairs({ enchants, rest }) do
		for _, text in ipairs(list) do
			out[#out + 1] = text
		end
	end
	if spec.corrupted then
		out[#out + 1] = spec.corruptions == 2 and "Twice Corrupted" or "Corrupted"
	end
	local item = new("Item"):Item(table.concat(out, "\n"))
	if not item.base then
		return nil, "its base isn't a jewel"
	end
	item:BuildModList()
	local bare = 0
	for _, line in ipairs(kept) do
		bare = bare + (line.bare and 1 or 0)
	end
	return item, dropped, bare
end

-- What a character can have only so many of: a jewel's name, or one word for every Timeless jewel.
function M.limitKey(item)
	return item.limit and (item.base.subType == "Timeless" and TIMELESS or item.title) or nil
end

return M
