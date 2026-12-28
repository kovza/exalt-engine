-- Catalysts of an imported build (build_format.py: catalysts, by slot; tree_jewels, each its own). A catalyst raises
-- a ring's, amulet's or jewel's mods of one kind; Path of Building does it from a mod line's tags, which a plain line
-- lacks. The tags are looked up here in Path of Building's mod data, never taken from a code.
--
-- * Rings and amulets, rare or unique, take one, and tree jewels (jewels.lua). No other item does here.
-- * A line whose value already is the game's raised one (`shown`: the code had no tags on it) isn't raised again.
-- * The most quality: 20, what the base itself adds (Breach Rings), 20 for the essence mod "+20% to Maximum Quality"
--   on a rare, and 10 on a piece a Vaal Catalysing Infuser was used on (`infused`: only as the code has it).
-- * A line whose text fits mods with different tags, where that decides whether it's raised, is left as it is and said.

local lines = require("mod_lines")

local M = {}

M.QUALITY = 20
local ESSENCE, INFUSED = 20, 10

M.SLOTS = { "Amulet", "Ring 1", "Ring 2" }

-- In Path of Building's order (Item.lua catalystList, catalystTags).
local LIST = {
	{ "Flesh", "life" }, { "Neural", "mana" }, { "Carapace", "defences", "armour", "evasion", "energy_shield" },
	{ "Uul-Netol's", "physical" }, { "Xoph's", "fire" }, { "Tul's", "cold" }, { "Esh's", "lightning" },
	{ "Chayula's", "chaos" }, { "Reaver", "attack" }, { "Sibilant", "caster" }, { "Skittering", "speed" },
	{ "Adaptive", "attribute" }, { "Necrotic", "minion" },
}
local KINDS = {}
for index, entry in ipairs(LIST) do
	KINDS[entry[1]] = { index = index, tags = {} }
	for i = 2, #entry do
		KINDS[entry[1]].tags[entry[i]] = true
	end
end

function M.known(kind)
	return type(kind) == "string" and KINDS[kind] ~= nil
end

-- Whether a catalyst of this kind raises a mod with these tags.
function M.raises(kind, tags)
	for _, tag in ipairs(tags or {}) do
		if KINDS[kind].tags[tag] then
			return true
		end
	end
	return false
end

-- { line template -> { { mod, ranges } } }, from every mod a ring or amulet could have.
local pool
local function modsFor(template)
	if not pool then
		pool = {}
		for _, source in ipairs({ "Item", "Desecrated", "Exclusive" }) do
			local ids = {}
			for id in pairs(data.itemMods[source]) do
				ids[#ids + 1] = id
			end
			table.sort(ids)
			for _, id in ipairs(ids) do
				for _, text in ipairs(data.itemMods[source][id]) do
					local key, ranges = lines.poolTemplate(text)
					pool[key] = pool[key] or {}
					table.insert(pool[key], { mod = data.itemMods[source][id], ranges = ranges })
				end
			end
		end
	end
	return pool[template] or {}
end

local function rolls(base, mod)
	for i, key in ipairs(mod.weightKey or {}) do
		if base.tags[key] then
			return (mod.weightVal[i] or 0) > 0
		end
	end
	return false
end

local function fits(ranges, values)
	for i, range in ipairs(ranges) do
		if not values[i] or values[i] < range.lo - 1e-9 or values[i] > range.hi + 1e-9 then
			return false
		end
	end
	return true
end

local function having(list, test)
	local out = {}
	for _, entry in ipairs(list) do
		if test(entry) then
			out[#out + 1] = entry
		end
	end
	return #out > 0 and out or list
end

-- The tags of an explicit line on this base: those of the mods the base rolls, else of any mod whose values it fits. Nil
-- when it's no known mod; nil and true when the mods it could be disagree on whether this kind raises it.
local function tagsOf(line, base, kind)
	local template, values = lines.lineTemplate(line)
	local list = having(modsFor(template), function(e) return rolls(base, e.mod) end)
	list = having(list, function(e) return fits(e.ranges, values) end)
	if not list[1] then
		return nil
	end
	local raised = M.raises(kind, list[1].mod.modTags)
	for _, entry in ipairs(list) do
		if M.raises(kind, entry.mod.modTags) ~= raised then
			return nil, true
		end
	end
	return list[1].mod.modTags
end

-- The most quality a ring or amulet can have.
local function most(item, infused)
	local total = M.QUALITY + (infused and INFUSED or 0)
	for _, line in ipairs(item.base.implicitLines or {}) do
		total = total + (tonumber(line:match("(%d+)%% to Maximum Quality$")) or 0)
	end
	if item.rarity == "RARE" then
		for _, modLine in ipairs(item.explicitModLines) do
			if modLine.line:match("^%+?20%% to Maximum Quality$") then
				return total + ESSENCE
			end
		end
	end
	return total
end

function M.takes(item)
	return item ~= nil and item.base ~= nil and (item.base.type == "Ring" or item.base.type == "Amulet")
end

-- Give a ring or amulet its catalyst, in place. c: { kind, quality, infused?, shown? = { lines } }. Returns the quality it
-- counts with and the lines that couldn't be told apart; nil when the item takes none.
function M.apply(item, c)
	if not M.takes(item) or not M.known(c.kind) then
		return nil
	end
	local quality = math.max(0, math.min(math.floor(tonumber(c.quality) or 0), most(item, c.infused == true)))
	if quality == 0 then
		return nil
	end
	local unsure = {}
	if item.rarity == "RARE" then -- (a unique's own lines have their tags)
		local shown, own = {}, {}
		for _, line in ipairs(type(c.shown) == "table" and c.shown or {}) do
			shown[line] = (shown[line] or 0) + 1
		end
		for i, line in ipairs(item.base.implicitLines or {}) do
			own[(lines.poolTemplate((line:gsub("{[^}]*}", ""))))] = (item.base.implicitModTypes or {})[i]
		end
		for _, list in ipairs({ item.implicitModLines, item.explicitModLines }) do
			for _, modLine in ipairs(list) do
				local tags, doubt
				if (shown[modLine.line] or 0) > 0 then
					shown[modLine.line] = shown[modLine.line] - 1
				elseif list == item.implicitModLines then
					local template = lines.lineTemplate(modLine.line)
					tags, own[template] = own[template], nil
				else
					tags, doubt = tagsOf(modLine.line, item.base, c.kind)
				end
				if doubt then
					unsure[#unsure + 1] = modLine.line
				end
				modLine.modTags = { unpack(tags or {}) }
			end
		end
	end
	item.catalyst, item.catalystQuality = KINDS[c.kind].index, quality
	item:BuildAndParseRaw()
	item:BuildModList()
	return quality, unsure
end

-- The catalyst an item of a pasted code has, for a piece re-rolled in its slot. Nil when it has none.
function M.of(item)
	local entry = M.takes(item) and LIST[tonumber(item.catalyst) or 0]
	return entry and { kind = entry[1], quality = tonumber(item.catalystQuality) or M.QUALITY } or nil
end

-- The same catalyst on another piece: what only the piece it was on had is gone and, with `item` (the new piece),
-- its quality is one that piece can have.
function M.moved(c, item)
	local out = { slot = c.slot, kind = c.kind, quality = c.quality, shown = c.shown }
	if item and M.takes(item) then
		out.quality = math.min(c.quality, most(item, false))
		local has, shown = {}, {}
		for _, list in ipairs({ item.implicitModLines, item.explicitModLines }) do
			for _, modLine in ipairs(list) do
				has[modLine.line] = true
			end
		end
		for _, line in ipairs(c.shown or {}) do
			if has[line] then
				shown[#shown + 1] = line
			end
		end
		out.shown = #shown > 0 and shown or nil
	end
	return out
end

return M
