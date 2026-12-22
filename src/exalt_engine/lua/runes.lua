-- Runes in item sockets, filled by one rule for every build (the optimizer picks which, lua/optimizer.lua).
--
-- The rule:
-- * Sockets: as many as an uncorrupted item gets with Artificer's Orbs: 2 on a two-handed weapon (staves,
--   bows, crossbows and talismans too) and on body armour, 1 on any other weapon, armour piece, shield or
--   focus. A unique that has its own sockets ("Has 3 Sockets", "Has 4 Augment Sockets", or sockets in its
--   data) keeps that number. Jewellery, quivers,
--   flasks and charms get none. A corruption's extra socket isn't counted.
-- * What goes in them: the common runes only (the families below), each at the best tier the character's
--   level allows (Perfect from level 50). Soul cores, named and legendary runes (Saqawal's, Aldur's...),
--   Warding runes, idols and abyssal eyes are left out: they're rare, or build-defining, so counting them
--   for one build and not another wouldn't be a fair test. A unique whose sockets take only soul cores gets
--   none (its sockets stay empty).
-- * Every socket is filled, and two sockets of an item may hold different runes.
--
-- Path of Building models runes fully (Data/ModRunes.lua, Item:UpdateRunes): what a rune gives depends on
-- the item it's in (a weapon, armour or a caster weapon), "per socket filled" uniques count them, and a
-- Shaman's bonded modifiers apply when the tree grants them.

local M = {}

M.FAMILIES = {
	"Adept", "Body", "Desert", "Glacial", "Inspiration", "Iron", "Mind", "Rebirth", "Resolve", "Robust", "Stone",
	"Storm", "Tempered", "Vision",
}
local TIERS = { "Perfect ", "Greater ", "", "Lesser " } -- best first
local SOUL_CORES_ONLY = "only soul cores can be socketed in this item"

local function runeData()
	return data and data.itemMods and data.itemMods.Runes or {}
end

-- A rune's entry for an item kind ("weapon", "armour", "caster", or a specific one like "wand"), if it does
-- something there.
local function entry(name, kind)
	local rune = kind and runeData()[name]
	local e = rune and rune[kind]
	if type(e) == "table" and e.type == "Rune" and (e[1] or (e.bonded and e.bonded[1])) then
		return e
	end
	return nil
end

local pools = {}

-- The rule's runes for a character level: each family's best tier the level allows, sorted by name.
function M.pool(level)
	level = math.max(1, math.floor(tonumber(level) or 1))
	if pools[level] then
		return pools[level]
	end
	local out = {}
	for _, family in ipairs(M.FAMILIES) do
		for _, tier in ipairs(TIERS) do
			local name = tier .. family .. " Rune"
			local rune = runeData()[name]
			if rune then
				local fits, req = false, 0
				for _, e in pairs(rune) do
					if type(e) == "table" and e.type == "Rune" then
						fits, req = true, math.max(req, tonumber(e.levelReq) or 0)
					end
				end
				if fits and req <= level then
					out[#out + 1] = name
					break
				end
			end
		end
	end
	table.sort(out)
	local set = {}
	for _, name in ipairs(out) do
		set[name] = true
	end
	pools[level] = { list = out, set = set }
	return pools[level]
end

local uniqueSockets = {}

-- The sockets a unique has of its own (its data's "Sockets:" line), not counting any it was given.
local function ownUniqueSockets(item)
	local title = item.title or item.name or ""
	if uniqueSockets[title] == nil then
		local count = 0
		local list = main and main.uniqueDB and main.uniqueDB.list or {}
		local keys = {}
		for key in pairs(list) do
			keys[#keys + 1] = key
		end
		table.sort(keys)
		for _, key in ipairs(keys) do
			local u = list[key]
			if u.title == title then
				count = tonumber(u.itemSocketCount) or 0
				break
			end
		end
		uniqueSockets[title] = count
	end
	return uniqueSockets[title]
end

-- The item's mod lines for the variant it has.
local function activeLines(item)
	local out = {}
	for _, list in ipairs({ item.explicitModLines or {}, item.implicitModLines or {} }) do
		for _, modLine in ipairs(list) do
			if type(modLine.line) == "string" and (not item.CheckModLineVariant or item:CheckModLineVariant(modLine)) then
				out[#out + 1] = modLine.line
			end
		end
	end
	return out
end

-- A unique's "Has 4 Augment Sockets" or "Has 3 Sockets" (Path of Building doesn't model the first).
local function statedSockets(item)
	local n = 0
	for _, line in ipairs(activeLines(item)) do
		local count = line:match("^Has (%d+) Augment Sockets$") or line:match("^Has (%d+) Sockets$")
		n = math.max(n, tonumber(count) or 0)
	end
	return n
end

local function takesSoulCoresOnly(item)
	for _, line in ipairs(activeLines(item)) do
		if line:lower():find(SOUL_CORES_ONLY, 1, true) then
			return true
		end
	end
	return false
end

-- How many sockets the rule gives an item, and why it gets none ("soul cores only"), worked out once (an item
-- copy carries it, as its own socket count changes with the runes put in).
function M.socketCap(item)
	if not item or not item.base then
		return 0
	end
	if item.exaltSocketCap then
		return item.exaltSocketCap, item.exaltSocketNote
	end
	local cap, note = 0, nil
	local unique = item.rarity == "UNIQUE" or item.rarity == "RELIC"
	local own = unique and math.max(ownUniqueSockets(item), statedSockets(item)) or 0
	if unique and takesSoulCoresOnly(item) then
		cap, note = 0, "soul cores only"
	elseif own > 0 then
		cap = own
	elseif (item.base.socketLimit or 0) > 0 or item.socketedAugmentTypeOverride then
		local twoHanded = item.base.tags and item.base.tags.twohand
		cap = (twoHanded or item.base.type == "Body Armour") and 2 or 1
	end
	item.exaltSocketCap, item.exaltSocketNote = cap, note
	return cap, note
end

-- The sockets a unique has of its own (Morior Invictus's 4, Atziri's Splendour's soul-core sockets), 0 for
-- any other item: an imported build's own runes and soul cores fill these, as it was built.
function M.ownSockets(item)
	if not item or not item.base or not (item.rarity == "UNIQUE" or item.rarity == "RELIC") then
		return 0
	end
	return math.max(ownUniqueSockets(item), statedSockets(item))
end

-- The rule's runes that do something in this item, sorted by name.
function M.candidates(item, level)
	local baseType, specificType = item:GetSocketedAugmentTypes()
	local out = {}
	for _, name in ipairs(M.pool(level).list) do
		if entry(name, baseType) or entry(name, specificType) then
			out[#out + 1] = name
		end
	end
	return out
end

-- How many runes the rule puts in an item: every socket, unless no common rune does anything there.
function M.expected(item, level)
	local cap = M.socketCap(item)
	return (cap > 0 and #M.candidates(item, level) > 0) and cap or 0
end

-- Does a rune name follow the rule at this level?
function M.inRule(name, level)
	return M.pool(level).set[name] == true
end

-- Put runes in an item, in place (as Path of Building's item editor does): exactly #names sockets.
function M.set(item, names)
	local cap, note = M.socketCap(item)
	item.sockets, item.runes = {}, {}
	for i, name in ipairs(names or {}) do
		item.sockets[i] = { group = i - 1 }
		item.runes[i] = name
	end
	item.itemSocketCount = #item.runes
	item:UpdateRunes()
	item:BuildAndParseRaw()
	item:BuildModList()
	item.exaltSocketCap, item.exaltSocketNote = cap, note
	return item
end

-- A copy of an item with these runes (the item itself isn't changed).
function M.with(item, names)
	local cap, note = M.socketCap(item)
	local copy = new("Item"):Item(item:BuildRaw())
	copy.exaltSocketCap, copy.exaltSocketNote = cap, note
	return M.set(copy, names)
end

-- The runes in an item, in socket order.
function M.of(item)
	local out = {}
	for i = 1, tonumber(item and item.itemSocketCount) or 0 do
		local name = item.runes and item.runes[i]
		if name and name ~= "None" then
			out[#out + 1] = name
		end
	end
	return out
end

-- Is this a socketable PoB knows (a rune, soul core, idol...)?
function M.known(name)
	return type(name) == "string" and runeData()[name] ~= nil
end

-- Is it a soul core (what a unique that takes only soul cores can hold)?
function M.isSoulCore(name)
	for _, e in pairs(type(name) == "string" and runeData()[name] or {}) do
		if type(e) == "table" and e.type == "SoulCore" then
			return true
		end
	end
	return false
end

return M
