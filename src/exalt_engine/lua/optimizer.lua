-- Exalt Engine build optimizer, run inside headless Path of Building by driver.lua.
--
-- optimize(payload, options, ctx):
--   1. assembles the build exactly as the "score" op does (ctx.assemble),
--   2. checks every rare item's explicit mods against the mods that can roll on its base (the
--      values of a mod must all fit one tier), and its implicits against the base's own,
--   3. fills the free affixes of the rares (and new rares in empty armour/jewellery slots)
--      greedily with PoB's fast what-if calculator,
--   4. tunes the main skill's supports (coordinate ascent, beam of `top_n`),
--   5. rebuilds every variant from a driver payload, so a variant scores the same
--      through the normal "score" op,
--   6. rolls the free affixes once more, the last piece first (M.rollAgain), and scores that gear's variants
--      beside the first ones when it's better (M.choose).
-- conditions(config, ctx): for each config option the build sets, whether the calc uses it
-- and what in the build could grant it.
--
-- Everything here is deterministic: tables are walked in sorted order and ties break by name.
local M = {}
local manaSustain = require("mana_sustain")
local weaponSet = require("weapon_set")
local totem = require("totem")
local runes = require("runes")
local quality = require("quality")
local catalyst = require("catalyst")
local lineTemplates = require("mod_lines")

-- Paying for the main skill's mana may cost this share of the damage at most (opts.sustain_max_loss). On 13 of
-- the league's popular builds it cost 0-8%, and then 36%, 40% and 99%. The three that lost that much have mana
-- Path of Building doesn't count (a mark's leech, mana remnants) or lose most of what the build does.
M.SUSTAIN_MAX_LOSS = 0.3

local m_floor, m_max, m_min, m_abs = math.floor, math.max, math.min, math.abs
local t_insert, t_remove, t_sort, t_concat = table.insert, table.remove, table.sort, table.concat
local clock = os.clock

-- Slots whose item takes runes (driver.lua's SOCKET_SLOTS), in the order they're filled.
local SOCKET_SLOTS = { "Weapon 1", "Weapon 2", "Helmet", "Body Armour", "Gloves", "Boots" }
-- The runes in the live build, by slot (runes.lua's rule; the optimizer picks them), and the character level
-- that sets their tier. Set by M.optimize.
local liveRunes, runeLevel = {}, 90
-- The build's catalysts by slot (catalyst.lua): a ring or amulet in the slot has its kind, re-rolled or new too.
local liveCatalysts = {}
-- Slots the optimizer may put a new rare in (no weapons, flasks or charms).
local FILL_SLOTS = { "Helmet", "Body Armour", "Gloves", "Boots", "Amulet", "Ring 1", "Ring 2", "Belt" }
local SLOT_BASE_TYPE = {
	Helmet = "Helmet", ["Body Armour"] = "Body Armour", Gloves = "Gloves", Boots = "Boots",
	Amulet = "Amulet", ["Ring 1"] = "Ring", ["Ring 2"] = "Ring", Belt = "Belt",
}
-- Slots a CandidateBuild item may name (build_format.ITEM_SLOTS), minus swap, flask and charm slots.
local EDITABLE_SLOTS = {
	["Weapon 1"] = true, ["Weapon 2"] = true, Helmet = true, ["Body Armour"] = true, Gloves = true,
	Boots = true, Amulet = true, ["Ring 1"] = true, ["Ring 2"] = true, Belt = true,
}
local ARMOUR_TAG = { strength = "str_armour", dexterity = "dex_armour", intelligence = "int_armour" }
local ATTRIBUTE_BY_STAT = { Str = "strength", Dex = "dexterity", Int = "intelligence" }
local DEFAULT_ITEM_NAME = "Exalt Engine Target" -- ItemSpec.to_driver's name for an unnamed rare
local AFFIX_LIMIT = 3 -- prefixes and suffixes on a normal rare
local ELEMENTS = { "Fire", "Cold", "Lightning" }
-- Gem names CandidateBuild accepts (build_format._GEM_NAME).
local GEM_NAME_PATTERN = "^[A-Za-z][A-Za-z ':%-]*$"

---------------------------------------------------------------------------
-- Small helpers
---------------------------------------------------------------------------

local function sortedKeys(t)
	local keys = {}
	for k in pairs(t) do
		keys[#keys + 1] = k
	end
	t_sort(keys, function(a, b)
		if type(a) == type(b) then
			return a < b
		end
		return type(a) < type(b)
	end)
	return keys
end

local function object(t)
	-- dkjson writes an empty table as []; mark tables that are JSON objects.
	return setmetatable(t or {}, { __jsontype = "object" })
end

local function trim(s)
	return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function splitLines(s)
	local out = {}
	for line in (s .. "\n"):gmatch("([^\n]*)\n") do
		out[#out + 1] = line
	end
	return out
end

local function ordinal(n)
	local suffix = ({ "st", "nd", "rd" })[n] or "th"
	if n % 100 >= 11 and n % 100 <= 13 then
		suffix = "th"
	end
	return n .. suffix
end

local decimals, poolTemplate, lineTemplate = lineTemplates.decimals, lineTemplates.poolTemplate, lineTemplates.lineTemplate

local function formatNumber(v, dec)
	if dec == 0 then
		return string.format("%d", v)
	end
	local s = string.format("%." .. dec .. "f", v):gsub("0+$", ""):gsub("%.$", "")
	return s
end

-- A concrete line from a pool line: each range rolled at "mid" (rounded down) or "max".
local function rollLine(line, roll)
	return (line:gsub("%((%-?%d+%.?%d*)%-(%-?%d+%.?%d*)%)", function(a, b)
		local lo, hi = tonumber(a), tonumber(b)
		if lo > hi then
			lo, hi = hi, lo
		end
		local dec = m_max(decimals(a), decimals(b))
		local v
		if roll == "max" then
			v = hi
		else
			local scale = 10 ^ dec
			local mid = (lo + hi) / 2
			-- The game rounds a mid roll down (towards zero for negative values).
			v = (mid >= 0 and m_floor(mid * scale + 1e-9) or -m_floor(-mid * scale + 1e-9)) / scale
		end
		return formatNumber(v, dec)
	end))
end

---------------------------------------------------------------------------
-- Mod pools per base
---------------------------------------------------------------------------

local poolCache = {}

local function unparsedLines(item)
	local lines = {}
	for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {} }) do
		for _, modLine in ipairs(list) do
			if modLine.extra then
				lines[#lines + 1] = modLine.line
			end
		end
	end
	return lines
end

-- Base tags that only special crafting gives (the Genesis tree), not a normal roll.
local function specialTag(key)
	return key:match("^genesis_tree") ~= nil
end

-- PoB's Item:GetModSpawnWeight, ignoring special-crafting tags.
local function spawnWeight(item, mod)
	local tags = item.base.tags
	local weight = 0
	for i, key in ipairs(mod.weightKey) do
		if tags[key] and not specialTag(key) then
			weight = mod.weightVal[i] or 0
			break
		end
	end
	for i, key in ipairs(mod.weightMultiplierKey or {}) do
		if tags[key] and not specialTag(key) then
			weight = weight * (mod.weightMultiplierVal[i] or 100) / 100
			break
		end
	end
	return weight
end

-- Every prefix/suffix that can roll on a base: entries grouped by mod group and by line template.
local function basePool(baseName)
	if poolCache[baseName] then
		return poolCache[baseName]
	end
	local probe = new("Item"):Item("Rarity: RARE\nProbe\n" .. baseName)
	if not probe.base then
		poolCache[baseName] = false
		return false
	end
	local pool = { base = probe.base, groups = {}, byTemplate = {}, groupNames = {} }
	for _, modId in ipairs(sortedKeys(probe.affixes or {})) do
		local mod = probe.affixes[modId]
		if (mod.type == "Prefix" or mod.type == "Suffix") and mod[1] and type(mod.weightKey) == "table"
			and type(mod.weightVal) == "table" and spawnWeight(probe, mod) > 0 then
			local entry = { id = modId, mod = mod, type = mod.type, group = mod.group or modId, level = mod.level or 1, lines = {} }
			for i, line in ipairs(mod) do
				local tpl, ranges = poolTemplate(line)
				entry.lines[i] = { text = line, template = tpl, ranges = ranges }
				pool.byTemplate[tpl] = pool.byTemplate[tpl] or {}
				t_insert(pool.byTemplate[tpl], { entry = entry, line = i })
			end
			if not pool.groups[entry.group] then
				pool.groups[entry.group] = {}
				pool.groupNames[#pool.groupNames + 1] = entry.group
			end
			t_insert(pool.groups[entry.group], entry)
		end
	end
	t_sort(pool.groupNames)
	for _, list in pairs(pool.groups) do
		t_sort(list, function(a, b)
			if a.level ~= b.level then
				return a.level > b.level
			end
			return a.id < b.id
		end)
	end
	poolCache[baseName] = pool
	return pool
end

-- Best tier of a group an item of this level can roll (entries are sorted best first).
local function bestTier(pool, group, itemLevel)
	for _, entry in ipairs(pool.groups[group] or {}) do
		if entry.level <= itemLevel then
			return entry
		end
	end
end

---------------------------------------------------------------------------
-- Rare items: the text format of build_format.ItemSpec.to_driver
---------------------------------------------------------------------------

-- {name, baseName, implicits, lines} from an ItemSpec raw, or nil if it isn't one.
local function parseSpecRaw(raw)
	if type(raw) ~= "string" then
		return nil
	end
	local lines = splitLines(raw)
	if lines[1] ~= "Rarity: RARE" or not lines[3] then
		return nil
	end
	local count = tonumber((lines[4] or ""):match("^Implicits: (%d+)$"))
	if not count then
		return nil
	end
	local r = { name = lines[2], baseName = lines[3], implicits = {}, lines = {} }
	for i = 5, 4 + count do
		r.implicits[#r.implicits + 1] = lines[i]
	end
	for i = 5 + count, #lines do
		if lines[i] ~= "" then
			r.lines[#r.lines + 1] = lines[i]
		end
	end
	return r
end

local function modLines(r, extra)
	local out = {}
	for _, mod in ipairs(r.mods) do
		for _, line in ipairs(mod.lines) do
			out[#out + 1] = line
		end
	end
	if extra then
		for _, line in ipairs(extra.lines) do
			out[#out + 1] = line
		end
	end
	return out
end

-- Same text as ItemSpec(name, base, implicits, mods).to_driver()["raw"].
local function rareRaw(r, extra)
	local lines = { "Rarity: RARE", r.name or DEFAULT_ITEM_NAME, r.baseName, "Implicits: " .. #r.implicits }
	for _, line in ipairs(r.implicits) do
		lines[#lines + 1] = line
	end
	for _, line in ipairs(modLines(r, extra)) do
		lines[#lines + 1] = line
	end
	return t_concat(lines, "\n")
end

-- Lines in `a` that `b` doesn't have, counting repeats, in a's order.
local function linesMissing(a, b)
	local count = {}
	for _, line in ipairs(b) do
		count[line] = (count[line] or 0) + 1
	end
	local out = {}
	for _, line in ipairs(a) do
		if (count[line] or 0) > 0 then
			count[line] = count[line] - 1
		else
			out[#out + 1] = line
		end
	end
	return out
end

-- Does the variant change this rare? New rares always do; an input rare does when its explicit
-- lines differ from the build's (in any order).
local function isChanged(r)
	if r.dropped then
		return false
	end
	if not r.index then
		return true
	end
	local lines = modLines(r)
	return #lines ~= #r.inputLines or #linesMissing(lines, r.inputLines) > 0
		or #r.implicits ~= #r.inputImplicits or #linesMissing(r.implicits, r.inputImplicits) > 0
end

-- The rare as a PoB item, with the runes its slot has in the live build (or `names`, when given) and its slot's catalyst.
local function makeItem(r, extra, names)
	local item = new("Item"):Item(rareRaw(r, extra))
	quality.apply(item):BuildModList()
	names = names or (r.slot and liveRunes[r.slot])
	if names and #names > 0 then
		runes.set(item, names)
	end
	local c = r.slot and liveCatalysts[r.slot]
	if c then
		catalyst.apply(item, (extra or isChanged(r)) and catalyst.moved(c) or c)
	end
	return item
end

local function affixCount(r, kind)
	local n = 0
	for _, mod in ipairs(r.mods) do
		if mod.type == kind then
			n = n + 1
		end
	end
	return n
end

---------------------------------------------------------------------------
-- Validation of the AI's explicit mods
---------------------------------------------------------------------------

-- Are all values inside their ranges (one {lo, hi} per value, in order)?
local function valuesFit(ranges, values)
	for j, v in ipairs(values) do
		local range = ranges[j]
		if not range or v < range.lo - 1e-9 or v > range.hi + 1e-9 then
			return false
		end
	end
	return true
end

-- Tiers of a group (entries whose line `lineIndex` reads like the line) that can hold every value
-- of the line: one tier must allow all of them, e.g. both numbers of "Adds X to Y".
-- Returns the set of fitting entry ids, or nil, reason, rank.
local function checkValues(tiers, lineIndex, values, itemLevel)
	local allowed = {}
	local minLevel
	for _, entry in ipairs(tiers) do
		minLevel = minLevel and m_min(minLevel, entry.level) or entry.level
		if entry.level <= itemLevel then
			allowed[#allowed + 1] = entry
		end
	end
	if #allowed == 0 then
		return nil, string.format("needs item level %d", minLevel or 0), 2
	end
	local fits, any = {}, false
	for _, entry in ipairs(allowed) do
		if valuesFit(entry.lines[lineIndex].ranges, values) then
			fits[entry.id] = true
			any = true
		end
	end
	if any then
		return fits
	end
	for j, v in ipairs(values) do
		local hi, lo
		for _, entry in ipairs(allowed) do
			local range = entry.lines[lineIndex].ranges[j]
			hi = hi and m_max(hi, range.hi) or range.hi
		end
		for _, entry in ipairs(tiers) do
			local range = entry.lines[lineIndex].ranges[j]
			lo = lo and m_min(lo, range.lo) or range.lo
		end
		if hi and v > hi + 1e-9 then
			return nil, string.format("value above the best tier for item level %d", itemLevel), 3
		end
		if lo and v < lo - 1e-9 then
			return nil, "value below the lowest tier", 3
		end
	end
	return nil, string.format("value not on any single tier for item level %d", itemLevel), 3
end

local function intersect(a, b)
	local out, any = {}, false
	for id in pairs(a) do
		if b[id] then
			out[id] = true
			any = true
		end
	end
	return any and out or nil
end

-- The ways one line can be read as a pool mod: {group, line, type, hybrid, tiers}, plain mods
-- first; tiers is the set of entry ids that can hold the line's values. With none, also the reason.
local function lineOptions(pool, line, itemLevel)
	local tpl, values = lineTemplate(line)
	local matches = pool.byTemplate[tpl]
	if not matches then
		return {}, "no such mod for this base"
	end
	local options, seen = {}, {}
	local bestReason, bestRank = "no such mod for this base", 0
	for _, m in ipairs(matches) do
		local key = m.entry.group .. "\0" .. m.line
		if not seen[key] then
			seen[key] = true
			local tiers = {}
			for _, entry in ipairs(pool.groups[m.entry.group]) do
				if entry.lines[m.line] and entry.lines[m.line].template == tpl then
					tiers[#tiers + 1] = entry
				end
			end
			local fits, reason, rank = checkValues(tiers, m.line, values, itemLevel)
			if fits then
				options[#options + 1] = {
					group = m.entry.group, line = m.line, type = m.entry.type, hybrid = #m.entry.lines > 1, tiers = fits,
				}
			elseif rank > bestRank then
				bestReason, bestRank = reason, rank
			end
		end
	end
	t_sort(options, function(a, b)
		if a.hybrid ~= b.hybrid then
			return not a.hybrid
		end
		if a.group ~= b.group then
			return a.group < b.group
		end
		return a.line < b.line
	end)
	return options, bestReason
end

-- Split a rare's lines into accepted mods (one per group, at most 3 prefixes and 3 suffixes)
-- and invalid lines with a reason. The lines of a hybrid mod count as one affix.
-- Searches all readings for the one that keeps the most lines (earlier lines first), so the
-- order of the lines doesn't matter.
local function validateRare(r, pool, itemLevel)
	local n = #r.lines
	local lines = {}
	for i, line in ipairs(r.lines) do
		local options, reason = lineOptions(pool, line, itemLevel)
		lines[i] = { text = line, options = options, reason = reason }
	end
	local used, counts, assign = {}, { Prefix = 0, Suffix = 0 }, {}
	local best, bestCount, bestPattern
	local budget = 50000 -- search nodes; plenty for the 12 lines an ItemSpec may have
	local function dfs(i, accepted, pattern)
		budget = budget - 1
		if budget < 0 or (bestCount and accepted + (n - i + 1) < bestCount) then
			return
		end
		if i > n then
			if not bestCount or accepted > bestCount or (accepted == bestCount and pattern > bestPattern) then
				best, bestCount, bestPattern = {}, accepted, pattern
				for k = 1, n do
					best[k] = assign[k]
				end
			end
			return
		end
		for _, o in ipairs(lines[i].options) do
			local u = used[o.group]
			if u then
				-- Another line of the same hybrid: one tier must hold the values of all its lines.
				local tiers = o.hybrid and u.type == o.type and not u.lines[o.line] and intersect(u.tiers, o.tiers)
				if tiers then
					local saved = u.tiers
					u.lines[o.line], u.tiers = true, tiers
					assign[i] = o
					dfs(i + 1, accepted + 1, pattern .. "1")
					assign[i] = nil
					u.lines[o.line], u.tiers = nil, saved
				end
			elseif counts[o.type] < AFFIX_LIMIT then
				used[o.group] = { type = o.type, lines = { [o.line] = true }, tiers = o.tiers }
				counts[o.type] = counts[o.type] + 1
				assign[i] = o
				dfs(i + 1, accepted + 1, pattern .. "1")
				assign[i] = nil
				counts[o.type] = counts[o.type] - 1
				used[o.group] = nil
			end
		end
		dfs(i + 1, accepted, pattern .. "0")
	end
	dfs(1, 0, "")
	best = best or {}

	local mods, invalid, byGroup, final = {}, {}, {}, { Prefix = 0, Suffix = 0 }
	local groupLines = {} -- group -> which of its lines the item has
	for i = 1, n do
		local o = best[i]
		if o then
			local mod = byGroup[o.group]
			if not mod then
				mod = { lines = {}, type = o.type, group = o.group, locked = true }
				byGroup[o.group] = mod
				mods[#mods + 1] = mod
				final[o.type] = final[o.type] + 1
				groupLines[o.group] = {}
			end
			groupLines[o.group][o.line] = true
			t_insert(mod.lines, lines[i].text)
		end
	end
	for i = 1, n do
		if not best[i] then
			local reason = lines[i].reason
			local options = lines[i].options
			if #options > 0 then
				-- A valid mod that doesn't fit: a line of a hybrid already there whose values no
				-- single tier holds together with the others, its kind is taken, or no room is left.
				local mixed, free
				for _, o in ipairs(options) do
					local mod = byGroup[o.group]
					if mod and o.hybrid and mod.type == o.type and not groupLines[o.group][o.line] then
						mixed = mixed or o
					elseif not mod then
						free = free or o
					end
				end
				if mixed then
					reason = string.format("value not on any single tier for item level %d", itemLevel)
				elseif free then
					reason = ordinal(final[free.type] + 1) .. " " .. free.type:lower()
				else
					reason = "only one mod of this kind per item (" .. options[1].group .. ")"
				end
			end
			invalid[#invalid + 1] = { line = lines[i].text, reason = reason }
		end
	end
	return mods, invalid
end

---------------------------------------------------------------------------
-- Implicits: only the base's own, within its ranges
---------------------------------------------------------------------------

local implicitCache = {}

-- The base's implicit lines as templates, each with the line a fresh item gets: rolled like a
-- fill, or nil for lines the optimizer never adds (granted skills, which PoB gives from the base
-- anyway; variant-tagged lines; lines PoB can't parse, which would only add a warning).
local function baseImplicitInfo(base, roll)
	local key = tostring(base.id or base.name) .. "|" .. roll
	if implicitCache[key] then
		return implicitCache[key]
	end
	local info = {}
	for _, line in ipairs(base.implicitLines or {}) do
		local tpl, ranges = poolTemplate((line:gsub("{[^}]*}", "")))
		local default
		if not line:find("[{}]") and not line:match("^Grants Skill") then
			default = rollLine(line, roll)
			local probe = makeItem({ baseName = base.name, implicits = { default }, mods = {} })
			if #unparsedLines(probe) > 0 then
				default = nil
			end
		end
		info[#info + 1] = { text = line, template = tpl, ranges = ranges, default = default }
	end
	implicitCache[key] = info
	return info
end

-- The implicits an item on `base` keeps: the given lines that are one of the base's implicits
-- with values in its ranges (in the given order), then the base's other implicits, rolled.
-- Returns final lines and the invalid ones {line, reason}.
local function validateImplicits(given, base, roll)
	local info = baseImplicitInfo(base, roll)
	local used, final, invalid = {}, {}, {}
	for _, line in ipairs(given) do
		local tpl, values = lineTemplate(line)
		local match, outOfRange
		for k, imp in ipairs(info) do
			if not used[k] and imp.template == tpl then
				if valuesFit(imp.ranges, values) then
					match = k
					break
				end
				outOfRange = outOfRange or imp
			end
		end
		if match then
			used[match] = true
			final[#final + 1] = line
		elseif outOfRange then
			invalid[#invalid + 1] = { line = line, reason = "implicit value outside this base's range: " .. outOfRange.text }
		else
			invalid[#invalid + 1] = { line = line, reason = "not this base's implicit" }
		end
	end
	for k, imp in ipairs(info) do
		if not used[k] and imp.default then
			final[#final + 1] = imp.default
		end
	end
	return final, invalid
end

---------------------------------------------------------------------------
-- Candidate affixes for filling
---------------------------------------------------------------------------

local candidateCache = {}

-- Best tier of every group as concrete lines, minus mods PoB can't parse. Sorted by group.
local function fillCandidates(baseName, itemLevel, roll)
	local key = baseName .. "|" .. itemLevel .. "|" .. roll
	if candidateCache[key] then
		return candidateCache[key]
	end
	local pool = basePool(baseName)
	local list = {}
	if pool then
		for _, group in ipairs(pool.groupNames) do
			local entry = bestTier(pool, group, itemLevel)
			if entry then
				local cand = { group = group, type = entry.type, id = entry.id, lines = {} }
				for i, line in ipairs(entry.mod) do
					cand.lines[i] = rollLine(line, roll)
				end
				local probe = makeItem({ baseName = baseName, implicits = {}, mods = {} }, cand)
				if #unparsedLines(probe) == 0 then
					list[#list + 1] = cand
				end
			end
		end
	end
	candidateCache[key] = list
	return list
end

---------------------------------------------------------------------------
-- Objective: lexicographic (requirement deficit, constraint deficit, sustain, objective, TotalEHP)
---------------------------------------------------------------------------

-- How far the build is from being playable: unmet attribute requirements, the main skill's mana
-- cost above the mana free to pay it, and spirit or mana reserved beyond what there is. A gear change
-- that strips the mana a skill needs is worse than any damage it adds.
local REQUIREMENTS = { "Str", "Dex", "Int", "cost", "Spirit" }

-- What the build is short of, for each requirement.
local function shortOf(out)
	local short = {}
	for _, attr in ipairs({ "Str", "Dex", "Int" }) do
		local req = out["Req" .. attr]
		short[attr] = type(req) == "number" and m_max(0, req - (out[attr] or 0)) or 0
	end
	-- ManaCostPayablePool is set in every calculation mode (Eldritch Battery's energy shield included)
	local cost = out.ManaCost
	if type(cost) == "number" and cost > 0 then
		short.cost = m_max(0, cost - (out.ManaCostPayablePool or out.ManaUnreserved or 0))
	else
		short.cost = m_max(0, -(out.ManaUnreserved or 0))
	end
	short.Spirit = m_max(0, -(out.SpiritUnreserved or 0))
	return short
end

-- allowed: what the build may be short of, for each requirement (a player's own build: what it already is).
local function requirementDeficit(out, allowed)
	local total, short = 0, shortOf(out)
	for _, kind in ipairs(REQUIREMENTS) do
		total = total + (allowed and m_max(0, short[kind] - allowed[kind] - 1e-3) or short[kind])
	end
	return total
end

local function constraintDeficit(out, c)
	local total = 0
	if c.cap_elemental_res then
		for _, elem in ipairs(ELEMENTS) do
			total = total + m_max(0, out["Missing" .. elem .. "Resist"] or 0)
		end
	end
	if c.min_life then
		total = total + m_max(0, c.min_life - (out.Life or 0))
	end
	if c.min_es then
		total = total + m_max(0, c.min_es - (out.EnergyShield or 0))
	end
	return total
end

-- Rounded to 1e-4, so float noise can't decide a comparison and comparisons stay exact
-- (and therefore a consistent order for table.sort).
local function finite(v)
	if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
		return m_floor(v * 10000 + 0.5) / 10000
	end
	return 0
end

-- The same for what several totems lack (totem.lua forTotems), a share of what they need: a hundredth of a mana a second,
-- the least that counts for one totem, is about SHARE_STEP of it.
local SHARE_STEP = 0.00005
local function finiteShare(v)
	return m_floor(v * 1e7 + 0.5) / 1e7
end

-- The main skill's mana shortfall a second (mana_sustain.lua: cost against regeneration, leech and one mana
-- flask), 0 when it's within the tolerance or the skill costs no mana.
local function sustainDeficit(out)
	local s = type(out.ExaltManaSustain) == "table" and out.ExaltManaSustain or nil
	local d = s and tonumber(s.deficit) or 0
	return d > manaSustain.TOLERANCE and d or 0
end

-- opts.sustain: nil, the shortfall doesn't count (the damage search); "deficit", a smaller shortfall comes
-- first (the sustain fix); "flag", a build that sustains beats one that doesn't (ranking the variants); "cap", only
-- a shortfall over opts.allowed_deficit counts (supports on a player's own build).
-- "totems" pays for opts.totems totems at once: the shortfall is what they lack, as a share, and the damage what they deal
-- together. "cap" with opts.totems also counts what they lack over opts.allowed_share.
-- key.deficit is the shortfall whatever the mode (not compared): one totem's, but for "totems".
local function makeKey(out, opts)
	local deficit = finite(sustainDeficit(out))
	local sustain = 0
	if opts.sustain == "deficit" then
		sustain = deficit
	elseif opts.sustain == "flag" then
		sustain = deficit > 0 and 1 or 0
	elseif opts.sustain == "cap" then
		sustain = finite(m_max(0, deficit - opts.allowed_deficit - 1e-3))
		if opts.totems then
			local all = totem.forTotems(out, opts.totems, manaSustain.TOLERANCE)
			sustain = sustain + finiteShare(m_max(0, (all and all.share or 1) - opts.allowed_share))
		end
	end
	local objective = out[opts.objective]
	if opts.sustain == "totems" then
		local all = totem.forTotems(out, opts.totems, manaSustain.TOLERANCE, opts.totem_needs)
		-- (never rounded to nothing: any shortfall is one)
		deficit = all and (all.paid and 0 or m_max(1e-7, finiteShare(all.share))) or 1
		sustain, objective = deficit, all and all.total or objective
	end
	return {
		-- (a version in which the build's totem can't use the main skill any more is another build: last of all)
		finite(requirementDeficit(out, opts.allowed_short))
			+ (opts.totem and not (type(out.ExaltTotem) == "table" and out.ExaltTotem.held) and 1e9 or 0),
		finite(constraintDeficit(out, opts.constraints)),
		sustain,
		finite(objective),
		finite(out.TotalEHP),
		deficit = deficit,
	}
end

-- Is key a strictly better than key b? Smaller deficits first, then bigger objective and EHP.
local function better(a, b)
	if not b then
		return true
	end
	for i = 1, 3 do
		if a[i] ~= b[i] then
			return a[i] < b[i]
		end
	end
	for i = 4, 5 do
		if a[i] ~= b[i] then
			return a[i] > b[i]
		end
	end
	return false
end

local function constraintReport(out, c)
	local report = object()
	local met = true
	local function add(name, value, target)
		local ok = (value or 0) >= target
		report[name] = { value = value, target = target, met = ok }
		met = met and ok
	end
	if c.cap_elemental_res then
		for _, elem in ipairs(ELEMENTS) do
			local value = out[elem .. "Resist"] or 0
			add(elem:lower() .. "_resistance", value, value + (out["Missing" .. elem .. "Resist"] or 0))
		end
	end
	if c.min_life then
		add("life", out.Life or 0, c.min_life)
	end
	if c.min_es then
		add("energy_shield", out.EnergyShield or 0, c.min_es)
	end
	-- Reported, never constrained.
	report.chaos_resistance = { value = out.ChaosResist or 0 }
	return report, met
end

---------------------------------------------------------------------------
-- Options
---------------------------------------------------------------------------

local function readOptions(o)
	local opts = {}
	opts.item_level = m_max(1, m_min(100, m_floor(tonumber(o.item_level) or 82)))
	opts.roll = o.roll == "max" and "max" or "mid"
	opts.fill_empty_slots = o.fill_empty_slots ~= false
	opts.objective = type(o.objective) == "string" and o.objective:match("^[%a_][%w_]*$") and o.objective or "CombinedDPS"
	opts.top_n = m_max(1, m_min(10, m_floor(tonumber(o.top_n) or 3)))
	-- The search is measured in evaluations, so the same build gets the same result on a fast or a
	-- slow computer; the time budget is only a safety net for a very slow one (stopped_early says so).
	opts.max_evaluations = m_max(50, m_min(200000, m_floor(tonumber(o.max_evaluations) or 12000)))
	opts.time_budget_s = m_max(0.1, m_min(600, tonumber(o.time_budget_s) or 90))
	-- Extra evaluations for buying mana sustain back when the most damaging build can't pay its main
	-- skill's cost (fixSustain); 0 turns the fix off.
	opts.sustain_evaluations = m_max(0, m_min(200000,
		m_floor(tonumber(o.sustain_evaluations) or m_floor(opts.max_evaluations / 2))))
	-- How many totems a second version of the build must pay for (payForTotems): the number the player's own build keeps
	-- up; "own": the number this build keeps up as it comes. nil: no such version, and nothing else changes.
	opts.totems = o.totems == "own" and "own" or tonumber(o.totems) and m_max(1, m_min(100, m_floor(tonumber(o.totems)))) or nil
	-- The largest share of the damage that paying for mana may cost: past it, the most damaging build comes first
	-- and the one that sustains beside it.
	opts.sustain_max_loss = m_max(0, m_min(1, tonumber(o.sustain_max_loss) or M.SUSTAIN_MAX_LOSS))
	-- For the tests: assemble the build again for every attribute trial too (pickAttributes); the same result, slower.
	opts.assemble_every_trial = o.assemble_every_trial == true
	-- Off: the first search alone, without the second roll (M.rollAgain). For the tests and for measuring.
	opts.second_roll = o.second_roll ~= false
	local c = type(o.constraints) == "table" and o.constraints or {}
	opts.constraints = {
		cap_elemental_res = c.cap_elemental_res == true,
		min_life = tonumber(c.min_life),
		min_es = tonumber(c.min_es),
	}
	-- nil: every valid mod the build gives stays. A map {slot = {lines}}: only those lines stay
	-- (compared ignoring case and surrounding space); every other explicit mod is free.
	if type(o.locked_mods) == "table" then
		opts.locked_mods = {}
		for slot, lines in pairs(o.locked_mods) do
			if type(slot) == "string" and type(lines) == "table" then
				local set = opts.locked_mods[slot:lower()] or {}
				for _, line in ipairs(lines) do
					if type(line) == "string" then
						set[trim(line):lower()] = true
					end
				end
				opts.locked_mods[slot:lower()] = set
			end
		end
	end
	return opts
end

-- Is this line one of the build's mods to keep on `slot`?
local function isLockedLine(opts, slot, line)
	local set = opts.locked_mods and opts.locked_mods[slot:lower()]
	return set ~= nil and set[trim(line):lower()] == true
end

---------------------------------------------------------------------------
-- Payloads: the driver build of a variant, mirroring optimize.apply_variant in Python
---------------------------------------------------------------------------

local function shallowCopy(t)
	local out = {}
	for k, v in pairs(t) do
		out[k] = v
	end
	return out
end

local function rareSpec(r)
	return { raw = rareRaw(r), slot = r.slot, label = r.name or r.baseName }
end

local function copyRunes(state)
	local out = {}
	for slotName, names in pairs(state or {}) do
		out[slotName] = { unpack(names) }
	end
	return out
end

-- The build's catalysts with these rares: one whose piece is re-rolled has the quality the new piece can have.
local function catalystsOf(b, rares)
	local out = {}
	for i, c in ipairs(b.catalysts or {}) do
		out[i] = c
		for _, r in ipairs(rares) do
			if r.slot == c.slot and not r.dropped and isChanged(r) then
				out[i] = catalyst.moved(c, makeItem(r))
			end
		end
	end
	return #out > 0 and out or nil
end

-- The payload of a build: its rares, the main skill's supports, and the runes (`runeState`, else the live
-- build's).
local function variantPayload(b, rares, mainIndex, supportState, runeState)
	local p = shallowCopy(b)
	local state = copyRunes(runeState or liveRunes)
	p.runes = next(state) and state or nil
	p.catalysts = catalystsOf(b, rares)
	local items = {}
	for i, spec in ipairs(b.items or {}) do
		items[i] = spec
	end
	for _, r in ipairs(rares) do
		if r.index and isChanged(r) then
			items[r.index] = rareSpec(r)
		end
	end
	for _, r in ipairs(rares) do
		if not r.index and not r.dropped then
			items[#items + 1] = rareSpec(r)
		end
	end
	p.items = items
	if mainIndex and supportState then
		local skills = {}
		for i, group in ipairs(b.skills or {}) do
			skills[i] = group
		end
		local group = shallowCopy(skills[mainIndex])
		local gems = {}
		for i, gem in ipairs(group.gems or {}) do
			gems[i] = gem
		end
		for gi, choice in pairs(supportState.byGem) do
			if choice.original then
				gems[gi] = choice.original
			else
				gems[gi] = { name = choice.gemData.name, level = 1, quality = 0 }
			end
		end
		group.gems = gems
		skills[mainIndex] = group
		p.skills = skills
	end
	return p
end

---------------------------------------------------------------------------
-- Live build helpers
---------------------------------------------------------------------------

local function equip(ctx, slotName, item)
	local slot = build.itemsTab.slots[weaponSet.slot(slotName)]
	if item then
		build.itemsTab:AddItem(item, true)
		slot:SetSelItemId(item.id)
	else
		slot:SetSelItemId(0)
	end
	build.buildFlag = true
	ctx.frame()
end

local function mainAttribute(b, out)
	local pref = type(b.attribute_preference) == "string" and b.attribute_preference:lower()
	if pref and ARMOUR_TAG[pref] then
		return pref
	end
	local best, bestVal = "strength", -1
	for _, stat in ipairs({ "Str", "Dex", "Int" }) do
		local v = out[stat] or 0
		if v > bestVal then
			best, bestVal = ATTRIBUTE_BY_STAT[stat], v
		end
	end
	return best
end

-- Bases a new rare could use: not hidden, not special, the default base for its name.
local function usableBases(baseType, charLevel)
	local list = {}
	for _, id in ipairs(sortedKeys(data.itemBases)) do
		local base = data.itemBases[id]
		if base.type == baseType and not base.hidden and (base.req.level or 1) <= charLevel
			and not base.tags.not_for_sale and not base.tags.demigods and not base.tags.runeforged
			and data.getItemBase(base.name) == base then
			list[#list + 1] = base
		end
	end
	return list
end

-- Base implicit lines, rolled like affixes; lines PoB can't use are dropped.
local function baseImplicits(base, roll)
	local out = {}
	for _, line in ipairs(base.implicitLines or {}) do
		if not line:find("[{}]") and not line:match("^Grants Skill") then
			out[#out + 1] = rollLine(line, roll)
		end
	end
	return out
end

local function armourScore(base)
	local total = 0
	for _, v in pairs(base.armour or {}) do
		if type(v) == "number" then
			total = total + v
		end
	end
	return total
end

---------------------------------------------------------------------------
-- Progress and time keeping
---------------------------------------------------------------------------

-- Time is os.clock() (CPU seconds, fine-grained), but never less than the wall clock's
-- whole seconds say, so a busy machine can't stretch a run far past its budget.
local cpuStart, wallStart = 0, 0

local function now()
	local cpu = clock()
	local wall = cpuStart + (os.time() - wallStart - 1)
	return cpu > wall and cpu or wall
end

-- A deadline is {evals = n, time = t}: reached at n evaluations, or (safety net) at time t.
local function past(tracker, deadline)
	if tracker.evaluations >= deadline.evals then
		return true
	end
	if now() >= deadline.time then
		tracker.timedOut = true -- the safety net, not the search limit: results may differ by computer
		return true
	end
	return false
end

local function newTracker(ctx, budget)
	cpuStart, wallStart = clock(), os.time()
	local t = { start = now(), lastEmit = -1, evaluations = 0, stoppedEarly = false, timedOut = false }
	t.budget = budget
	function t.elapsed()
		return now() - t.start
	end
	function t.progress(done, total, message, force)
		local time = now()
		if ctx.progress and (force or time - t.lastEmit >= 0.5) then
			t.lastEmit = time
			ctx.progress(m_max(0, m_min(done, total)), total, message)
		end
	end
	return t
end

---------------------------------------------------------------------------
-- Rare filling
---------------------------------------------------------------------------

-- Greedily fill r's free affixes. Returns the final key; stops at the deadline.
local function fillRare(ctx, r, opts, tracker, deadline, label)
	local calcFunc = build.calcsTab:GetMiscCalculator()
	local useFull = opts.objective == "FullDPS"
	local function eval(item)
		tracker.evaluations = tracker.evaluations + 1
		return makeKey(calcFunc({ repSlotName = weaponSet.slot(r.slot), repItem = item }, useFull), opts)
	end
	local candidates = fillCandidates(r.baseName, opts.item_level, opts.roll)
	local currentKey = eval(makeItem(r))
	local emptyKey = not r.index and eval(nil) or nil
	while true do
		local used = {}
		for _, mod in ipairs(r.mods) do
			used[mod.group or ""] = true
		end
		local room = { Prefix = affixCount(r, "Prefix") < AFFIX_LIMIT, Suffix = affixCount(r, "Suffix") < AFFIX_LIMIT }
		if not room.Prefix and not room.Suffix then
			break
		end
		local best, bestKey
		for _, cand in ipairs(candidates) do
			if room[cand.type] and not used[cand.group] then
				if past(tracker, deadline) then
					tracker.stoppedEarly = true
					break
				end
				local key = eval(makeItem(r, cand))
				if better(key, bestKey) then
					best, bestKey = cand, key
				end
				tracker.progress(label.done, label.total, label.message)
			end
		end
		if best and better(bestKey, currentKey) then
			t_insert(r.mods, { lines = best.lines, type = best.type, group = best.group, locked = false })
			currentKey = bestKey
		else
			break
		end
		if past(tracker, deadline) then
			tracker.stoppedEarly = true
			break
		end
	end
	-- A new rare that doesn't beat an empty slot is left out.
	if emptyKey and not better(currentKey, emptyKey) then
		r.dropped = true
		equip(ctx, r.slot, nil)
		return emptyKey
	end
	r.dropped = nil
	equip(ctx, r.slot, makeItem(r))
	return currentKey
end

-- A new jewellery rare's base is picked by its implicit alone, before anything is filled. Once
-- the build has changed, another base's implicit can be worth more (seen in the Titan example:
-- a Forking Belt beat the Sinew Belt picked under a life constraint). If the same implicit-only
-- test now prefers another base, fill a rare on it: at most one extra fill per slot, kept only if
-- it beats the slot. Magic and normal items aren't tried: see the README's optimizer notes.
local function tryOtherBase(ctx, r, opts, tracker, deadline, label)
	if not r.rebases or past(tracker, deadline) then
		return
	end
	local rebases = r.rebases
	r.rebases = nil -- one try per slot, even when a second refill pass runs
	local calcFunc = build.calcsTab:GetMiscCalculator()
	local useFull = opts.objective == "FullDPS"
	local function eval(item)
		tracker.evaluations = tracker.evaluations + 1
		return makeKey(calcFunc({ repSlotName = weaponSet.slot(r.slot), repItem = item }, useFull), opts)
	end
	local function implicitOnly(base)
		return makeItem({ baseName = base.name, implicits = baseImplicits(base, opts.roll), mods = {}, slot = r.slot })
	end
	local current = data.getItemBase(r.baseName)
	local best, bestKey = nil, current and eval(implicitOnly(current))
	for _, base in ipairs(rebases) do
		if base.name ~= r.baseName then
			local key = eval(implicitOnly(base))
			if better(key, bestKey) then
				best, bestKey = base, key
			end
		end
	end
	if not best or past(tracker, deadline) then
		return
	end
	local saved = { baseName = r.baseName, implicits = r.implicits, mods = r.mods, dropped = r.dropped }
	local before = eval((not r.dropped) and makeItem(r) or nil)
	r.baseName, r.mods = best.name, {}
	r.implicits = validateImplicits(baseImplicits(best, opts.roll), best, opts.roll)
	local after = fillRare(ctx, r, opts, tracker, deadline, label)
	if not better(after, before) then
		r.baseName, r.implicits, r.mods, r.dropped = saved.baseName, saved.implicits, saved.mods, saved.dropped
		equip(ctx, r.slot, (not r.dropped) and makeItem(r) or nil)
	end
end

-- Fill pass over all rares. With `refill`, start each rare again from its locked mods and keep
-- the result only if it beats what the slot has now, then give a new jewellery rare one try on
-- another base (tryOtherBase).
local function fillPass(ctx, rares, opts, tracker, deadline, phase, refill)
	local todo = {}
	for _, r in ipairs(rares) do
		if not r.dropped or refill then
			todo[#todo + 1] = r
		end
	end
	for i, r in ipairs(todo) do
		if past(tracker, deadline) then
			tracker.stoppedEarly = true
			break
		end
		local label = { done = i - 1, total = #todo, message = string.format("%s %d/%d (%s)", phase, i, #todo, r.slot) }
		tracker.progress(label.done, label.total, label.message, true)
		if refill then
			local saved = { mods = r.mods, dropped = r.dropped }
			local calcFunc = build.calcsTab:GetMiscCalculator()
			local current = (not r.dropped) and makeItem(r) or nil
			tracker.evaluations = tracker.evaluations + 1
			local before = makeKey(calcFunc({ repSlotName = weaponSet.slot(r.slot), repItem = current }, opts.objective == "FullDPS"), opts)
			local locked = {}
			for _, mod in ipairs(r.mods) do
				if mod.locked then
					locked[#locked + 1] = mod
				end
			end
			r.mods = locked
			local after = fillRare(ctx, r, opts, tracker, deadline, label)
			if not better(after, before) then
				r.mods, r.dropped = saved.mods, saved.dropped
				equip(ctx, r.slot, (not r.dropped) and makeItem(r) or nil)
			end
			tryOtherBase(ctx, r, opts, tracker, deadline, label)
		else
			fillRare(ctx, r, opts, tracker, deadline, label)
		end
	end
end

---------------------------------------------------------------------------
-- Runes (runes.lua's rule: every socket filled with the common runes, at the best tier)
---------------------------------------------------------------------------

local function liveItem(slotName)
	local slot = build.itemsTab.slots[weaponSet.slot(slotName)]
	local id = slot and slot.selItemId
	return id and id ~= 0 and build.itemsTab.items[id] or nil
end

local function rareIn(rares, slotName)
	for _, r in ipairs(rares) do
		if r.slot == slotName and not r.dropped then
			return r
		end
	end
	return nil
end

-- The slot's live item with these runes in its sockets (not equipped).
local function runeItem(rares, slotName, names)
	local r = rareIn(rares, slotName)
	if r then
		return makeItem(r, nil, names)
	end
	local item = liveItem(slotName)
	return item and runes.with(item, names) or nil
end

-- Put these runes in the slot's live item.
local function setSlotRunes(ctx, rares, slotName, names)
	liveRunes[slotName] = names and #names > 0 and { unpack(names) } or nil
	local r = rareIn(rares, slotName)
	if r then
		equip(ctx, slotName, makeItem(r))
	else
		local item = liveItem(slotName)
		if item then
			runes.set(item, names or {})
			build.buildFlag = true
			ctx.frame()
		end
	end
end

-- Fill every socket the rule gives (runes.socketCap), one socket at a time, each with the rune that makes the
-- build best (the usual key: requirements, then constraints, then the objective); two sockets of an item may
-- hold different runes. A socket that already holds a rune keeps it unless another is better, and stops at the
-- deadline; an empty one is always filled (the rule fills every socket), unless the time's safety net is
-- reached, when it gets the first rune by name.
local function fillRunes(ctx, rares, opts, tracker, deadline, phase)
	local useFull = opts.objective == "FullDPS"
	local calcFunc = build.calcsTab:GetMiscCalculator()
	for si, slotName in ipairs(SOCKET_SLOTS) do
		tracker.progress(si - 1, #SOCKET_SLOTS, string.format("%s %d/%d (%s)", phase, si, #SOCKET_SLOTS, slotName), true)
		local item = liveItem(slotName)
		local cap = item and runes.socketCap(item) or 0
		local cands = cap > 0 and runes.candidates(item, runeLevel) or {}
		if #cands == 0 then
			if liveRunes[slotName] then
				setSlotRunes(ctx, rares, slotName, nil)
				calcFunc = build.calcsTab:GetMiscCalculator()
			end
		else
			local current = { unpack(liveRunes[slotName] or {}) }
			for i = #current, cap + 1, -1 do
				current[i] = nil
			end
			local function eval(names)
				tracker.evaluations = tracker.evaluations + 1
				return makeKey(calcFunc({ repSlotName = weaponSet.slot(slotName), repItem = runeItem(rares, slotName, names) }, useFull), opts)
			end
			local changed = #current ~= #(liveRunes[slotName] or {})
			for i = 1, cap do
				local filled = current[i] ~= nil
				if filled and past(tracker, deadline) then
					-- out of time: a filled socket keeps its rune, but a later empty one is still filled
					tracker.stoppedEarly = true
					goto nextSocket
				end
				local best, bestKey = current[i], filled and eval(current) or nil
				for _, name in ipairs(cands) do
					if name ~= current[i] then
						if filled and past(tracker, deadline) then
							tracker.stoppedEarly = true
							break
						elseif not filled and now() >= deadline.time then
							tracker.timedOut = true
							best = best or cands[1]
							break
						end
						local trial = { unpack(current) }
						trial[i] = name
						local key = eval(trial)
						if better(key, bestKey) then
							best, bestKey = name, key
						end
						tracker.progress(si - 1, #SOCKET_SLOTS, string.format("%s %d/%d (%s)", phase, si, #SOCKET_SLOTS, slotName))
					end
				end
				if best ~= current[i] then
					current[i], changed = best, true
				end
				::nextSocket::
			end
			if changed then
				setSlotRunes(ctx, rares, slotName, current)
				calcFunc = build.calcsTab:GetMiscCalculator()
			end
		end
	end
end

-- One line for the changes list: the runes in each slot.
local function runeChange(state)
	local parts = {}
	for _, slotName in ipairs(SOCKET_SLOTS) do
		local names = state and state[slotName]
		if names and #names > 0 then
			local counts, order = {}, {}
			for _, name in ipairs(names) do
				if not counts[name] then
					order[#order + 1] = name
				end
				counts[name] = (counts[name] or 0) + 1
			end
			local list = {}
			for _, name in ipairs(order) do
				list[#list + 1] = (counts[name] > 1 and (counts[name] .. "x ") or "") .. name
			end
			parts[#parts + 1] = slotName .. ": " .. t_concat(list, " + ")
		end
	end
	return #parts > 0 and ("Runes (the same rule for every build): " .. t_concat(parts, "; ")) or nil
end

---------------------------------------------------------------------------
-- Support tuning
---------------------------------------------------------------------------

local function gemFamilies(gemData)
	local out = {}
	local ge = gemData.grantedEffect
	if ge and type(ge.gemFamily) == "table" then
		for _, f in ipairs(ge.gemFamily) do
			out[#out + 1] = f
		end
	elseif type(gemData.gemFamily) == "string" then
		for f in gemData.gemFamily:gmatch("[^,]+") do
			out[#out + 1] = trim(f)
		end
	end
	return out
end

local function isSupport(gemData)
	return gemData and gemData.grantedEffect and gemData.grantedEffect.support
end

-- Setup for tuning: the main group's support positions and the compatible alternatives. keepToo: ids of more
-- supports that stay.
local function supportSetup(ctx, b, keepToo)
	local mainIndex = ctx.lastMainGroupIndex()
	local sg = build.skillsTab.socketGroupList[build.mainSocketGroup]
	local env = build.calcsTab.mainEnv
	local mainSkill = env and env.player and env.player.mainSkill
	if not mainIndex or not sg or not mainSkill or not mainSkill.activeEffect then
		return nil
	end
	local payloadGems = b.skills[mainIndex] and b.skills[mainIndex].gems or {}
	if #payloadGems ~= #sg.gemList or (mainSkill.socketGroup and mainSkill.socketGroup ~= sg) then
		return nil
	end
	local positions = {}
	-- the supports that stay: neither they nor another of their family can come in beside them
	local keptNames, keptFamilies = {}, {}
	for i, gem in ipairs(sg.gemList) do
		-- a support that gets what the main skill spends (a Frenzy Charge per use...) stays: it adds no
		-- damage, but without it the skill's number can't be trusted
		-- and so does a support Path of Building counts without its limit, when the build asked for it
		-- (the optimizer never adds one: see limitedSupportReason)
		-- and so does one whose bonus or cost isn't counted right (see uncountedSupportReason): swapping it, or
		-- keeping it for its number, would both go by a bonus that isn't real
		-- (a switched-off support isn't part of the build: its place is left alone)
		-- and so does a support that grants the main skill itself (Impending Doom's Doom Blast...)
		local keep = (ctx.isResourceSource and ctx.isResourceSource(gem))
			or (ctx.limitedSupportReason and ctx.limitedSupportReason(gem.gemData))
			or (ctx.uncountedSupportReason and select(2, ctx.uncountedSupportReason(gem.gemData, mainSkill)))
			or gem == mainSkill.activeEffect.srcInstance
			or gem.enabled == false
			or (keepToo and gem.gemData and gem.gemData.grantedEffect and keepToo[gem.gemData.grantedEffect.id])
		if i > 1 and isSupport(gem.gemData) and not keep then
			positions[#positions + 1] = i
		elseif isSupport(gem.gemData) and gem.enabled ~= false then
			keptNames[gem.gemData.name] = true
			for _, f in ipairs(gemFamilies(gem.gemData)) do
				keptFamilies[f] = true
			end
		end
	end
	local function besideKept(g)
		for _, f in ipairs(gemFamilies(g)) do
			if keptFamilies[f] then
				return true
			end
		end
		return keptNames[g.name]
	end
	if #positions == 0 then
		return nil
	end
	-- A support another skill has can be used again (the game dropped that limit in 0.3.0). Lineage supports, still
	-- one per character, are never added.
	-- Neither are the ones that let it have one totem only (Splinter Totem): Path of Building counts no splintering.
	-- Font of Mana works on the totem, not on the skill a totem holds, so it's kept apart (fonts): offered only where
	-- several totems are paid for.
	local alternatives, fonts, seenNames = {}, {}, {}
	local placing = totem.placing(env)
	for _, id in ipairs(sortedKeys(data.gems)) do
		local g = data.gems[id]
		if isSupport(g) and not (g.tags and g.tags.lineage) and not g.grantedEffect.isLineage and type(g.name) == "string"
			and #g.name <= 80 and g.name:match(GEM_NAME_PATTERN) and not seenNames[g.name] and not besideKept(g)
			and not (ctx.limitedSupportReason and ctx.limitedSupportReason(g))
			and not (ctx.uncountedSupportReason and ctx.uncountedSupportReason(g, mainSkill))
			and not totem.onlyOne(g.grantedEffect) then
			if calcLib.canGrantedEffectSupportActiveSkill(g.grantedEffect, mainSkill) then
				seenNames[g.name] = true
				alternatives[#alternatives + 1] = g
			elseif placing and totem.isFont(g.grantedEffect)
				and calcLib.canGrantedEffectSupportActiveSkill(g.grantedEffect, placing) then
				seenNames[g.name] = true
				fonts[#fonts + 1] = g
			end
		end
	end
	t_sort(alternatives, function(a, b2)
		return a.name < b2.name
	end)
	local original = {}
	for k, i in ipairs(positions) do
		local gem = sg.gemList[i]
		original[k] = { gemData = gem.gemData, level = gem.level, quality = gem.quality, corrupted = gem.corrupted,
			corruptLevel = gem.corruptLevel, payload = payloadGems[i] }
	end
	return { sg = sg, mainIndex = mainIndex, positions = positions, alternatives = alternatives, fonts = fonts, original = original }
end

-- The setup with Font of Mana offered too.
local function withFont(setup)
	local out = {}
	for k, v in pairs(setup) do
		out[k] = v
	end
	out.alternatives = { unpack(setup.alternatives) }
	for _, g in ipairs(setup.fonts) do
		out.alternatives[#out.alternatives + 1] = g
	end
	return out
end

local function stateSignature(gems)
	local names = {}
	for k, g in ipairs(gems) do
		names[k] = g.name
	end
	t_sort(names)
	return t_concat(names, "|")
end

-- Can `cand` go in position k of `gems` (no duplicates or shared families with the others)?
local function fitsState(gems, k, cand)
	local families = {}
	for _, f in ipairs(gemFamilies(cand)) do
		families[f] = true
	end
	for j, g in ipairs(gems) do
		if j ~= k then
			if g.name == cand.name then
				return false
			end
			for _, f in ipairs(gemFamilies(g)) do
				if families[f] then
					return false
				end
			end
		end
	end
	return true
end

local function applyGems(setup, gems)
	for k, i in ipairs(setup.positions) do
		local gem = setup.sg.gemList[i]
		local orig = setup.original[k]
		gem.gemData = gems[k]
		if gems[k] == orig.gemData then
			gem.level, gem.quality = orig.level, orig.quality
			gem.corrupted, gem.corruptLevel = orig.corrupted, orig.corruptLevel
		else
			gem.level, gem.quality = 1, 0
			gem.corrupted, gem.corruptLevel = false, 0 -- (a corrupted gem's level is that gem's own)
		end
		gem.displayEffect = nil
		-- PoB counts a build's support colours from this, and only sets it on a full calculation: left alone, a
		-- trial would have the last build's colours (positions hold no switched-off gems, which have none)
		gem.supportEffect = { grantedEffect = gems[k].grantedEffect, isSupporting = {} }
	end
end

-- Coordinate ascent over support positions, keeping the best `top_n` distinct sets. It starts from
-- `startGems` (default: the build's own supports) and leaves the live build with them.
local function tuneSupports(ctx, setup, opts, tracker, deadline, startGems, phase, passes)
	local calcFunc = build.calcsTab:GetMiscCalculator()
	local useFull = opts.objective == "FullDPS"
	local function eval(gems)
		applyGems(setup, gems)
		tracker.evaluations = tracker.evaluations + 1
		return makeKey(calcFunc(nil, useFull), opts)
	end
	local start = {}
	for k, orig in ipairs(setup.original) do
		start[k] = startGems and startGems[k] or orig.gemData
	end
	local beam = { { gems = start, key = eval(start) } }
	local seen = { [stateSignature(start)] = beam[1] }
	local n = #setup.positions
	passes = passes or 2
	local steps, done = passes * n, 0
	for pass = 1, passes do
		local changed = false
		for k = 1, n do
			done = done + 1
			local message = string.format("%s %d/%d (pass %d)", phase or "tuning supports", k, n, pass)
			tracker.progress(done - 1, steps, message, true)
			local pool = {}
			for _, state in ipairs(beam) do
				pool[#pool + 1] = state
			end
			for _, state in ipairs(beam) do
				for _, cand in ipairs(setup.alternatives) do
					if past(tracker, deadline) then
						tracker.stoppedEarly = true
						break
					end
					if state.gems[k] ~= cand and fitsState(state.gems, k, cand) then
						local gems = {}
						for j, g in ipairs(state.gems) do
							gems[j] = g
						end
						gems[k] = cand
						local sig = stateSignature(gems)
						if not seen[sig] then
							local entry = { gems = gems, key = eval(gems) }
							seen[sig] = entry
							pool[#pool + 1] = entry
						end
						tracker.progress(done - 1, steps, message)
					end
				end
			end
			-- Best key first, then by the support names, so the order never depends on timing.
			t_sort(pool, function(a, b2)
				if better(a.key, b2.key) then
					return true
				elseif better(b2.key, a.key) then
					return false
				end
				return stateSignature(a.gems) < stateSignature(b2.gems)
			end)
			local newBeam, sigs = {}, {}
			for _, entry in ipairs(pool) do
				local sig = stateSignature(entry.gems)
				if not sigs[sig] and #newBeam < opts.top_n then
					sigs[sig] = true
					newBeam[#newBeam + 1] = entry
				end
			end
			for i, entry in ipairs(newBeam) do
				if entry ~= beam[i] then
					changed = true
				end
			end
			beam = newBeam
			if past(tracker, deadline) then
				break
			end
		end
		if not changed or past(tracker, deadline) then
			break
		end
	end
	applyGems(setup, start)
	return beam
end

local function supportStateFor(setup, gems)
	local state = { byGem = {} }
	for k, i in ipairs(setup.positions) do
		if gems[k] == setup.original[k].gemData then
			state.byGem[i] = { original = setup.original[k].payload, gemData = gems[k] }
		else
			state.byGem[i] = { gemData = gems[k] }
		end
	end
	return state
end

---------------------------------------------------------------------------
-- Mana sustain
---------------------------------------------------------------------------

-- Copies of the rares (their mods lists too), so the most damaging gear can still be scored after the
-- sustain fix has changed the rares.
local function copyRares(rares)
	local out = {}
	for i, r in ipairs(rares) do
		local c = shallowCopy(r)
		c.mods = {}
		for j, mod in ipairs(r.mods) do
			c.mods[j] = mod
		end
		out[i] = c
	end
	return out
end

local function withMods(r, mods)
	local c = shallowCopy(r)
	c.mods = mods
	return c
end

local function countType(mods, kind)
	local n = 0
	for _, mod in ipairs(mods) do
		if mod.type == kind then
			n = n + 1
		end
	end
	return n
end

-- Buy back mana sustain at the lowest damage cost. The live build is the most damaging one found (rares as
-- `rares`, main-skill supports `gems` in the live `setup`, which may be nil). While its main skill can't pay its
-- mana cost, make the one change that loses the least damage for each mana a second it gains back: a support
-- swapped (a cheaper one), an affix added to a rare or put in place of its weakest one (mana regeneration,
-- leech, maximum mana, flask charges...), or a rune swapped (a Mind Rune's leech or mana, an Inspiration
-- Rune's regeneration). No change may make requirements or constraints worse. Once it
-- sustains, polish: every rare is filled again, and the supports tuned again when one was swapped, for damage
-- with the shortfall first, so nothing gained back is given away (refilling every rare, not only those the fix
-- touched, won 6% back on an example). Stops at the deadline. Leaves the live build as it ends.
-- Returns { gems, fixed, before, after, steps }; before/after are the shortfall a second.
-- totems: pay for that many at once instead (mana, Spirit and the rest: totem.lua forTotems), judged by what they deal
-- together. When it can't, it's polished for as many as it did reach; `totems` is that number (1: it wasn't).
local function fixSustain(ctx, rares, setup, gems, opts, tracker, deadline, totems)
	local sopts = shallowCopy(opts)
	sopts.sustain, sopts.totems = totems and "totems" or "deficit", totems
	local least = totems and SHARE_STEP or 0.01 -- (the least that counts as mana gained or lost)
	local function message(short)
		return totems and string.format("paying for %d totems (%.0f%% short)", totems, m_min(short, 1) * 100)
			or string.format("fixing mana sustain (%.1f a second short)", short)
	end
	local useFull = opts.objective == "FullDPS"
	local function measure(override)
		tracker.evaluations = tracker.evaluations + 1
		return makeKey(build.calcsTab:GetMiscCalculator()(override, useFull), sopts)
	end
	local function countFrom(n) -- the shortfall as shares of what n totems need as the build is now
		sopts.totems = n
		local all = totem.forTotems(build.calcsTab:GetMiscCalculator()(nil, useFull), n, manaSustain.TOLERANCE)
		tracker.evaluations = tracker.evaluations + 1
		sopts.totem_needs = all and all.needs
	end
	if totems then
		countFrom(totems)
	end
	gems = gems and { unpack(gems) } or nil
	local cur = measure(nil)
	local before = cur.deficit
	local steps = 0
	local gemsChanged = false
	local function progress()
		tracker.progress(steps, steps + 1, message(cur.deficit))
	end
	-- Every possible change, by a signature: {sig, target, move, run, rate, ehp, gain, version}. `run` measures
	-- the build with the change made (and leaves the live build as it was). A change is measured again only
	-- when it looks like the best one ("lazy greedy"): one that gave no mana back is dropped until a rescan.
	local changes, version = {}, 0
	local function measureChange(c)
		local key = c.run()
		progress()
		local gain = cur.deficit - key.deficit
		if key[1] > cur[1] or key[2] > cur[2] or gain < least then
			changes[c.sig] = nil
			return
		end
		-- damage lost per mana a second back; on a tie, EHP lost per mana a second back, then the most back
		local back = m_min(gain, cur.deficit)
		c.rate, c.ehp, c.gain, c.version = (cur[4] - key[4]) / back, (cur[5] - key[5]) / back, gain, version
		changes[c.sig] = c
	end
	-- exact comparisons (the keys are rounded), then the signature: the pick never depends on table order
	local function ahead(a, c)
		if a.rate ~= c.rate then
			return a.rate < c.rate
		elseif a.ehp ~= c.ehp then
			return a.ehp < c.ehp
		elseif a.gain ~= c.gain then
			return a.gain > c.gain
		end
		return a.sig < c.sig
	end
	local function pick()
		local best
		for _, c in pairs(changes) do
			if not best or ahead(c, best) then
				best = c
			end
		end
		return best
	end
	local function scanGems()
		for sig, c in pairs(changes) do
			if c.target == "gems" then
				changes[sig] = nil
			end
		end
		if not (setup and gems) then
			return
		end
		for k = 1, #setup.positions do
			for _, cand in ipairs(setup.alternatives) do
				if past(tracker, deadline) then
					return
				end
				if gems[k] ~= cand and fitsState(gems, k, cand) then
					local trial = { unpack(gems) }
					trial[k] = cand
					measureChange({ sig = string.format("gem|%d|%s", k, cand.name), target = "gems", move = { gems = trial },
						run = function()
							applyGems(setup, trial)
							local key = measure(nil)
							applyGems(setup, gems)
							return key
						end })
				end
			end
		end
	end
	local function scanRare(r)
		for sig, c in pairs(changes) do
			if c.target == r.slot then
				changes[sig] = nil
			end
		end
		local current = r.dropped and {} or r.mods
		local used = {}
		for _, mod in ipairs(current) do
			used[mod.group or ""] = true
		end
		-- the weakest mod of each kind that may go: the one whose loss costs least damage and no mana
		local weakest, weakestLoss = {}, {}
		for j, mod in ipairs(current) do
			if not mod.locked and not past(tracker, deadline) then
				local rest = {}
				for i, m2 in ipairs(current) do
					if i ~= j then
						rest[#rest + 1] = m2
					end
				end
				local key = measure({ repSlotName = weaponSet.slot(r.slot), repItem = makeItem(withMods(r, rest)) })
				progress()
				local loss = cur[4] - key[4]
				if key.deficit <= cur.deficit + least and key[1] <= cur[1] and key[2] <= cur[2]
					and (not weakestLoss[mod.type] or loss < weakestLoss[mod.type]) then
					weakest[mod.type], weakestLoss[mod.type] = j, loss
				end
			end
		end
		for _, cand in ipairs(fillCandidates(r.baseName, opts.item_level, opts.roll)) do
			if past(tracker, deadline) then
				return
			end
			if not used[cand.group] then
				local trial
				local added = { lines = cand.lines, type = cand.type, group = cand.group, locked = false }
				if countType(current, cand.type) < AFFIX_LIMIT then
					trial = { unpack(current) }
					trial[#trial + 1] = added
				elseif weakest[cand.type] then
					trial = { unpack(current) }
					trial[weakest[cand.type]] = added
				end
				if trial then
					measureChange({ sig = "mod|" .. r.slot .. "|" .. cand.group, target = r.slot, move = { r = r, mods = trial },
						run = function()
							return measure({ repSlotName = weaponSet.slot(r.slot), repItem = makeItem(withMods(r, trial)) })
						end })
				end
			end
		end
	end
	local function scanRunes(slotName)
		for sig, c in pairs(changes) do
			if c.target == "runes|" .. slotName then
				changes[sig] = nil
			end
		end
		local item = liveItem(slotName)
		local current = liveRunes[slotName] or {}
		if not item or #current == 0 then
			return
		end
		local cands = runes.candidates(item, runeLevel)
		for i = 1, #current do
			for _, name in ipairs(cands) do
				if past(tracker, deadline) then
					return
				end
				if name ~= current[i] then
					local trial = { unpack(current) }
					trial[i] = name
					measureChange({ sig = string.format("rune|%s|%d|%s", slotName, i, name), target = "runes|" .. slotName,
						move = { runeSlot = slotName, runes = trial },
						run = function()
							return measure({ repSlotName = weaponSet.slot(slotName), repItem = runeItem(rares, slotName, trial) })
						end })
				end
			end
		end
	end
	local function scanAll()
		scanGems()
		for _, r in ipairs(rares) do
			scanRare(r)
		end
		for _, slotName in ipairs(SOCKET_SLOTS) do
			scanRunes(slotName)
		end
	end
	tracker.progress(0, 1, message(cur.deficit), true)
	scanAll()
	local rescanned = true
	while cur.deficit > 0 and not past(tracker, deadline) do
		local c = pick()
		if not c then
			if rescanned then
				break
			end
			scanAll() -- nothing left that helps: look at everything once more, as things have changed
			rescanned = true
		elseif c.version ~= version then
			measureChange(c) -- measured before the last change: measure it again before trusting it
		else
			if c.move.gems then
				gems, gemsChanged = c.move.gems, true
				applyGems(setup, gems)
			elseif c.move.runeSlot then
				setSlotRunes(ctx, rares, c.move.runeSlot, c.move.runes)
			else
				local r = c.move.r
				r.mods, r.dropped = c.move.mods, nil
				equip(ctx, r.slot, makeItem(r))
			end
			steps, version = steps + 1, version + 1
			cur = measure(nil)
			tracker.progress(steps, steps + 1, message(cur.deficit), true)
			-- a support swap changes which swaps fit (every other change is measured again when it comes up); a
			-- rare's change, that rare's own choices
			if c.move.gems then
				scanGems()
			elseif c.move.runeSlot then
				scanRunes(c.move.runeSlot)
			else
				scanRare(c.move.r)
			end
			rescanned = false
		end
	end
	local reached = totems
	if totems and cur.deficit > 0 then
		tracker.evaluations = tracker.evaluations + 1
		local info = build.calcsTab:GetMiscCalculator()(nil, useFull).ExaltTotem
		reached = m_min(totems, type(info) == "table" and info.keeps or 1)
		if reached > 1 then
			countFrom(reached)
			cur = measure(nil)
		end
	end
	local polishStart = tracker.evaluations
	if cur.deficit == 0 and not past(tracker, deadline) then
		-- polish: win damage back without giving up sustain (a smaller shortfall always comes first)
		if setup and gems and (gemsChanged or totems) then
			local one = shallowCopy(sopts)
			one.top_n = 1
			local beam = tuneSupports(ctx, setup, one, tracker, deadline, gems, "sustain: supports", 1)
			if beam[1] and better(beam[1].key, measure(nil)) then
				gems = beam[1].gems
			end
			applyGems(setup, gems)
		end
		fillPass(ctx, rares, sopts, tracker, deadline, "sustain: refining rares", true)
		fillRunes(ctx, rares, sopts, tracker, deadline, "sustain: refining runes")
		cur = measure(nil)
	end
	return { gems = gems, fixed = cur.deficit == 0, before = before, after = cur.deficit, steps = steps,
		polish = tracker.evaluations - polishStart, totems = reached }
end

---------------------------------------------------------------------------
-- Conditions
---------------------------------------------------------------------------

local STOP_WORDS = {}
for w in ([[a an the and or of on in at to for from by with without is are was were be been being you your yours
	enemy enemies have has had do does did any all this that these those it its while when if not no many much how what
	which who recently condition conditions number amount use used using per last past seconds second time times
	least more less than ever can cannot will would should into onto out up down over under their them they we our
	effect effects maximum minimum average current]]):gmatch("%a+") do
	STOP_WORDS[w] = true
end

local function stem(word)
	word = word:lower()
	for _, suffix in ipairs({ "ing", "ed", "es", "s" }) do
		if #word - #suffix >= 3 and word:sub(-#suffix) == suffix then
			word = word:sub(1, -#suffix - 1)
			break
		end
	end
	if #word >= 4 and word:sub(-1) == "e" then
		word = word:sub(1, -2)
	end
	return word
end

local function cleanLabel(s)
	return trim((tostring(s or ""):gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", "")))
end

local function keywords(text)
	local out, seen = {}, {}
	for word in text:gmatch("%a+") do
		local w = word:lower()
		if #w >= 3 and not STOP_WORDS[w] then
			local s = stem(w)
			if not seen[s] then
				seen[s] = true
				out[#out + 1] = s
			end
		end
	end
	return out
end

local function stemSet(text)
	local set = {}
	for word in text:gmatch("%a+") do
		set[stem(word)] = true
	end
	return set
end

-- Named pieces of the build with their text: gems, allocated passives (incl. ascendancy), items.
local function buildCorpus()
	local corpus = {}
	for _, sg in ipairs(build.skillsTab.socketGroupList) do
		for _, gem in ipairs(sg.gemList or {}) do
			local g = gem.gemData
			if g then
				local ge = g.grantedEffect or {}
				corpus[#corpus + 1] = { name = g.name, text = t_concat({ g.name, ge.description or "", g.tagString or "" }, " ") }
			end
		end
	end
	local spec = build.spec
	for _, id in ipairs(sortedKeys(spec.allocNodes)) do
		local node = spec.allocNodes[id]
		local name = node.dn or node.name
		if name then
			corpus[#corpus + 1] = { name = name, text = name .. " " .. t_concat(node.sd or {}, " ") }
		end
	end
	for _, slotName in ipairs(sortedKeys(build.itemsTab.slots)) do
		local slot = build.itemsTab.slots[slotName]
		local item = not slot.nodeId and build.itemsTab.items[slot.selItemId]
		if item and not weaponSet.slot(slotName):match("Swap") then
			local lines = { item.name or "" }
			for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {}, item.runeModLines or {} }) do
				for _, modLine in ipairs(list) do
					lines[#lines + 1] = modLine.line
				end
			end
			corpus[#corpus + 1] = { name = item.name, text = t_concat(lines, " ") }
		end
	end
	for _, entry in ipairs(corpus) do
		entry.stems = stemSet(entry.text)
	end
	return corpus
end

local function listIf(v)
	if type(v) == "table" then
		return v
	end
	if v ~= nil then
		return { v }
	end
	return {}
end

-- Mods a config option adds when set to `value`.
local function optionMods(opt, value)
	local mods = { player = new("ModList"):ModList(), enemy = new("ModList"):ModList() }
	if opt.apply then
		pcall(opt.apply, value, mods.player, mods.enemy, build)
	end
	return mods
end

-- Does the calc look at what this option sets?
local function conditionUsed(opt, mods)
	local env = build.calcsTab.mainEnv
	if not env or not env.conditionsUsed then
		return false
	end
	local checks = {
		{ opt.ifCond, env.conditionsUsed }, { opt.implyCond, env.conditionsUsed },
		{ opt.ifEnemyCond, env.enemyConditionsUsed }, { opt.implyEnemyCond, env.enemyConditionsUsed },
		{ opt.ifMinionCond, env.minionConditionsUsed }, { opt.implyMinionCond, env.minionConditionsUsed },
		{ opt.ifMult, env.multipliersUsed }, { opt.ifEnemyMult, env.enemyMultipliersUsed },
	}
	for _, check in ipairs(checks) do
		for _, var in ipairs(listIf(check[1])) do
			if check[2] and check[2][var] then
				return true
			end
		end
	end
	for actor, list in pairs(mods) do
		for _, mod in ipairs(list) do
			local cond = mod.name:match("^Condition:(.+)$")
			local mult = mod.name:match("^Multiplier:(.+)$")
			if cond then
				local used = actor == "player" and env.conditionsUsed or env.enemyConditionsUsed
				if used and used[cond] then
					return true
				end
			elseif mult then
				local used = actor == "player" and env.multipliersUsed or env.enemyMultipliersUsed
				if used and used[mult] then
					return true
				end
			end
		end
	end
	return false
end

-- PoB's ConfigTab:GetConditionSources, returning a list: what in the build already grants
-- every Condition flag the option sets (nil if something isn't granted).
local function conditionSources(mods)
	local env = build.calcsTab.mainEnv
	local names, seen = {}, {}
	local any = false
	for _, actor in ipairs({ "player", "enemy" }) do
		for _, optionMod in ipairs(mods[actor]) do
			if optionMod.type == "FLAG" and optionMod.name:match("^Condition:") then
				any = true
				local granted = false
				local actorEnv = env[actor]
				for _, row in ipairs(actorEnv and actorEnv.modDB:Tabulate("FLAG", nil, optionMod.name) or {}) do
					local source = row.mod.source
					if row.value and source ~= optionMod.source and source ~= "Base" then
						granted = true
						local sourceType, sourceId = source:match("^(%a+):?(%d*)")
						local node = sourceType == "Tree" and build.spec.nodes[tonumber(sourceId)]
						local item = sourceType == "Item" and build.itemsTab.items[tonumber(sourceId)]
						local name = node and node.dn or item and item.name or sourceType == "Custom" and "Custom modifiers" or source
						if not seen[name] then
							seen[name] = true
							names[#names + 1] = name
						end
					end
				end
				if not granted then
					return nil
				end
			end
		end
	end
	return any and names[1] and names or nil
end

-- Numeric outputs, to see whether toggling an option changes anything.
local function outputSnapshot()
	local snap = {}
	for k, v in pairs(build.calcsTab.mainOutput or {}) do
		if type(k) == "string" and type(v) == "number" and v == v then
			snap[k] = v
		end
	end
	return snap
end

local function snapshotsDiffer(a, b)
	for k, v in pairs(a) do
		local w = b[k]
		if w == nil or m_abs(v - w) > 1e-6 * m_max(1, m_abs(v)) then
			return true
		end
	end
	for k in pairs(b) do
		if a[k] == nil then
			return true
		end
	end
	return false
end

-- For each non-default config value the build sets: does the calc use it, and what grants it.
-- Leaves the build as it was.
function M.conditions(config, ctx)
	local list = {}
	if type(config) ~= "table" or not build or not build.configTab then
		return list
	end
	local configTab = build.configTab
	local input = configTab.input
	local corpus
	-- (with a totem using the main skill one totem is counted, whatever this is set to: lua/totem.lua)
	local output = build.calcsTab and build.calcsTab.mainOutput
	local oneTotem = output and output.ExaltTotem
	for _, key in ipairs(sortedKeys(config)) do
		local value = config[key]
		local opt = ctx.configOption(key)
		if opt and not (oneTotem and key == "TotemsSummoned") and configTab.varControls[key] and ctx.checkConfigValue(key, value) and value ~= configTab.defaultState[key] then
			local label = cleanLabel(opt.label)
			local mods = optionMods(opt, value)
			local used = conditionUsed(opt, mods)
			if not used then
				-- Does the calc actually read it? Compare every output with the option at its default.
				local before = outputSnapshot()
				input[key] = configTab.defaultState[key]
				configTab:BuildModList()
				build.calcsTab:BuildOutput()
				local after = outputSnapshot()
				input[key] = value
				configTab:BuildModList()
				build.calcsTab:BuildOutput()
				used = snapshotsDiffer(before, after)
			end
			local sources, check = nil, "none"
			if opt.type == "check" then
				sources = conditionSources(optionMods(opt, true))
				if sources then
					check = "pob"
				end
			end
			if not sources then
				local words = keywords(label)
				if #words == 0 then
					words = keywords((key:gsub("(%l)(%u)", "%1 %2")))
				end
				if #words > 0 then
					corpus = corpus or buildCorpus()
					local found, seen = {}, {}
					for _, entry in ipairs(corpus) do
						local all = true
						for _, w in ipairs(words) do
							if not entry.stems[w] then
								all = false
								break
							end
						end
						if all and not seen[entry.name] then
							seen[entry.name] = true
							found[#found + 1] = entry.name
						end
					end
					if #found > 0 then
						sources, check = found, "text"
					end
				end
			end
			list[#list + 1] = { key = key, label = label, value = value, used = used, sources = sources or {}, source_check = check }
		end
	end
	return list
end

---------------------------------------------------------------------------
-- Optimize
---------------------------------------------------------------------------

local function itemSpecOut(r)
	return {
		slot = r.slot,
		base = r.baseName,
		name = r.name,
		implicits = r.implicits,
		mods = modLines(r),
		input_index = r.index and (r.index - 1) or nil, -- 0-based, like a Python list
	}
end

local function variantChanges(rares, setup, gems)
	local changes = {}
	for _, r in ipairs(rares) do
		-- Against the input build: lines it loses ("-") and gains ("+"); kept lines aren't listed.
		if isChanged(r) then
			local where = string.format("%s (%s)", r.slot, r.baseName)
			if not r.index then
				changes[#changes + 1] = where .. ": new rare"
			end
			local reasons = {}
			for _, bad in ipairs(r.invalidImplicits or {}) do
				reasons[bad.line] = reasons[bad.line] or bad.reason
			end
			local implicits = r.inputImplicits or {}
			for _, line in ipairs(linesMissing(implicits, r.implicits)) do
				local reason = reasons[line]
				changes[#changes + 1] = string.format("%s: - '%s'", where, line) .. (reason and " (invalid: " .. reason .. ")" or "")
			end
			if r.index then
				for _, line in ipairs(linesMissing(r.implicits, implicits)) do
					changes[#changes + 1] = string.format("%s: + '%s' (base implicit)", where, line)
				end
			end
			reasons = {}
			for _, bad in ipairs(r.invalid or {}) do
				reasons[bad.line] = reasons[bad.line] or bad.reason
			end
			local final = modLines(r)
			for _, line in ipairs(linesMissing(r.inputLines or {}, final)) do
				local reason = reasons[line]
				changes[#changes + 1] = string.format("%s: - '%s'", where, line) .. (reason and " (invalid: " .. reason .. ")" or "")
			end
			for _, line in ipairs(linesMissing(final, r.inputLines or {})) do
				changes[#changes + 1] = string.format("%s: + '%s'", where, line)
			end
		end
	end
	if setup and gems then
		for k, orig in ipairs(setup.original) do
			if gems[k] ~= orig.gemData then
				changes[#changes + 1] = string.format("Main skill support: %s -> %s", orig.gemData.name, gems[k].name)
			end
		end
	end
	return changes
end

-- (a totem's gem comes before the skill it holds)
local function mainSupportNames(b, mainIndex, payload)
	local names = {}
	local group = mainIndex and payload.skills and payload.skills[mainIndex]
	for i, gem in ipairs(group and group.gems or {}) do
		if i > (group.held and 2 or 1) then
			names[#names + 1] = gem.name
		end
	end
	return names
end

local function summary(result, ctx, opts)
	result.xml = nil
	local out = build.calcsTab.mainOutput or {}
	result.objective = ctx.num(out[opts.objective]) or 0
	result.secondary = ctx.num(out.TotalEHP) or 0
	return result
end

-- The +attribute travel nodes (each +5 to Strength, Dexterity or Intelligence, chosen per node): what
-- they give. For each attribute A, all of them on A, and, when that leaves another attribute short of the
-- gear's and gems' requirements, just enough of them on that attribute to cover it with the rest on A.
-- The best key wins (requirements, constraints, damage, then EHP); on a tie, the build's own setting, then
-- the simpler one. Skipped for an imported build (its tree is kept as it is) and a tree without them.
local ATTRIBUTES = { "strength", "dexterity", "intelligence" }
local ATTRIBUTE_STAT = { strength = "Str", dexterity = "Dex", intelligence = "Int" }
local PER_NODE = 5 -- every attribute travel node gives +5

local function attributeNodeCount()
	local n = 0
	for _, node in pairs(build.spec.allocNodes or {}) do
		if node.isAttribute then
			n = n + 1
		end
	end
	return n
end

local function lowerOrNil(v)
	return type(v) == "string" and v:lower() or nil
end

local function cleanSplit(split, pref)
	local out, any = {}, false
	for _, a in ipairs(ATTRIBUTES) do
		local n = type(split) == "table" and tonumber(split[a]) or 0
		if a ~= pref and n and n > 0 then
			out[a], any = math.floor(n), true
		end
	end
	return any and out or nil
end

local function sameSplit(x, y)
	for _, a in ipairs(ATTRIBUTES) do
		if ((x or {})[a] or 0) ~= ((y or {})[a] or 0) then
			return false
		end
	end
	return true
end

-- Returns pref, split, and the number of attribute nodes (0: none, or not picked).
local function pickAttributes(ctx, payload, opts, deadline, tick)
	local givenPref = lowerOrNil(payload.attribute_preference)
	local givenSplit = cleanSplit(payload.attribute_split, givenPref)
	if not ctx.pickAttributes then
		return payload.attribute_preference, payload.attribute_split, 0, false
	end
	local best, nodes, cut
	local done = {} -- trials already made, by setting: the same setting isn't tried twice
	-- one trial; returns the attributes and requirements it came out with (copied: the next trial
	-- rebuilds PoB's output). The first assembles the build; the others change only its attribute passives. What a
	-- caller reports is always assembled again after the pick, never one of these.
	local function try(pref, split)
		local id = pref or "strength" -- PoB's own default
		for _, a in ipairs(ATTRIBUTES) do
			id = id .. "|" .. tostring(split and split[a] or 0)
		end
		if done[id] then
			return done[id]
		end
		if nodes and not opts.assemble_every_trial then
			ctx.switchAttributes(pref, split)
		else
			local trial = shallowCopy(payload)
			trial.attribute_preference, trial.attribute_split = pref, split
			ctx.assemble(trial)
		end
		if tick then
			tick()
		end
		nodes = nodes or attributeNodeCount()
		local out = build.calcsTab.mainOutput or {}
		local key = makeKey(out, opts)
		if better(key, best and best.key) then
			best = { pref = pref, split = split, key = key }
		end
		local seen = {}
		for _, stat in pairs(ATTRIBUTE_STAT) do
			seen[stat], seen["Req" .. stat] = out[stat] or 0, out["Req" .. stat] or 0
		end
		done[id] = seen
		return seen
	end
	try(givenPref, givenSplit) -- the build as it is
	if nodes == 0 then
		return payload.attribute_preference, payload.attribute_split, 0, false
	end
	local order = { givenPref or "strength" } -- PoB's own default is Strength
	for _, a in ipairs(ATTRIBUTES) do
		if a ~= order[1] then
			order[#order + 1] = a
		end
	end
	local function late()
		cut = cut or (deadline ~= nil and now() > deadline)
		return cut
	end
	for _, main in ipairs(order) do
		if late() then
			break -- out of time: the best setting tried so far (the build as it is, at least)
		end
		local out = try(main, nil) -- the build as it is, again, when that's its setting
		-- cover what the other attributes are short of, then check once more (increased attributes)
		local split, used = {}, 0
		for _ = 1, 2 do
			local short = false
			for _, a in ipairs(ATTRIBUTES) do
				local stat = ATTRIBUTE_STAT[a]
				local need = out["Req" .. stat] - out[stat]
				if a ~= main and need > 0 then
					local more = math.ceil(need / PER_NODE)
					split[a] = (split[a] or 0) + more
					used = used + more
					short = true
				end
			end
			if not short or used >= nodes or late() then
				break -- met, or it would take every node (another attribute's own trial), or out of time
			end
			out = try(main, shallowCopy(split))
		end
	end
	if best.pref == givenPref and sameSplit(best.split, givenSplit) then
		return payload.attribute_preference, payload.attribute_split, nodes, cut
	end
	if best.pref == "strength" and not best.split and not givenPref and not givenSplit then
		return payload.attribute_preference, payload.attribute_split, nodes, cut -- PoB's own default: nothing to set
	end
	return best.pref, best.split, nodes, cut
end

-- "Attribute nodes: 4 strength, 6 intelligence" when the pick differs from what the build asked for.
-- "4 strength, 6 intelligence": what `nodes` attribute passives give with this setting.
local function describeAttributes(pref, split, nodes)
	local parts, used = {}, 0
	for _, a in ipairs(ATTRIBUTES) do
		local n = (split or {})[a]
		if n and a ~= pref then
			n = math.min(n, nodes - used)
			if n > 0 then
				parts[#parts + 1] = string.format("%d %s", n, a)
				used = used + n
			end
		end
	end
	if nodes - used > 0 then
		parts[#parts + 1] = string.format("%d %s", nodes - used, pref or "strength")
	end
	return table.concat(parts, ", ")
end

local function attributeChange(askedPref, askedSplit, pref, split, nodes, changes)
	askedPref, pref = lowerOrNil(askedPref), lowerOrNil(pref)
	askedSplit, split = cleanSplit(askedSplit, askedPref), cleanSplit(split, pref)
	if nodes == 0 or (askedPref == pref and sameSplit(askedSplit, split)) then
		return changes
	end
	local asked = (askedPref or askedSplit)
		and string.format(" (asked: %s)", describeAttributes(askedPref, askedSplit, nodes)) or ""
	table.insert(changes, 1, "Attribute nodes: " .. describeAttributes(pref, split, nodes) .. asked)
	return changes
end

---------------------------------------------------------------------------
-- The second roll
---------------------------------------------------------------------------

-- The search changes one piece at a time, so a requirement (an attribute, Spirit) stays on the piece that was rolled
-- first, usually a weapon, where it takes the place of a damage mod: moving it means changing two pieces at once. So
-- every free mod is rolled once more from the locked ones, the last piece first, then refined like the first time.
-- `from` is the gear found so far: { rares, runes, state (the main skill's supports) }; it isn't changed. Returns the
-- new gear as { rares, runes } when it's better in the search's own order, with the live build left as that gear. nil
-- when it isn't (more EHP at the same damage is no reason to change every piece), when no mod is free, or when the time's safety net cut it short (tracker.timedOut).
function M.rollAgain(ctx, b, mainIndex, from, opts, tracker, deadline)
	local free = false
	for _, r in ipairs(from.rares) do
		free = free or r.dropped or false
		for _, mod in ipairs(r.mods) do
			free = free or not mod.locked
		end
	end
	if not free or past(tracker, deadline) then
		return nil
	end
	local function measure()
		tracker.evaluations = tracker.evaluations + 1
		return makeKey(build.calcsTab:GetMiscCalculator()(nil, opts.objective == "FullDPS"), opts)
	end
	local function load(rares)
		liveRunes = copyRunes(from.runes)
		ctx.assemble(variantPayload(b, rares, mainIndex, from.state))
	end
	load(from.rares)
	local before = measure()
	local rares, count = copyRares(from.rares), #from.rares
	for _, r in ipairs(rares) do
		local locked = {}
		for _, mod in ipairs(r.mods) do
			if mod.locked then
				locked[#locked + 1] = mod
			end
		end
		r.mods, r.dropped = locked, nil
	end
	load(rares)
	for i = count, 1, -1 do
		local done = count - i
		fillRare(ctx, rares[i], opts, tracker, deadline, { done = done, total = count,
			message = string.format("refining rares %d/%d (%s)", done + 1, count, rares[i].slot) })
	end
	fillPass(ctx, rares, opts, tracker, deadline, "refining rares", true)
	fillRunes(ctx, rares, opts, tracker, deadline, "refining runes")
	local after = measure()
	after[5], before[5] = 0, 0 -- EHP
	if tracker.timedOut or not better(after, before) then
		return nil
	end
	return { rares = rares, runes = copyRunes(liveRunes) }
end

-- Does version a go before c by `key`? At the same damage the first search's goes before the second roll's.
local function goesFirst(a, c, key)
	local x, y = a[key], c[key]
	if (a.again or false) ~= (c.again or false) and x[1] == y[1] and x[2] == y[2] and x[3] == y[3] and x[4] == y[4] then
		return not a.again
	end
	return better(x, y)
end

-- Scored versions in the order they rank (one that sustains first, then the usual order), and the most damaging one,
-- as the damage search ranks it.
local function rankVersions(list)
	local sorted, top = { unpack(list) }, nil
	for _, variant in ipairs(list) do
		if variant.role ~= "sustain fix" and (not top or goesFirst(variant, top, "searchKey")) then
			top = variant
		end
	end
	t_sort(sorted, function(a, c)
		if goesFirst(a, c, "key") then
			return true
		elseif goesFirst(c, a, "key") then
			return false
		end
		return a.order < c.order
	end)
	return sorted, top
end

-- What the best version that sustains loses against the most damaging one, which can't, when that one keeps the
-- requirements and targets as well; rounded to a tenth of a percent, so float noise never decides it. nil otherwise.
local function manaLoss(first, top)
	if top and first and first ~= top and first.sustained and not top.sustained
		and first.key[1] == top.key[1] and first.key[2] == top.key[2] and top.objective > 0 then
		return m_floor((1 - first.objective / top.objective) * 1000 + 0.5) / 1000
	end
	return nil
end

-- Is `variant` at least as close to every target as `other`, and at least as damaging?
local function noWorse(variant, other)
	for name, target in pairs(other.constraint_report) do
		local mine = variant.constraint_report[name]
		if target.target and mine.target - (mine.value or 0) > m_max(0, target.target - (target.value or 0)) + 1e-3 then
			return false
		end
	end
	return variant.objective >= other.objective
end

-- The answer and the versions beside it, out of the first search's (`today`) and, when the second roll found better gear,
-- that gear's (`again`; else empty). mana and againMana say what each one's mana step did. Returns the versions, the
-- answer first, and what to say of the mana. Paying for mana may cost too much: when the best build that sustains loses
-- more than sustain_max_loss of the most damaging one's damage, the most damaging one is the answer, marked as unable
-- to sustain, with the one that sustains right after it. But an answer of the first search that sustains is never given
-- up for one that can't, not even one that alone reaches the targets asked for: that one only comes beside it
-- (kept_lasting, when it's for the damage). One the character can't use (an attribute or Spirit short) is no answer.
function M.choose(today, again, opts, mana, againMana)
	local firsts, firstTop = rankVersions(today)
	local answer = firsts[1]
	local loss = manaLoss(answer, firstTop)
	if loss and loss > opts.sustain_max_loss then
		answer = firstTop
	end
	local all = { unpack(today) }
	for _, variant in ipairs(again) do
		-- When neither gear reaches the targets asked for, a little closer isn't worth losing damage or mana that lasts.
		if not answer or variant.key[1] < answer.key[1] or variant.key[2] == 0 or answer.key[2] == 0
			or (noWorse(variant, answer) and (variant.sustained or not answer.sustained)) then
			all[#all + 1] = variant
		end
	end
	local variants, top = rankVersions(all)
	if top then
		top.role = "max damage"
	end
	if answer and answer.sustained and not variants[1].sustained and variants[1].key[1] == answer.key[1] then
		for i, variant in ipairs(variants) do
			if variant.sustained then
				t_insert(variants, 1, t_remove(variants, i))
				break
			end
		end
	end
	-- one version that pays for its mana, the better one, and no more versions than the first search has
	local limit, fix = #today, nil
	for i, variant in ipairs(variants) do
		if variant.role == "sustain fix" then
			if fix then
				t_remove(variants, i)
				break
			end
			fix = variant
		end
	end
	if fix and (mana or {}).fixed ~= true then
		limit = limit + 1
	end
	-- the versions beside the answer are other sets of supports: not one that's here already, on the other roll's gear
	local seen = {}
	for i = 1, #variants do
		local variant = variants[i]
		local set = #again > 0 and variant.main_supports and variant ~= fix and { unpack(variant.main_supports) }
		if set then
			t_sort(set)
			set = t_concat(set, "|")
			variant.repeated = seen[set] and i > 1 and variant ~= top
			seen[set] = true
		end
	end
	for i = #variants, 2, -1 do
		if variants[i].repeated then
			t_remove(variants, i)
		end
	end
	for i = #variants, 2, -1 do
		if #variants > limit and variants[i] ~= top and variants[i] ~= fix then
			t_remove(variants, i)
		end
	end

	local first = variants[1]
	local sustain = mana
	if mana and againMana and first then
		-- what's said is of the version that pays (else of the answer), and the shortfall of the most damaging one
		local own = first.again and againMana or mana
		local peak = top and top.again and againMana or mana
		if own.needed or not top or top.sustained then
			sustain = shallowCopy(own)
		else
			sustain = { needed = true, fixed = true, deficit_after = 0, changes_made = 0, evaluations = 0, polish_evaluations = 0 }
		end
		if sustain.needed and peak.needed then
			sustain.deficit_before = peak.deficit_before
		end
		sustain.timed_out = mana.timed_out or againMana.timed_out
	end
	loss = sustain and manaLoss(first, top)
	if loss then
		sustain.loss, sustain.max_loss = loss, opts.sustain_max_loss
		if loss > opts.sustain_max_loss then
			if answer and answer.sustained then
				sustain.kept_lasting = true
			else
				sustain.over_limit = true
				for i, variant in ipairs(variants) do
					if variant == top then
						t_remove(variants, i)
						break
					end
				end
				t_insert(variants, 1, top)
			end
		end
	end
	return variants, sustain
end

function M.optimize(b, options, ctx)
	local opts = readOptions(options)
	-- A rare's level requirement is 80% of its highest mod's level (Item.lua): keep to mods a character
	-- of this level can wear.
	local wearable = m_floor((tonumber(b.level) or 90) + 1) / 0.8
	opts.item_level = m_max(1, m_min(opts.item_level, math.ceil(wearable) - 1))
	local tracker = newTracker(ctx, opts.time_budget_s)
	liveRunes, runeLevel = {}, m_floor(tonumber(b.level) or 90)
	liveCatalysts = {}
	for _, c in ipairs(b.catalysts or {}) do
		liveCatalysts[c.slot] = c
	end

	tracker.progress(0, 1, "scoring the input build", true)
	local input = summary(ctx.assemble(b), ctx, opts)
	opts.totem = type(input.totem) == "table" and input.totem.held or nil
	-- (an imported code's own number is the one it was loaded with: its first build here has bare rares)
	local totems = opts.totems
	if totems == "own" then
		totems = ctx.ownTotems or type(input.totem) == "table" and input.totem.keeps or 1
	end
	opts.totems = totems and totems > 1 and totems or nil
	local totemLimit = opts.totems and type(input.totem) == "table" and totem.limit(input.totem) or 1
	-- the build's own runes (an imported build's, soul cores too) give way to the rule's (runes.lua): the
	-- optimizer fills every socket the same way for every build
	if b.runes then
		b = shallowCopy(b)
		b.runes = nil
	end
	-- The search stops in time to rebuild every variant within the budget.
	local assembleTime = tracker.elapsed()
	-- What the attribute passives give, picked first from the build's own gear and gems (new armour bases
	-- follow it), and checked again for every variant at the end.
	local askedPref, askedSplit = b.attribute_preference, b.attribute_split
	-- (a quarter of the time budget at most: the search needs the rest)
	local pickStart = tracker.elapsed()
	local pref, split, _, cut = pickAttributes(ctx, b, opts, tracker.start + opts.time_budget_s / 4, function()
		tracker.progress(0, 1, "picking attribute passives")
	end)
	tracker.timedOut = tracker.timedOut or cut
	local pickTime = tracker.elapsed() - pickStart
	if pref ~= askedPref or split ~= askedSplit then
		b = shallowCopy(b)
		b.attribute_preference, b.attribute_split = pref, split
	end
	if ctx.pickAttributes then
		ctx.assemble(b) -- the live build is the input again, with that pick
	end
	-- each variant is assembled once, after the trials that pick its attribute passives, which take about as long as
	-- the first pick did (one the clock cut short had already taken a quarter of the time)
	local perVariant = 1 + (ctx.pickAttributes and assembleTime > 0 and pickTime / assembleTime or 0)
	-- (with the sustain fix on, one more variant and the assembly before the fix: off, the search keeps its time)
	local fixOn = opts.sustain_evaluations > 0 and 1 or 0
	local function reserveFor(each)
		return assembleTime * ((opts.top_n + fixOn) * each + 0.5 + fixOn) + 0.1
	end
	-- On a slow or busy computer the trials would leave the search nothing. They stop at the clock by themselves
	-- (each variant is still built), so they only get what's left of half the time.
	local reserve = m_max(reserveFor(1), m_min(reserveFor(perVariant), opts.time_budget_s / 2))
	local searchEnd = {
		evals = opts.max_evaluations,
		time = tracker.start + m_max(opts.time_budget_s - reserve, assembleTime),
	}
	local function phaseDeadline(fraction)
		local evals = tracker.evaluations
		-- the time is only a safety net, so it isn't split between the phases
		return { evals = m_min(searchEnd.evals, evals + m_floor((searchEnd.evals - evals) * fraction)), time = searchEnd.time }
	end
	local inputOut = build.calcsTab.mainOutput or {}
	local conditions = M.conditions(b.config, ctx)
	local charLevel = build.characterLevel or tonumber(b.level) or 90

	-- 1. Rares the build gives, validated against their base's mod pool.
	local rares, invalidMods = {}, {}
	local placed = ctx.lastItems()
	for n, entry in ipairs(placed) do
		tracker.progress(n - 1, #placed, "validating rares")
		local spec = b.items and b.items[entry.index]
		local parsed = spec and spec.raw and parseSpecRaw(spec.raw)
		if parsed and entry.slot and EDITABLE_SLOTS[entry.slot] and entry.item.rarity == "RARE" then
			local pool = basePool(parsed.baseName)
			if pool then
				local mods, invalid = validateRare(parsed, pool, opts.item_level)
				if opts.locked_mods then
					-- Only the listed lines stay; a hybrid stays if any of its lines is listed.
					for _, mod in ipairs(mods) do
						local keep = false
						for _, line in ipairs(mod.lines) do
							keep = keep or isLockedLine(opts, entry.slot, line)
						end
						mod.locked = keep
					end
				end
				-- PoB picks among same-named bases by the implicits; check against the one it picked.
				local implicits, badImplicits = validateImplicits(parsed.implicits, entry.item.base or pool.base, opts.roll)
				local r = {
					index = entry.index, slot = entry.slot, name = parsed.name, baseName = parsed.baseName,
					implicits = implicits, mods = mods, invalid = invalid, inputLines = parsed.lines,
					inputImplicits = parsed.implicits, invalidImplicits = badImplicits,
				}
				for _, bad in ipairs(badImplicits) do
					invalidMods[#invalidMods + 1] = { slot = entry.slot, item = entry.item.name, mod = bad.line, reason = bad.reason }
				end
				for _, bad in ipairs(invalid) do
					invalidMods[#invalidMods + 1] = { slot = entry.slot, item = entry.item.name, mod = bad.line, reason = bad.reason }
				end
				rares[#rares + 1] = r
			end
		end
	end

	-- 2. New rares for empty armour and jewellery slots.
	if opts.fill_empty_slots then
		tracker.progress(0, 1, "choosing bases for empty slots", true)
		local armourAttribute = mainAttribute(b, inputOut)
		local calcFunc = build.calcsTab:GetMiscCalculator()
		local useFull = opts.objective == "FullDPS"
		for _, slotName in ipairs(FILL_SLOTS) do
			local slot = build.itemsTab.slots[slotName]
			if slot and (slot.selItemId or 0) == 0 and (not slot.IsShown or slot:IsShown()) then
				local baseType = SLOT_BASE_TYPE[slotName]
				local bases = usableBases(baseType, charLevel)
				local chosen, rebases
				if baseType == "Ring" or baseType == "Amulet" or baseType == "Belt" then
					-- Jewellery: the base whose implicit helps most.
					local bestKey
					rebases = {}
					for _, base in ipairs(bases) do
						local r = { baseName = base.name, implicits = baseImplicits(base, opts.roll), mods = {}, slot = slotName }
						local item = makeItem(r)
						if item.base and #unparsedLines(item) == 0 and build.itemsTab:IsItemValidForSlot(item, slotName) then
							rebases[#rebases + 1] = base
							tracker.evaluations = tracker.evaluations + 1
							local key = makeKey(calcFunc({ repSlotName = weaponSet.slot(slotName), repItem = item }, useFull), opts)
							if better(key, bestKey) then
								chosen, bestKey = base, key
							end
						end
					end
				else
					-- Armour: the main attribute's armour type, the highest level one the character can wear.
					local tag = ARMOUR_TAG[armourAttribute]
					for _, base in ipairs(bases) do
						if base.tags[tag] then
							local lvl, best = base.req.level or 1, chosen and (chosen.req.level or 1)
							if not chosen or lvl > best or (lvl == best and armourScore(base) > armourScore(chosen)) then
								chosen = base
							end
						end
					end
				end
				if chosen then
					rares[#rares + 1] = {
						slot = slotName, name = "Optimizer " .. slotName, baseName = chosen.name,
						implicits = validateImplicits(baseImplicits(chosen, opts.roll), chosen, opts.roll), mods = {}, invalid = {},
						rebases = rebases,
					}
				end
			end
		end
	end

	-- 3. Live build with the validated rares and the new bases, then fill.
	local mainIndex = ctx.lastMainGroupIndex()
	tracker.progress(0, 1, "assembling validated build", true)
	ctx.assemble(variantPayload(b, rares, nil, nil))
	-- New rares are appended after the input items, in order.
	for _, r in ipairs(rares) do
		if not r.index then
			local slot = build.itemsTab.slots[weaponSet.slot(r.slot)]
			if not slot or (slot.selItemId or 0) == 0 then
				r.dropped = true
			end
		end
	end
	-- With locked_mods, each input rare starts again from its locked lines, and keeps its
	-- validated mods if the refill isn't better.
	fillPass(ctx, rares, opts, tracker, phaseDeadline(0.45), "filling rares", opts.locked_mods ~= nil)
	fillRunes(ctx, rares, opts, tracker, phaseDeadline(0.1), "filling runes")

	-- 4. Supports of the main skill.
	local setup = supportSetup(ctx, b)
	local beam
	if setup then
		beam = tuneSupports(ctx, setup, opts, tracker, phaseDeadline(0.7))
	end

	-- 5. Refill the rares around the best support set.
	local best = beam and beam[1]
	local liveIsBest = false -- the live build has the best support set
	if tracker.evaluations < searchEnd.evals and now() + 2 * assembleTime < searchEnd.time then
		ctx.assemble(variantPayload(b, rares, mainIndex, best and supportStateFor(setup, best.gems)))
		liveIsBest = true
		fillPass(ctx, rares, opts, tracker, phaseDeadline(0.9), "refining rares", true)
		fillRunes(ctx, rares, opts, tracker, searchEnd, "refining runes")
	elseif #rares > 0 then
		tracker.stoppedEarly = true
		tracker.timedOut = tracker.timedOut or tracker.evaluations < searchEnd.evals
	end

	-- 6. The most damaging build found can't pay its main skill's mana cost: buy sustain back at the lowest
	-- damage cost (fixSustain), with its own evaluations. The damage search above is the same either way.
	local maxRares, maxRunes = rares, copyRunes(liveRunes)
	local searchEvals, searchStop = tracker.evaluations, now()
	-- Pays for the mana of the live build, which has the best support set and this gear (copied, not changed). Returns
	-- what it did and, when that build couldn't pay and now can, the version: { gems, rares, runes }.
	-- Its size is its evaluations alone, however long the search took, so the answer doesn't depend on the
	-- computer. (The clock, `time`, is only a net against a hang.)
	local function payForMana(gear, time)
		tracker.evaluations = tracker.evaluations + 1
		local key = makeKey(build.calcsTab:GetMiscCalculator()(nil, opts.objective == "FullDPS"), opts)
		if key.deficit <= 0 then
			return { needed = false }
		end
		-- the gems are tuned in the live build's main group, assembled again since supportSetup
		local live
		if setup and best then
			live = shallowCopy(setup)
			live.sg = build.skillsTab.socketGroupList[build.mainSocketGroup]
			if not live.sg or #live.sg.gemList ~= #setup.sg.gemList then
				live = nil
			end
		end
		local paying, gearRunes = copyRares(gear), copyRunes(liveRunes)
		local stopped, startEvals, timedOut = tracker.stoppedEarly, tracker.evaluations, tracker.timedOut
		tracker.timedOut = false
		local fixed = fixSustain(ctx, paying, live, live and best.gems, opts, tracker,
			{ evals = tracker.evaluations + opts.sustain_evaluations, time = time })
		tracker.stoppedEarly = stopped -- the fix's own limit isn't the search stopping early
		local info = { needed = true, fixed = fixed.fixed, deficit_before = fixed.before, deficit_after = fixed.after,
			changes_made = fixed.steps, evaluations = tracker.evaluations - startEvals, polish_evaluations = fixed.polish,
			timed_out = tracker.timedOut or nil }
		tracker.timedOut = tracker.timedOut or timedOut
		local paidRunes = copyRunes(liveRunes)
		liveRunes = gearRunes
		-- (without the live group to tune, the fix kept the best support set)
		return info, fixed.fixed and { gems = fixed.gems or (best and best.gems), rares = paying, runes = paidRunes } or nil
	end
	local sustain, fixed
	if opts.sustain_evaluations > 0 then
		if not liveIsBest then
			ctx.assemble(variantPayload(b, rares, mainIndex, best and supportStateFor(setup, best.gems)))
		end
		sustain, fixed = payForMana(maxRares, searchStop + opts.time_budget_s) -- the whole time budget again
	end
	local fixTime = now() - searchStop -- the scoring below keeps the time it had

	-- 7. Rebuild every variant exactly as the score op would, and rank them: one that sustains first (an
	-- unsustainable number can't be trusted) unless that costs too much damage, then the usual order. The
	-- sustain fix, when there is one, is scored beside the damage search's variants (top_n + 1 in all), so the
	-- damage it cost shows.
	local rankOpts = shallowCopy(opts)
	rankOpts.sustain = "flag"
	local sopts = shallowCopy(opts)
	sopts.sustain = "deficit"
	-- what there is to score of some gear: the version that pays for its mana, when there is one, and the gear with
	-- every one of the search's support sets: the most damaging after rescoring isn't always its first
	local function statesOf(gear, gearRunes, paid)
		local states = {}
		if paid then
			states[1] = { gems = setup and paid.gems or false, rares = paid.rares, role = "sustain fix", opts = sopts, runes = paid.runes }
		end
		for _, entry in ipairs(beam or { { gems = false } }) do
			states[#states + 1] = { gems = entry.gems, rares = gear, opts = rankOpts, runes = gearRunes }
		end
		return states
	end
	local variants = {}
	-- one version, rebuilt and scored: the v-th of `count`, its attribute trials stopping at `deadline`
	local function scored(st, v, count, deadline)
		local gems = st.gems
		local changedItems = {}
		for _, r in ipairs(st.rares) do
			if isChanged(r) then
				changedItems[#changedItems + 1] = itemSpecOut(r)
			end
		end
		tracker.progress(v - 1, count, string.format("scoring variants %d/%d", v, count), true)
		local state = gems and supportStateFor(setup, gems) or nil
		local payload = variantPayload(b, st.rares, mainIndex, state, st.runes)
		local nodes, cut
		-- out of time, the variant keeps the build's setting (the trials stop, the variants are all scored);
		-- a pick never gives up sustain for damage (the sustain fix keeps its shortfall first)
		payload.attribute_preference, payload.attribute_split, nodes, cut = pickAttributes(ctx, payload, st.opts,
			deadline, function()
				tracker.progress(v - 1, count, string.format("scoring variants %d/%d", v, count))
			end)
		tracker.timedOut = tracker.timedOut or cut
		local result = ctx.assemble(payload)
		local out = build.calcsTab.mainOutput or {}
		local report, met = constraintReport(out, opts.constraints)
		local xml = build:SaveDB("exalt-engine")
		local key = makeKey(out, rankOpts)
		local all = opts.totems and totem.forTotems(out, opts.totems, manaSustain.TOLERANCE)
		local totemsPaid = all and { target = opts.totems, paid = all.paid, short = object(all.short), total = all.total } or nil
		return {
			key = key,
			searchKey = makeKey(out, opts), -- as the damage search ranks it
			order = v,
			role = st.role,
			sustained = key.deficit == 0,
			objective = ctx.num(out[opts.objective]) or 0,
			secondary = ctx.num(out.TotalEHP) or 0,
			result = result,
			items = changedItems,
			main_supports = mainSupportNames(b, mainIndex, payload),
			changes = (function()
				local list = attributeChange(askedPref, askedSplit, payload.attribute_preference, payload.attribute_split,
					nodes, variantChanges(st.rares, setup, gems or nil))
				list[#list + 1] = runeChange(st.runes)
				return list
			end)(),
			-- by slot: the build's `runes` (build_format.CandidateBuild); none when no item takes runes
			runes = st.runes and next(st.runes) and copyRunes(st.runes) or nil,
			catalysts = payload.catalysts,
			attribute_preference = payload.attribute_preference,
			attribute_split = payload.attribute_split,
			constraints_met = met,
			constraint_report = report,
			xml = xml,
			totems = totemsPaid,
		}
	end
	local states = statesOf(maxRares, maxRunes, fixed)
	for v, st in ipairs(states) do
		variants[v] = scored(st, v, #states, tracker.start + opts.time_budget_s + fixTime - assembleTime * (#states - v + 1))
	end

	-- The free mods once more, the last piece first. It has what the damage search left of its evaluations and of its
	-- time (paying for mana and scoring took none of that). Gear that's better gets its own mana step, in what the first
	-- one left of its time, and its versions are scored like the first ones, in the time set aside for scoring and what
	-- the second roll left. Not when this computer already ran out of time.
	local newMana
	if opts.second_roll and not tracker.timedOut then
		local searchClock = searchEnd.time + now() - searchStop -- the search's time limit, as if it went on from here
		local found = M.rollAgain(ctx, b, mainIndex,
			{ rares = maxRares, runes = maxRunes, state = best and supportStateFor(setup, best.gems) }, opts, tracker,
			{ evals = tracker.evaluations + opts.max_evaluations - searchEvals, time = searchClock })
		if found then
			local paid
			local manaStart = now()
			if opts.sustain_evaluations > 0 then
				newMana, paid = payForMana(found.rares, now() + opts.time_budget_s - fixTime)
			end
			states = statesOf(found.rares, found.runes, paid)
			local stop = searchClock + reserve + now() - manaStart
			for v, st in ipairs(states) do
				local variant = scored(st, v, #states, stop - assembleTime * (#states - v + 1))
				variant.again, variant.order = true, #variants + 1
				variants[#variants + 1] = variant
			end
		end
	end
	-- The main skill stays the build's own, by name: a version whose main skill changed (a group moved
	-- under it) is no answer for this build, so it is left out. An imported build's is the one its code
	-- has (ctx.mainSkillName), others' the input's.
	local mainSkill, changedMain = ctx.mainSkillName or input.mainSkill, nil
	local function changedTo(variant) -- what it scores instead, nil when it's still the build's own
		local got = variant.result and variant.result.mainSkill
		if opts.totem and not (variant.result and variant.result.totem and variant.result.totem.held) then
			return tostring(got) .. " without its totem"
		end
		return got ~= mainSkill and (got and tostring(got) or "no skill") or nil
	end
	if mainSkill then
		local kept = {}
		for _, variant in ipairs(variants) do
			local other = changedTo(variant)
			if other then
				changedMain = changedMain or other
			else
				kept[#kept + 1] = variant
			end
		end
		if #kept == 0 and changedMain then
			error("the optimizer kept no version of this build: in each, the new gear or supports made Path of "
				.. "Building score " .. changedMain .. " as the main skill instead of " .. mainSkill
				.. ". The build itself is unchanged", 0)
		end
		variants = kept
	end
	local today, again = {}, {}
	for _, variant in ipairs(variants) do
		t_insert(variant.again and again or today, variant)
	end
	variants, sustain = M.choose(today, again, opts, sustain, newMana)
	for _, variant in ipairs(variants) do
		variant.key, variant.order, variant.searchKey, variant.again, variant.repeated = nil, nil, nil, nil, nil
	end
	local searched, stoppedEarly, timedOut = tracker.evaluations, tracker.stoppedEarly, tracker.timedOut

	-- 8. A second version, for a build that keeps up several totems: everything above pays for one. From the most
	-- damaging gear again, with its own evaluations and its own time net, pay for all of them (fixSustain's totems). It
	-- comes back beside the variants, never among them: which one goes first is the caller's to say.
	local allTotems
	if opts.totems and opts.objective == "CombinedDPS" and opts.sustain_evaluations > 0 then
		local start = now()
		-- pays for `wanted` totems, or as many as it can: what fixSustain says of it and the version, when it keeps up
		-- several. nil when only one may stand
		local function payFor(wanted)
			local from = copyRares(maxRares)
			ctx.assemble(variantPayload(b, from, mainIndex, best and supportStateFor(setup, best.gems), maxRunes))
			liveRunes = copyRunes(maxRunes)
			local info = (build.calcsTab.mainOutput or {}).ExaltTotem
			-- (no more than may stand: the number is the player's own build's, and this one may have a lower limit)
			local target = type(info) == "table" and info.bond and m_min(wanted, m_max(totemLimit, totem.limit(info))) or 1
			if target < 2 then
				return nil
			end
			local live
			if setup and best then
				live = withFont(setup)
				live.sg = build.skillsTab.socketGroupList[build.mainSocketGroup]
				if not live.sg or #live.sg.gemList ~= #setup.sg.gemList then
					live = nil
				end
			end
			local net = now() + opts.time_budget_s
			local paid = fixSustain(ctx, from, live, live and best.gems, opts, tracker,
				{ evals = tracker.evaluations + opts.sustain_evaluations, time = net }, target)
			paid.target = target
			if paid.totems < 2 or tracker.timedOut then
				return paid
			end
			local payOpts = shallowCopy(opts)
			payOpts.sustain, payOpts.totems = "totems", paid.totems
			local variant = scored({ gems = setup and (paid.gems or (best and best.gems)) or false, rares = from,
				role = "all totems", opts = payOpts, runes = copyRunes(liveRunes) }, 1, 1, net + opts.time_budget_s / 4)
			local keeps = variant.result and variant.result.totem and variant.result.totem.keeps or 1
			if keeps < 2 or (mainSkill and changedTo(variant)) then
				return paid
			end
			variant.key, variant.order, variant.searchKey = nil, nil, nil
			local all = totem.forTotems(build.calcsTab.mainOutput, keeps, manaSustain.TOLERANCE)
			return paid, variant, all and all.total or 0
		end
		tracker.timedOut = false
		local paid, variant, total = payFor(opts.totems)
		if paid then
			allTotems = { target = opts.totems, reached = paid.totems, changes_made = paid.steps, polish_evaluations = paid.polish }
			if paid.totems > 1 and paid.totems < paid.target and not tracker.timedOut then
				-- what it changed on the way to a number it can't pay for stays in the build: start again for the number it
				-- can, once, and keep the better one
				local again, other, more = payFor(paid.totems)
				if other and not tracker.timedOut and (not variant or more > total) then
					variant = other
					allTotems.reached, allTotems.changes_made, allTotems.polish_evaluations = again.totems, again.steps, again.polish
				end
			end
			allTotems.timed_out = tracker.timedOut or nil
			allTotems.variant = variant
			allTotems.evaluations = tracker.evaluations - searched
			allTotems.elapsed_s = m_floor((now() - start) * 1000 + 0.5) / 1000
		end
	end
	tracker.progress(1, 1, "done", true)
	return {
		input = input,
		invalid_mods = invalidMods,
		variants = variants,
		main_skill_changed = changedMain and true or nil, -- some versions were left out for it
		conditions = conditions,
		sustain = sustain,
		all_totems = allTotems, -- the version that pays for several totems (`variant`), when there is one
		evaluations = searched,
		elapsed_s = m_floor(tracker.elapsed() * 1000 + 0.5) / 1000,
		stopped_early = stoppedEarly,
		timed_out = timedOut,
		options = object({
			item_level = opts.item_level, roll = opts.roll, objective = opts.objective, top_n = opts.top_n,
			time_budget_s = opts.time_budget_s, max_evaluations = opts.max_evaluations, fill_empty_slots = opts.fill_empty_slots,
			sustain_evaluations = opts.sustain_evaluations, sustain_max_loss = opts.sustain_max_loss,
			second_roll = opts.second_roll,
		}),
	}
end

---------------------------------------------------------------------------
-- Other supports on a player's own build
---------------------------------------------------------------------------

-- Supports a player has for something Path of Building counts as nothing (Zenith needs nearly full mana, Ice Bite a
-- frozen enemy, Momentum distance moved): trading one away would look free, so they stay. So do the two that repeat
-- the skill at the price of a cooldown: Path of Building counts one ignite, bleed or poison a cooldown for all the
-- repeats, so the number rises without them for nothing real.
local OWN_STAYS = {
	SupportZenithPlayer = true,
	SupportZenithPlayerTwo = true,
	SupportIceBitePlayer = true,
	SupportIceBitePlayerTwo = true,
	SupportMomentumPlayer = true,
	SupportZarokhsRefrainPlayer = true,
	SupportZarokhsRevoltPlayer = true,
}
-- (options.stays_when_idle, by name: supports with a bonus that needs something, like Vorana's Siege and an enemy on
-- its own. Such a one stays too when the number isn't lower without it: the player has it for that something.)
-- A swap that adds less than this isn't worth telling a player to make: their own support goes back.
M.SWAP_WORTH = 0.01

-- The player's gems back in their own places; what's new fills the others, in order.
local function inPlace(original, gems)
	local out, rest, used = {}, {}, {}
	for _, g in ipairs(gems) do
		local at
		for k = 1, #original do
			if not used[k] and original[k] == g then
				at = k
				break
			end
		end
		if at then
			used[at], out[at] = true, g
		else
			rest[#rest + 1] = g
		end
	end
	for k = 1, #original do
		if not out[k] then
			out[k] = table.remove(rest, 1)
		end
	end
	return out
end

-- Try other supports for the main skill on the build exactly as it is loaded: gear, tree and other skills stay.
-- First the most damage, short of no more mana a second and no more of any requirement than the build already is.
-- Then, when its mana doesn't last, the most damage with mana that does. Each search has its own evaluation limit;
-- the time budget is for both. Returns { sets = { { role, places, swaps = { { from, to, no_damage } },
-- objective, deficit } }, own = { objective, deficit }, evaluations, elapsed_s, stopped_early, timed_out }.
-- A search that finds nothing worth a swap adds no set. ctx: lastMainGroupIndex, progress and the support checks.
function M.ownSupports(b, options, ctx)
	local opts = readOptions(options)
	opts.sustain = nil
	local tracker = newTracker(ctx, opts.time_budget_s)
	liveRunes, liveCatalysts = {}, {}
	local useFull = opts.objective == "FullDPS"
	local out = { sets = {} }
	local function done()
		out.evaluations, out.elapsed_s = tracker.evaluations, m_floor(tracker.elapsed() * 100 + 0.5) / 100
		out.stopped_early, out.timed_out = tracker.stoppedEarly, tracker.timedOut
		return out
	end
	local setup = supportSetup(ctx, b, OWN_STAYS)
	if not setup or #setup.alternatives == 0 then
		return done()
	end
	local original = {}
	local function readSetup()
		original = {}
		for k, o in ipairs(setup.original) do
			original[k] = o.gemData
		end
	end
	readSetup()
	applyGems(setup, original)
	tracker.evaluations = tracker.evaluations + 1
	local asIs = build.calcsTab:GetMiscCalculator()(nil, useFull)
	opts.totem = type(asIs.ExaltTotem) == "table" and asIs.ExaltTotem.held or nil
	-- (a build that keeps up several totems must still pay for them all)
	local keeps = opts.totems == "own" and type(asIs.ExaltTotem) == "table" and asIs.ExaltTotem.keeps or 1
	opts.totems = keeps > 1 and keeps or nil
	local ownShare = opts.totems and totem.forTotems(asIs, opts.totems, manaSustain.TOLERANCE).share
	local own = makeKey(asIs, opts)
	out.own = { objective = own[4], deficit = own.deficit }
	if own[4] <= 0 then
		return done()
	end
	local short = shortOf(asIs)
	-- Does the player's k-th support add damage, by Path of Building's count? (the build without it)
	local function addsDamage(k)
		applyGems(setup, original)
		local gem = setup.sg.gemList[setup.positions[k]]
		gem.enabled, gem.supportEffect = false, nil
		tracker.evaluations = tracker.evaluations + 1
		local without = makeKey(build.calcsTab:GetMiscCalculator()(nil, useFull), opts)
		gem.enabled = true
		applyGems(setup, original)
		return without[4] < own[4] * 0.999
	end
	local whenIdle, stays, idle = {}, shallowCopy(OWN_STAYS), {}
	for _, name in ipairs(type(options.stays_when_idle) == "table" and options.stays_when_idle or {}) do
		whenIdle[name] = true
	end
	for k, g in ipairs(original) do
		idle[g] = not addsDamage(k)
		if idle[g] and whenIdle[g.name] then
			stays[g.grantedEffect.id] = true
		end
	end
	setup = supportSetup(ctx, b, stays)
	if setup and opts.totems then
		setup = withFont(setup)
	end
	if not setup or #setup.alternatives == 0 then
		return done()
	end
	readSetup()
	local function search(role, sustain, share)
		local sopts = shallowCopy(opts)
		sopts.allowed_short, sopts.allowed_deficit, sopts.sustain = short, own.deficit, sustain
		sopts.allowed_share = ownShare or nil
		local deadline = { evals = tracker.evaluations + opts.max_evaluations, time = tracker.start + opts.time_budget_s * share }
		local message = role == "lasts" and "trying supports whose mana lasts" or "trying other supports"
		local found = tuneSupports(ctx, setup, sopts, tracker, deadline, nil, message, 2)[1]
		local want = found.key
		if want[1] > 0 or want[2] > own[2] or want[3] > 0 then
			return nil
		end
		local gems = inPlace(original, found.gems)
		-- Put the player's supports back wherever that costs next to nothing, the cheapest first. The most all of it
		-- may cost together is SWAP_WORTH. Any of theirs may go in any new one's place.
		local calcFunc = build.calcsTab:GetMiscCalculator()
		while true do
			local back, best
			for j = 1, #original do
				local gone = true
				for _, g in ipairs(gems) do
					gone = gone and g ~= original[j]
				end
				for k = 1, #gems do
					local new = true
					for _, g in ipairs(original) do
						new = new and g ~= gems[k]
					end
					if gone and new and fitsState(gems, k, original[j]) then
						local trial = { unpack(gems) }
						trial[k] = original[j]
						trial = inPlace(original, trial)
						applyGems(setup, trial)
						tracker.evaluations = tracker.evaluations + 1
						local key = makeKey(calcFunc(nil, useFull), sopts)
						if key[1] <= want[1] and key[2] <= want[2] and key[3] <= want[3]
								and key[4] >= want[4] * (1 - M.SWAP_WORTH) and better(key, best) then
							back, best = trial, key
						end
					end
				end
			end
			if not back then
				break
			end
			gems = back
		end
		applyGems(setup, gems)
		tracker.evaluations = tracker.evaluations + 1
		local key = makeKey(calcFunc(nil, useFull), sopts)
		applyGems(setup, original)
		local swaps, places = {}, {}
		for k, g in ipairs(gems) do
			if g ~= original[k] then
				-- no_damage: the number isn't lower without it, so it says nothing about what is given up with it
				swaps[#swaps + 1] = { from = original[k].name, to = g.name, no_damage = idle[original[k]] or nil }
				places[#places + 1] = { position = setup.positions[k], name = g.name }
			end
		end
		return { role = role, swaps = swaps, places = places, objective = key[4], deficit = key.deficit }
	end
	local most = search("most damage", "cap", own.deficit > 0 and 0.6 or 1)
	if most and #most.swaps > 0 and most.objective > own[4] * (1 + M.SWAP_WORTH) then
		out.sets[1] = most
	end
	if own.deficit > 0 and not (out.sets[1] and most.deficit == 0) then
		local lasts = search("lasts", "deficit", 1)
		if lasts and #lasts.swaps > 0 and lasts.deficit == 0 and lasts.objective > 0 then
			out.sets[#out.sets + 1] = lasts
		end
	end
	return done()
end

return M
