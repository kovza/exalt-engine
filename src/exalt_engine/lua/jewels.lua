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
-- also grant". The jewel has those words in the game, and Path of Building's data says which mods they belong to, so such
-- a line gets them back, here and in a code that is scored as it is (M.mend). One that could just as well be the
-- line a corruption added (some resistances) stays as written, and counts once.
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

-- Put a line in a pool by its template, and one for passives in a radius by its template without those words too
-- (`words`: the ones it lacks).
local function addLine(pool, template, entry)
	pool[template] = pool[template] or {}
	table.insert(pool[template], entry)
	local kind, bare = template:match("^(%a+) passive skills in radius also grant (.+)$")
	if kind then
		pool[bare] = pool[bare] or {}
		table.insert(pool[bare], setmetatable({ words = kind:gsub("^%a", string.upper) .. " Passive Skills in Radius also grant " },
			{ __index = entry }))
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
			kept[#kept + 1] = { text = text, enchant = match.enchant, own = match.tags }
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

-- Which of a jewel's lines lack their "in Radius" words: { text -> the words }, and { text -> true } for those left as
-- written: its corruption could have added the line, or the value isn't one the mod can have. A line's numbers can be
-- ranges, as codes write them.
local function missingWords(texts, pool, corruption, corrupted, corruptions, loose)
	local words, either, odd, own = {}, {}, {}, 0
	local function any(entries, ranges, wide)
		local found, plain, mixed
		for _, mod in ipairs(entries or {}) do
			local lo, hi = {}, {}
			for i, range in ipairs(ranges) do
				lo[i], hi[i] = range.lo, range.hi
			end
			if fits(mod.ranges, lo, wide) and fits(mod.ranges, hi, wide) then
				plain = plain or not mod.words
				mixed = mixed or found and found.words ~= mod.words
				found = found or mod
			end
		end
		return found, not plain and not mixed and found and found.words or nil
	end
	for _, text in ipairs(texts) do
		local template, ranges = lines.poolTemplate(text)
		local mod, lacks = any(pool[template], ranges, loose)
		local added = corrupted and any(corruption[template], ranges, false)
		if added and not mod then
			own = own + 1
		elseif lacks then
			words[text], either[text] = lacks, added and true or nil
		elseif not mod and pool[template] then
			odd[text] = true
			for _, entry in ipairs(pool[template]) do
				odd[text] = odd[text] and entry.words and true or nil
			end
		end
	end
	for text in pairs(either) do
		if own >= corruptions then -- (its corruption's lines are others)
			either[text] = nil
		else
			words[text], odd[text] = nil, true
		end
	end
	return words, odd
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
			kept[#kept + 1] = { text = text, kind = match.type:lower(), desecrated = match.desecrated, tags = match.tags }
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

-- The Path of Building item for a jewel of the payload, the lines left out, and how many of the others lack their "in
-- Radius" words: given back, and left as written. nil and why when it can't be one.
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
	local kept, dropped, pool
	local out = { "Rarity: " .. tostring(spec.rarity) }
	if spec.rarity == "UNIQUE" then
		local unique = findUnique(j.name, j.base)
		if not unique then
			return nil, "Path of Building has no such unique jewel"
		end
		local own
		kept, dropped, own = checkUnique(spec, unique, corruption)
		pool = own.pool
		out[#out + 1], out[#out + 2] = unique.title, j.base
		out[#out + 1] = own.limit
		out[#out + 1] = own.radius
	elseif spec.rarity == "RARE" or spec.rarity == "MAGIC" then
		if base.subType == "Timeless" then
			return nil, "its base is only a unique's"
		end
		pool = rarePool(base, j.base)
		kept, dropped = checkRare(spec, pool, corruption)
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
	local words, asWritten = missingWords(spec.lines, pool, corruption, spec.corrupted, spec.corruptions,
		spec.corrupted and spec.rarity == "UNIQUE")
	local given, left = 0, 0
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
			given, left = given + (words[line.text] and 1 or 0), left + (asWritten[line.text] and 1 or 0)
			text = (words[line.text] or "") .. text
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
	return item, dropped, given, left
end

local ENTITIES = { lt = "<", gt = ">", amp = "&", apos = "'", quot = '"', ["#39"] = "'", ["#x27"] = "'" }

-- A line of an item as a code writes it: the spaces and tags before it, its text in the code and as it reads.
local function splitLine(line)
	local from = line:find("%S") or #line + 1
	local tags = line:match("^{[%w:,._%-{}]*}", from)
	from = from + (tags and #tags or 0)
	local text = line:sub(from):match("^.*%S") or ""
	return line:sub(1, from - 1), text, (text:gsub("&(#?%w+);", ENTITIES))
end

-- A code with the "in Radius" words back on its Time-Lost jewels, as M.make gives them to a kept one, and what was
-- done: { item id -> { name, given, left } }. Nothing else of the code changes.
function M.mend(xml)
	local done, parts, at = {}, {}, 1
	local function mendItem(open, body)
		local id = tonumber(open:match('%sid="(%d+)"') or open:match("%sid='(%d+)'"))
		local rarity, title, second
		for line in body:gmatch("[^\n]+") do
			local _, _, text = splitLine(line)
			if text ~= "" and second == nil then
				if not rarity then
					rarity = text:match("^Rarity: (%a+)$")
					rarity = rarity and rarity:upper()
				elseif not title then
					title = text
				else
					second = text
					break
				end
			end
		end
		-- (a magic jewel's base is in its name)
		local baseName = (rarity == "MAGIC" and title or second or ""):match(rarity == "MAGIC" and "Time%-Lost %a+" or "^Time%-Lost %a+")
		local base = baseName and jewelBase(baseName)
		if not id or not base or base.subType ~= "Radius" then
			return nil
		end
		local unique = (rarity == "UNIQUE" or rarity == "RELIC") and findUnique(title, baseName)
		if not unique and rarity ~= "RARE" and rarity ~= "MAGIC" then
			return nil
		end
		-- its mod lines, each with the tags before it; the first ones are its corruption's (and marked so)
		local texts, implicits = {}, 0
		local corrupted, twice = false, false
		for line in body:gmatch("[^\n]+") do
			local _, _, text = splitLine(line)
			texts[#texts + 1] = text
			corrupted, twice = corrupted or text == "Corrupted" or text == "Twice Corrupted", twice or text == "Twice Corrupted"
		end
		local words, asWritten = missingWords(texts, unique and uniqueLines(unique).pool or rarePool(base, baseName),
			corruptionPool(base, baseName), corrupted, twice and 2 or 1, corrupted and unique)
		local given, left = 0, 0
		body = body:gsub("[^\n]+", function(line)
			local tags, raw, text = splitLine(line)
			local n = text:match("^Implicits: (%d+)$")
			if n then
				implicits = tonumber(n)
				return nil
			elseif implicits > 0 then
				implicits = implicits - 1
				return nil
			elseif tags:find("{enchant}", 1, true) or tags:find("{disabled}", 1, true) then
				return nil
			end
			left = left + (asWritten[text] and 1 or 0)
			if words[text] then
				given = given + 1
				return tags .. words[text] .. raw
			end
		end)
		if given + left == 0 then
			return nil
		end
		done[id] = { name = unique and unique.title or rarity:lower() .. " " .. baseName, given = given, left = left }
		return body
	end
	-- (plain searches, one after the other: a stranger's code may be anything, and must not take long)
	while true do
		local first, name = xml:find("<Item[%s>]", at)
		local open = first and xml:find(">", name, true)
		if not open then
			break
		end
		local close = xml:sub(open - 1, open - 1) ~= "/" and xml:find("</Item>", open, true)
		if close == nil then
			break
		end
		local stop = close and close - 1 or open
		local body = close and mendItem(xml:sub(first, open), xml:sub(open + 1, stop))
		parts[#parts + 1] = xml:sub(at, body and open or stop)
		parts[#parts + 1] = body or nil
		at = stop + 1
	end
	parts[#parts + 1] = xml:sub(at)
	return table.concat(parts), done
end

-- What a result says about it, for some jewels at once ({ name, socket, given, left }). `scored`: the code itself is scored,
-- so Path of Building shows another number for it (playability.py: TREE_JEWELS_SAID knows that note by its start).
function M.wordsNotes(list, scored)
	local out = {}
	local function about(key)
		local names, count = {}, 0
		for _, j in ipairs(list) do
			if j[key] > 0 then
				names[#names + 1], count = string.format("'%s' (socket %s)", j.name, j.socket), count + j[key]
			end
		end
		return (scored and "Time-Lost jewel: " or "tree jewel ") .. table.concat(names, ", "), count
	end
	local who, given = about("given")
	if given > 0 then
		local one = given == 1
		out[1] = who .. string.format(": %d of its lines lack%s the words 'Small (or Notable) Passive Skills in Radius also grant' in "
			.. "%s code. The jewel has them in the game, so here %s for each such passive taken in its radius%s", given, one and "s" or "",
			scored and "the pasted" or "this", one and "it counts" or "they count", scored and string.format("; in that code Path of "
			.. "Building counts %s once, so it shows another number for it", one and "it" or "them") or "")
	end
	local whose, left = about("left")
	if left > 0 then
		local one = left == 1
		out[#out + 1] = whose .. string.format(": %d of its lines may lack the words '... Passive Skills in Radius also grant', but %s "
			.. "corruption could have added %s, or the value isn't one the jewel can roll. Left as written, so %s once", left,
			"its", one and "it" or "them", one and "it counts" or "they count")
	end
	return out
end

-- What a character can have only so many of: a jewel's name, or one word for every Timeless jewel.
function M.limitKey(item)
	return item.limit and (item.base.subType == "Timeless" and TIMELESS or item.title) or nil
end

return M
