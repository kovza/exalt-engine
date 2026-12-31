-- Exalt Engine <-> Path of Building bridge.
--
-- Long-lived headless PoB process. Reads one JSON request per line on stdin and
-- writes one JSON response per line on stdout:
--   {"id": 1, "op": "ping"}
--   {"id": 2, "op": "score", "build": {...normalised candidate, see build_format.py...}}
--   {"id": 3, "op": "score_xml", "xml": "<PathOfBuilding2>...</PathOfBuilding2>"}
--   {"id": 4, "op": "optimize", "build": {...}, "options": {...see optimizer.lua...}}
--   {"id": 5, "op": "optimize_xml", "xml": "...", "options": {...}, "config": {...}, "reset_config": [...]}
--   {"id": 6, "op": "tree_nodes"}  (every passive node id in the latest tree)
-- score_xml also takes the optional "config" and "reset_config" (see loadXml).
-- Responses: {"id": .., "ok": true, "result": {...}} or {"id": .., "ok": false, "error": "..."}
-- Long operations may first send progress lines: {"id": .., "progress": {"done": n, "total": m, "message": ".."}}
-- Everything PoB prints goes to stderr (see pob_boot.lua).
local boot = require("pob_boot")
local choices = require("choices")
local json = boot.json
local optimizer = require("optimizer")
local perSecond = require("per_second")
local parried = require("parried")
local skillWeapon = require("skill_weapon")
local manaSustain = require("mana_sustain")
local totem = require("totem")
local weaponSet = require("weapon_set")
local runes = require("runes")
local quality = require("quality")
local jewels = require("jewels")
local catalyst = require("catalyst")
local questRewards = require("quest_rewards")
local weaponMastery = require("weapon_mastery")
local conditionalBuffs = require("conditional_buffs")
local uniquePicks = require("unique_picks")

-- Make per-use skills' Boss DPS per second (see per_second.lua), and check every calculation's mana
-- sustain (mana_sustain.lua); leave out the buffs a build has only some of the time (conditional_buffs.lua). PoB's calculation modules share one table, loaded once PoB has made a build;
-- hooking it again does nothing.
local function hookPerSecond()
	local calcs = package.loaded["Modules.CalcBase"]
	if calcs and calcs.offence then
		perSecond.install(calcs)
	end
	if calcs and calcs.perform then
		manaSustain.install(calcs)
	end
	weaponMastery.install(common.classes)
	conditionalBuffs.install(data.skills)
end
hookPerSecond()

local ATTRIBUTE_NAMES = { strength = "Strength", dexterity = "Dexterity", intelligence = "Intelligence" }

-- Headline stats returned for every scored build (PoB output keys).
local HEADLINE = {
	"CombinedDPS", "TotalDPS", "TotalDot", "FullDPS", "AverageHit", "Speed", "CritChance", "CritMultiplier", "HitChance",
	"Life", "LifeUnreserved", "EnergyShield", "Mana", "ManaUnreserved", "Spirit", "SpiritUnreserved",
	"Armour", "Evasion", "TotalEHP",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"FireResistOverCap", "ColdResistOverCap", "LightningResistOverCap", "ChaosResistOverCap",
	"BlockChance", "SpellBlockChance", "LifeRegenRecovery", "ManaRegenRecovery", "EnergyShieldRegenRecovery",
	"EffectiveMovementSpeedMod", "Str", "Dex", "Int", "ManaCost",
}

local function lower(s)
	return (s or ""):lower()
end

-- PoB catches errors inside OnFrame and parks them in promptMsg (a UI popup).
-- Turn that into a real error so the request fails loudly (pob.py then restarts PoB).
local function checkPrompt()
	local msg = __mainObject__.promptMsg
	if msg then
		__mainObject__.promptMsg = nil
		msg = tostring(msg):gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%x", "")
		msg = msg:gsub("%s*Press Enter.*$", "")
		error("Path of Building error: " .. msg, 0)
	end
end

local function frame()
	runCallback("OnFrame")
	checkPrompt()
end

---------------------------------------------------------------------------
-- Lookups
---------------------------------------------------------------------------

local nodesByName -- lower(name) -> list of nodes (built lazily per tree)

-- Choice passives (one passive, several options to pick from, such as Master at Arms' "Defensive Styles":
-- Restraint, Abundance or Bait and Switch). An option is asked for by its name or as "<passive>: <option>";
-- lower(either) -> list of { choice = the choice passive, option = the option's name, effectId }.
local choiceOptions
-- This build's choice passives no option was asked for: { choice = the passive, option = the option it has
-- (Path of Building's first) }.
local choiceNotes = {}
local deliberateChoices = {} -- choice passive id -> the option asked for, or that a node asked for needed

local function indexNodes(spec)
	nodesByName = {}
	choiceOptions = {}
	for _, node in pairs(spec.nodes) do
		local name = node.dn or node.name
		if name and node.type ~= "OnlyImage" then
			local key = lower(name)
			nodesByName[key] = nodesByName[key] or {}
			table.insert(nodesByName[key], node)
		end
		if name and node.isMultipleChoiceVariant and not node.isAttribute then
			for _, option in ipairs(node.options or {}) do
				local optionName = choices.optionName(node, option)
				if optionName and option.effectId then
					local entry = { choice = node, option = optionName, effectId = option.effectId }
					for _, key in ipairs({ lower(optionName), lower(name .. ": " .. optionName) }) do
						choiceOptions[key] = choiceOptions[key] or {}
						table.insert(choiceOptions[key], entry)
					end
				end
			end
		end
	end
end

-- An option of a choice passive asked for by name: a stand-in node that needs that option (chooseVariants
-- sets it, as it does for a passive that needs one), or nil with a warning saying why it can't be had.
local function resolveOption(spec, ref, warnings)
	local entries = choiceOptions[lower(ref)]
	if not entries then
		return nil
	end
	local here, elsewhere, seen = {}, nil, {}
	for _, e in ipairs(entries) do
		local asc = e.choice.ascendancyName
		if asc and asc ~= spec.curAscendClassName then
			elsewhere = elsewhere or asc
		elseif not seen[e.effectId] then
			seen[e.effectId] = true
			here[#here + 1] = e
		end
	end
	if #here == 0 then
		table.insert(warnings, string.format("passive '%s' belongs to a different ascendancy (%s, not %s)", ref,
			tostring(elsewhere), (spec.curAscendClassName and spec.curAscendClassName ~= "None")
				and spec.curAscendClassName or "no ascendancy chosen"))
		return false
	end
	if #here > 1 then
		local names = {}
		for _, e in ipairs(here) do
			names[#names + 1] = e.choice.dn .. ": " .. e.option
		end
		table.sort(names)
		table.insert(warnings, string.format("'%s' is an option of several choice passives: ask for one of '%s'",
			ref, table.concat(names, "', '")))
		return false
	end
	local e = here[1]
	return { { dn = e.option, isOptionRequest = true, variantRequirement = { nodeId = e.choice.id, effectId = e.effectId } } }
end

local function choiceOptionName(spec, node)
	local override = spec.hashOverrides and spec.hashOverrides[node.id]
	local effectId = override and override.variantEffectId
	local tree = spec.tree.nodes[node.id] or node
	for _, option in ipairs(tree.options or {}) do
		if option.effectId == effectId then
			return choices.optionName(tree, option)
		end
	end
	return tree.options and tree.options[1] and choices.optionName(tree, tree.options[1]) or nil
end

-- Choice passives in the build that no option was asked for: they have Path of Building's first option,
-- which may not be what was meant. Say so.
local function noteDefaultChoices(spec, warnings)
	local ids = {}
	for id, node in pairs(spec.allocNodes) do
		if node.isMultipleChoiceVariant and not node.isAttribute and not deliberateChoices[id] then
			ids[#ids + 1] = id
		end
	end
	table.sort(ids)
	for _, id in ipairs(ids) do
		local node = spec.allocNodes[id]
		local name = (spec.tree.nodes[id] or node).dn -- the allocated copy carries its option's name
		local option = choiceOptionName(spec, node)
		choiceNotes[#choiceNotes + 1] = { choice = name, option = option }
		table.insert(warnings, string.format("'%s' is a choice passive and no option was asked for, so it has Path "
			.. "of Building's first option%s (ask for one as '%s: <option>')", name, option and (", " .. option) or "", name))
	end
end

-- The options this build's choice passives were set to on purpose: { choice, option }, by name.
local function chosenOptions(spec)
	local out = {}
	for id, node in pairs(spec.allocNodes) do
		if deliberateChoices[id] and node.isMultipleChoiceVariant then
			out[#out + 1] = { choice = (spec.tree.nodes[id] or node).dn, option = choiceOptionName(spec, node) }
		end
	end
	table.sort(out, function(a, b) return a.choice < b.choice end)
	return out
end

-- Pick the best node for a name: ascendancy nodes only for the chosen ascendancy,
-- prefer keystones/notables over small passives with the same name.
local function resolveNode(spec, ref, warnings)
	local id = tonumber(ref)
	if id then
		local node = spec.nodes[id]
		if not node then
			table.insert(warnings, "unknown passive node id " .. tostring(ref))
			return nil
		end
		return { node }
	end
	local candidates = nodesByName[lower(ref)]
	if not candidates then
		local option = resolveOption(spec, tostring(ref), warnings)
		if option == nil then
			table.insert(warnings, "unknown passive '" .. tostring(ref) .. "'")
		end
		return option or nil
	end
	local best, bestRank = {}, nil
	for _, node in ipairs(candidates) do
		local rank
		if node.ascendancyName then
			rank = (node.ascendancyName == spec.curAscendClassName) and 1 or nil
		elseif node.type == "Keystone" or node.type == "Notable" then
			rank = 2
		else
			rank = 3
		end
		if rank and (not bestRank or rank < bestRank) then
			best, bestRank = { node }, rank
		elseif rank and rank == bestRank then
			best[#best + 1] = node
		end
	end
	if #best == 0 then
		local other = candidates[1].ascendancyName
		table.insert(warnings, string.format("passive '%s' belongs to a different ascendancy (%s, not %s)",
			ref, tostring(other), (spec.curAscendClassName and spec.curAscendClassName ~= "None")
				and spec.curAscendClassName or "no ascendancy chosen"))
		return nil
	end
	-- Several nodes can share a name; the allocator picks whichever copy is closest.
	return best
end

-- Compare names ignoring case, apostrophes and repeated spaces ("Adonias Ego" == "Adonia's Ego").
local function looseName(s)
	local out = lower(s):gsub("\226\128\153", ""):gsub("'", ""):gsub("%s+", " ")
	return (out:gsub("^ ", ""):gsub(" $", ""))
end

local function findUnique(name)
	local wanted = looseName(name)
	for key, item in pairs(main.uniqueDB.list) do
		if looseName(item.title) == wanted or looseName(key) == wanted then
			return item
		end
	end
end

---------------------------------------------------------------------------
-- Build assembly
---------------------------------------------------------------------------

local function setLevel(level)
	build.characterLevelAutoMode = false
	build.characterLevel = level
	build.controls.characterLevel:SetText(tostring(level))
	build.configTab:BuildModList()
end

local function selectClass(spec, className, ascendName, warnings)
	local tree = spec.tree
	local classId = tree.classNameMap[className]
	if not classId then
		-- case-insensitive fallback
		for name, id in pairs(tree.classNameMap) do
			if lower(name) == lower(className) then
				classId = id
			end
		end
	end
	if not classId then
		error("unknown class '" .. tostring(className) .. "'", 0)
	end
	spec:SelectClass(classId)
	if ascendName and ascendName ~= "" then
		local asc
		for name, info in pairs(tree.ascendNameMap) do
			if lower(name) == lower(ascendName) then
				asc = info
			end
		end
		if not asc then
			error("unknown ascendancy '" .. tostring(ascendName) .. "'", 0)
		end
		if asc.classId ~= classId then
			error(string.format("ascendancy '%s' does not belong to class '%s'", ascendName, className), 0)
		end
		spec:SelectAscendClass(asc.ascendClassId)
	end
end

-- Greedy shortest-path allocation: repeatedly allocate whichever requested node
-- is currently cheapest to reach. PoB's AllocNode walks node.path (a BFS path
-- from the allocated tree), so each step is a true shortest path.
-- Some ascendancy nodes only exist once a choice node is set to one of its options (Master at Arms:
-- "Lessons in War" set to Brinerot reveals Lightning Strikes, Deadly Current and The Storm Lord).
-- Set each such choice from the nodes asked for, and ask for the choice node too, so the paths exist.
-- Two nodes needing different options of one choice can't both be had: say so.
local function chooseVariants(spec, pending, warnings)
	local chosen = {} -- choice node id -> { effectId, option name, the node that needs it }
	local keep = {}
	for _, candidates in ipairs(pending) do
		local node = candidates[1]
		local req = #candidates == 1 and node.variantRequirement
		local parent = req and req.effectId and spec.tree.nodes[req.nodeId]
		if not parent then
			keep[#keep + 1] = candidates
		else
			local optionName
			for _, option in ipairs(parent.options or {}) do
				if option.effectId == req.effectId then
					optionName = choices.optionName(parent, option)
				end
			end
			local have = chosen[parent.id]
			if not optionName then
				table.insert(warnings, string.format("passive '%s' needs an option of '%s' that this tree doesn't have",
					node.dn, parent.dn))
			elseif have and have.effectId ~= req.effectId then
				if node.isOptionRequest and have.isOption then
					table.insert(warnings, string.format("'%s' and '%s' are both options of '%s': only one can be chosen",
						have.option, optionName, parent.dn))
				else
					local mine = { node = node.dn, option = optionName, byOption = node.isOptionRequest }
					local who, other = mine, have -- the passive that needs it first, an option asked for second
					if mine.byOption then
						who, other = have, mine
					end
					local but = other.byOption and string.format("%s was asked for", other.option)
						or string.format("'%s' needs it set to %s", other.node, other.option)
					table.insert(warnings, string.format("passive '%s' needs '%s' set to %s, but %s: only one can be chosen",
						who.node, parent.dn, who.option, but))
				end
			else
				-- byOption: the first asker was an option asked for by name; isOption: any asker was
				chosen[parent.id] = have or { effectId = req.effectId, option = optionName, node = node.dn,
					parent = parent, byOption = node.isOptionRequest }
				chosen[parent.id].isOption = chosen[parent.id].isOption or node.isOptionRequest
				if not node.isOptionRequest then
					keep[#keep + 1] = candidates -- an option asked for is had through its choice passive
				end
			end
		end
	end
	for parentId, choice in pairs(chosen) do
		deliberateChoices[parentId] = choice.option
		local current = spec.hashOverrides[parentId]
		if not (current and current.variantEffectId == choice.effectId) then
			spec:SwitchVariantNode(parentId, choice.effectId)
		end
		table.insert(keep, 1, { spec.nodes[parentId] or choice.parent })
	end
	if next(chosen) then
		spec:BuildAllDependsAndPaths()
	end
	return keep
end

-- The tree jewels an imported build keeps because its passives need them (build_format.py: PATH_JEWELS). Their
-- one line is all they do. Kept here for the build being assembled only: the optimizer assembles the same
-- payload many times, so nothing is written to it.
local PATH_JEWELS = {
	["From Nothing"] = { base = "Diamond", radius = true,
		line = "Passives in radius of %s can be Allocated without being connected to your tree" },
	["Split Personality"] = { base = "Ruby", line = "Can Allocate Passive Skills from the %s's starting point" },
}
local pathJewels = {}

local function readPathJewels(spec, list, warnings)
	pathJewels = {}
	local seen, taken = {}, {}
	for _, j in ipairs(type(list) == "table" and list or {}) do
		local kind = PATH_JEWELS[j.jewel]
		local unique = kind and findUnique(j.jewel)
		local known = false -- one of the item's own versions (not PoB's "Everything" test version)
		for _, variant in ipairs(unique and unique.variantList or {}) do
			known = known or (variant == j.of and not variant:find("Test Variant", 1, true))
		end
		local socket = tonumber(j.socket)
		if not known or seen[j.jewel] or not socket or taken[socket] or not build.itemsTab.sockets[socket] then
			table.insert(warnings, string.format("the tree jewel %s (%s) isn't counted: a character can't have it there",
				tostring(j.jewel), tostring(j.of)))
		else
			seen[j.jewel], taken[socket] = true, true
			local item = new("Item"):Item(table.concat({ "Rarity: UNIQUE", j.jewel, kind.base, "Limited to: 1",
				kind.radius and "Radius: Small\nImplicits: 0" or "Implicits: 0", string.format(kind.line, j.of),
				"Corrupted" }, "\n"))
			item:BuildModList()
			pathJewels[#pathJewels + 1] = { jewel = j.jewel, of = j.of, socket = socket, equipped = false, item = item }
		end
	end
end

-- Put in each path jewel whose socket the tree has by now; true when one went in (paths have changed).
local function equipPathJewels(spec)
	local any = false
	for _, j in ipairs(pathJewels) do
		local node = spec.nodes[j.socket]
		if not j.equipped and node and node.alloc then
			build.itemsTab:AddItem(j.item, true)
			build.itemsTab.sockets[j.socket]:SetSelItemId(j.item.id)
			build.itemsTab:PopulateSlots()
			spec:BuildAllDependsAndPaths()
			j.equipped, any = true, true
		end
	end
	return any
end

-- The passives a path jewel will open once its socket, still to be bought, is taken ({ [node id] = true }): no
-- path is bought to them before that.
local function openedLater(spec, pending)
	local opened
	for _, j in ipairs(pathJewels) do
		local socket = spec.nodes[j.socket]
		local radius = not j.equipped and j.item.jewelRadiusIndex
		local keystone = radius and spec.tree.keystoneMap[j.of]
		if keystone and keystone.nodesInRadius and socket and not socket.alloc and socket.path then
			for _, candidates in ipairs(pending) do
				if candidates[1] == socket then
					opened = opened or {}
					for id, node in pairs(keystone.nodesInRadius[radius] or {}) do
						-- (PoB never lets a jewel open a socket or an ascendancy passive)
						opened[id] = id ~= j.socket and node.type ~= "Socket" and not node.ascendancyName or nil
					end
				end
			end
		end
	end
	return opened or {}
end

-- The tree jewels an imported build keeps as rolled (build_format.py: tree_jewels; jewels.lua checks them). Kept
-- here for the build being assembled only, as pathJewels.
local treeJewels = {}

local function readTreeJewels(list, warnings)
	treeJewels = {}
	local taken, limits = {}, {}
	for _, j in ipairs(pathJewels) do
		taken[j.socket] = true
	end
	for _, j in ipairs(type(list) == "table" and list or {}) do
		local name = tostring(j.name or (tostring(j.rarity):lower() .. " " .. tostring(j.base)))
		local socket = tonumber(j.socket)
		local item, dropped, given, asWritten = jewels.make(j)
		local why = not item and dropped or nil
		if item then
			local key = jewels.limitKey(item)
			if not socket or not build.itemsTab.sockets[socket] or taken[socket]
				or not build.itemsTab:IsItemValidForSlot(item, "Jewel " .. socket) then
				why = "it can't go in socket " .. tostring(j.socket)
			elseif key and (limits[key] or 0) >= item.limit then
				why = "a character can have only " .. item.limit .. " of it"
			else
				limits[key or 0] = (limits[key or 0] or 0) + 1
			end
		end
		if why then
			table.insert(warnings, string.format("tree jewel '%s' (socket %s) isn't counted: %s", name, tostring(j.socket), why))
		else
			taken[socket] = true
			treeJewels[#treeJewels + 1] = { name = name, socket = socket, item = item,
				timeless = item.base.subType == "Timeless" }
			local left = { unknown = {}, full = {} }
			for _, line in ipairs(dropped) do
				table.insert(line.full and left.full or left.unknown, line.text)
			end
			for _, x in ipairs({ { left.unknown, "Path of Building's data has no such mod or value for it" },
				{ left.full, "it can't have them beside its other mods" } }) do
				if #x[1] > 0 then
					table.insert(warnings, string.format("tree jewel '%s' (socket %s): lines left out, as %s: %s", name, socket, x[2],
						table.concat(x[1], "; ")))
				end
			end
			for _, note in ipairs(jewels.wordsNotes({ { name = name, socket = socket, given = given, left = asWritten } })) do
				table.insert(warnings, note)
			end
		end
	end
end

-- Put them in their sockets. A socket the tree doesn't take counts only when an item or another jewel grants it,
-- which Path of Building works out when it calculates.
local function equipTreeJewels(spec)
	for _, j in ipairs(treeJewels) do
		build.itemsTab:AddItem(j.item, true)
		build.itemsTab.sockets[j.socket]:SetSelItemId(j.item.id)
	end
	if #treeJewels > 0 then
		build.itemsTab:PopulateSlots()
		spec:BuildAllDependsAndPaths()
	end
end

-- After the calculation: which of them count. One in a socket the build doesn't have is taken out again (it did
-- nothing), so the build's code doesn't show it.
local function countTreeJewels(spec)
	local out, removed = {}, false
	for _, j in ipairs(treeJewels) do
		local counted = spec.allocNodes[j.socket] ~= nil
		if not counted then
			build.itemsTab.sockets[j.socket]:SetSelItemId(0)
			build.itemsTab:DeleteItem(j.item, true)
			removed = true
		end
		out[#out + 1] = { name = j.name, socket = j.socket, counted = counted, timeless = j.timeless or nil }
	end
	if removed then
		build.itemsTab:PopulateSlots()
	end
	return #out > 0 and out or nil
end

local function countNodes(nodes)
	local n = 0
	for _ in pairs(nodes) do
		n = n + 1
	end
	return n
end

local function allocatePassives(spec, refs, warnings)
	local pending = {} -- each entry: list of candidate nodes for one requested name/id
	for _, ref in ipairs(refs or {}) do
		local candidates = resolveNode(spec, ref, warnings)
		local first = candidates and candidates[1]
		local choice = first and first.isOptionRequest and spec.nodes[first.variantRequirement.nodeId]
		local reward = first and (choice or first)
		if reward and questRewards.isReward(reward) then
			-- every build has the same rewards, so two builds compare alike: the usual ones are already in
			if not questRewards.usual(reward) then
				table.insert(warnings, string.format("'%s' is a campaign quest reward, not a passive: every build is "
					.. "given the same usual ones", tostring(ref)))
			end
		elseif candidates then
			pending[#pending + 1] = candidates
		end
	end
	pending = chooseVariants(spec, pending, warnings)
	local allocated = {}
	while #pending > 0 do
		local bestIdx, bestNode, bestLen
		local later = openedLater(spec, pending)
		for i, candidates in ipairs(pending) do
			for _, node in ipairs(candidates) do
				local len = node.alloc and 0 or (node.path and #node.path)
				if len and not (len > 1 and later[node.id]) and (not bestLen or len < bestLen) then
					bestIdx, bestNode, bestLen = i, node, len
				end
			end
		end
		-- before buying a path (or giving up), use a path jewel whose socket is taken: it can make one unneeded
		if (not bestIdx or bestLen > 1) and equipPathJewels(spec) then
			goto continue
		end
		if not bestIdx then
			for _, candidates in ipairs(pending) do
				local node = candidates[1]
				local why = node.ascendancyName and "from this ascendancy's start" or "from this class's start"
				table.insert(warnings, string.format("passive '%s' cannot be reached %s (no path of passives leads to it)",
					tostring(node.dn or node.id), why))
			end
			break
		end
		table.remove(pending, bestIdx)
		if not bestNode.alloc then
			local before = countNodes(spec.allocNodes)
			local mode = spec.allocMode
			if bestNode.isOnlyWeaponSet and mode == 0 then
				spec.allocMode = weaponSet.set(1) -- a Weapon Mastery is always a weapon set's: the scored one's
			end
			local other = bestNode.isOnlyWeaponSet and weaponMastery.other(spec, bestNode, spec.allocMode)
			if not other then
				spec:AllocNode(bestNode)
			end
			spec.allocMode = mode
			if other then
				table.insert(warnings, string.format("passive '%s' cannot be reached: each weapon set gets one free Weapon "
					.. "Mastery, and the set this build is scored in already has '%s'. In the game a second one goes to another "
					.. "weapon set, which isn't scored here", tostring(bestNode.dn), tostring(other.dn)))
			elseif bestNode.alloc then
				table.insert(allocated, { id = bestNode.id, name = bestNode.dn, type = bestNode.type,
					-- what was really bought: a path jewel's passive is taken without the path PoB lists for it
					-- (and a Weapon Mastery is free)
					cost = countNodes(spec.allocNodes) - before - (bestNode.isOnlyWeaponSet and 1 or 0) })
			else
				-- PoB refused the path (a weapon set's can't start in the other set or cross a keystone or socket)
				table.insert(warnings, string.format("passive '%s' cannot be reached for its weapon set (no path of "
					.. "passives leads to it)", tostring(bestNode.dn or bestNode.id)))
			end
		end
		::continue::
	end
	return allocated
end

-- What the +attribute travel nodes give: `split` ({strength = 4} ...) nodes give those attributes, the
-- rest give `pref`; without a pref the rest keep PoB's default (Strength). Every node gives +5, so which
-- node gives what doesn't change the numbers: they're taken in id order. True when it rebuilt the tree.
local SPLIT_ORDER = { "strength", "dexterity", "intelligence" }

local function applyAttributePreference(spec, pref, split)
	local main = type(pref) == "string" and lower(pref) or nil
	local ids, setTwo = {}, {}
	for id, node in pairs(spec.allocNodes) do
		if node.isAttribute and node.allocMode == weaponSet.set(2) then
			setTwo[#setTwo + 1] = id -- weapon set 2's own: they give the main attribute
		elseif node.isAttribute then
			ids[#ids + 1] = id
		end
	end
	local changed = false
	for _, id in ipairs(setTwo) do
		local idx = main and spec:GetAttributeIndexForNodeId(id, ATTRIBUTE_NAMES[main])
		if idx and idx > 0 then
			spec:SwitchAttributeNode(id, idx)
			changed = true
		end
	end
	if #ids == 0 then
		if changed then
			spec:BuildAllDependsAndPaths()
		end
		return changed
	end
	table.sort(ids)
	local plan, next = {}, 1
	for _, a in ipairs(SPLIT_ORDER) do
		local n = type(split) == "table" and tonumber(split[a]) or 0
		if a ~= main then
			for _ = 1, math.max(0, math.floor(n)) do
				if ids[next] then
					plan[ids[next]] = ATTRIBUTE_NAMES[a]
					next = next + 1
				end
			end
		end
	end
	for i = next, #ids do
		plan[ids[i]] = ATTRIBUTE_NAMES[main or ""]
	end
	for _, id in ipairs(ids) do
		local idx = plan[id] and spec:GetAttributeIndexForNodeId(id, plan[id])
		if idx and idx > 0 then
			spec:SwitchAttributeNode(id, idx)
			changed = true
		end
	end
	if changed then
		spec:BuildAllDependsAndPaths()
	end
	return changed
end

-- What each allocated +attribute passive gave before applyAttributePreference: { [id] = its override, or false }.
local function rememberAttributes(spec)
	local asBuilt = {}
	for id, node in pairs(spec.allocNodes) do
		if node.isAttribute then
			asBuilt[id] = spec.hashOverrides[id] or false
		end
	end
	return asBuilt
end

-- The live build with only its attribute passives changed: put back as they were built first, so what the last
-- setting left on them can't stay, then set the way assemble sets them. `asBuilt` is rememberAttributes' for this build.
local function switchAttributes(spec, asBuilt, pref, split)
	for id, override in pairs(asBuilt) do
		spec.hashOverrides[id] = override or nil -- (the rebuild below puts one without an override back to the tree's own)
	end
	if not applyAttributePreference(spec, pref, split) then
		spec:BuildAllDependsAndPaths()
	end
	build.buildFlag = true
	frame()
end

-- How many +attribute travel nodes give each attribute: { strength = 4, intelligence = 6 }, or nil.
local function attributeNodeCounts(spec)
	local counts, any = {}, false
	for id, node in pairs(spec.allocNodes) do
		if node.isAttribute and node.allocMode ~= weaponSet.set(2) then -- weapon set 2's own aren't the build's split
			local override = spec.hashOverrides and spec.hashOverrides[id]
			local name = lower((override or node).dn or "")
			for _, a in ipairs(SPLIT_ORDER) do
				if ATTRIBUTE_NAMES[a] and lower(ATTRIBUTE_NAMES[a]) == name then
					counts[a] = (counts[a] or 0) + 1
					any = true
				end
			end
		end
	end
	return any and counts or nil
end

local function unparsedMods(item)
	local lines = {}
	for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {}, item.runeModLines or {} }) do
		for _, modLine in ipairs(list) do
			if modLine.extra and not modLine.disabled and item:CheckModLineVariant(modLine) then
				lines[#lines + 1] = modLine.line
			end
		end
	end
	return lines
end

-- Where each payload item ended up in the last assembled build, for the optimizer:
-- { index = <position in the payload's items>, item = <PoB item>, slot = <slot name or nil> }.
local lastItems = {}
-- The items addItems added, for placeItems: { added = {PoB item}, index = {payload position}, waiting = {...} }
local pendingItems

local function claimSlot(item, slotName, claimed, warnings)
	if claimed[slotName] then
		table.insert(warnings, "item '" .. item.name .. "' replaces '" .. claimed[slotName] .. "' in " .. slotName)
	end
	claimed[slotName] = item.name
	build.itemsTab.slots[weaponSet.slot(slotName)]:SetSelItemId(item.id)
end

-- Slots whose item takes runes (runes.lua): the weapons and armour that count (not the swap set).
local SOCKET_SLOTS = { "Weapon 1", "Weapon 2", "Helmet", "Body Armour", "Gloves", "Boots" }
-- A belt with sockets of its own (Darkness Enthroned) is outside the rule: re-tuned, it holds nothing.
local OUTSIDE_SLOTS = { "Belt" }

-- How an item is named in sockets and warnings: a unique by its own name, anything else with its base.
local function itemLabel(item)
	local unique = item.rarity == "UNIQUE" or item.rarity == "RELIC"
	return unique and item.title or item.name
end

local function equippedItem(slotName)
	local slot = build.itemsTab.slots[weaponSet.slot(slotName)]
	local id = slot and slot.selItemId
	return id and id ~= 0 and build.itemsTab.items[id] or nil
end

-- Put the payload's runes ({ [slot] = { names } }) in the equipped items, in place. With `refill`, an item
-- the payload gives no runes loses the ones it has (an imported build's own runes and soul cores), so every
-- socket is filled by the payload alone. Names Path of Building doesn't know, and runes past the item's
-- sockets (runes.lua: a corruption's extra socket isn't counted), are left out with a warning. Without
-- `refill` the runes are the build's own (an import's), so a unique whose sockets take only soul cores keeps
-- them, as it was built.
local function applyRunes(bySlot, warnings, refill)
	bySlot = type(bySlot) == "table" and bySlot or {}
	local known = {}
	for _, slotName in ipairs(SOCKET_SLOTS) do
		known[slotName] = true
	end
	local asked = {}
	for slotName in pairs(bySlot) do
		asked[#asked + 1] = tostring(slotName)
	end
	table.sort(asked)
	for _, slotName in ipairs(asked) do
		if not known[slotName] then
			table.insert(warnings, "runes for " .. slotName .. " aren't counted: only weapons and armour take them")
		end
	end
	for _, slotName in ipairs(SOCKET_SLOTS) do
		local names = bySlot[slotName]
		local item = equippedItem(slotName)
		if type(names) == "table" and not item then
			table.insert(warnings, "runes for " .. slotName .. " aren't counted: nothing is equipped there")
		elseif item and (type(names) == "table" or (refill and #runes.of(item) > 0)) then
			local cap, note = runes.socketCap(item)
			local coresOnly = not refill and note == "soul cores only"
			if coresOnly then
				cap = runes.ownSockets(item)
			end
			local keep = {}
			for _, name in ipairs(type(names) == "table" and names or {}) do
				if not runes.known(name) then
					table.insert(warnings, "unknown rune '" .. tostring(name) .. "' in " .. slotName .. " isn't counted")
				elseif coresOnly and not runes.isSoulCore(name) then
					table.insert(warnings, string.format("%s takes only soul cores: '%s' isn't counted", itemLabel(item), name))
				elseif cap == 0 and not note then
					table.insert(warnings, string.format("%s (%s) takes no runes: '%s' isn't counted", slotName,
						itemLabel(item), name))
				elseif coresOnly and #keep >= cap then
					table.insert(warnings, string.format("%s has %d socket%s of its own: '%s' isn't counted",
						itemLabel(item), cap, cap == 1 and "" or "s", name))
				elseif #keep >= cap then
					table.insert(warnings, string.format("%s has %d socket%s by the socket rule (%s): '%s' isn't counted",
						slotName, cap, cap == 1 and "" or "s", note or "a corruption's extra socket isn't counted", name))
				else
					keep[#keep + 1] = name
				end
			end
			runes.set(item, keep)
			build.buildFlag = true
		end
	end
	if refill then
		for _, slotName in ipairs(OUTSIDE_SLOTS) do
			local item = equippedItem(slotName)
			if item and #runes.of(item) > 0 then
				runes.set(item, {})
				build.buildFlag = true
			end
		end
	end
end

-- Put the payload's catalysts ({ { slot, kind, quality, infused?, shown? } }) on the equipped rings and amulets, in place.
-- Returns what each piece counts with. `quietly`: without saying what is left out (the optimizer's builds: the
-- build it returns has only what its pieces can have).
local function applyCatalysts(list, warnings, quietly)
	local out = {}
	for _, c in ipairs(type(list) == "table" and list or {}) do
		local allowed = isValueInArray(catalyst.SLOTS, c.slot)
		local item = allowed and equippedItem(c.slot)
		if item then
			local counted, unsure = catalyst.apply(item, c)
			if counted then
				build.buildFlag = true
				out[#out + 1] = { slot = c.slot, kind = c.kind, quality = counted }
				if not quietly and counted < c.quality then
					table.insert(warnings, string.format("%s: its catalyst's quality of %d%% counts as %d%%, the most this piece can have",
						c.slot, c.quality, counted))
				end
				if not quietly and #unsure > 0 then
					table.insert(warnings, string.format("%s: its catalyst doesn't raise these lines here, as Path of Building's data can't "
						.. "tell which mod they are: %s", c.slot, table.concat(unsure, "; ")))
				end
			end
		end
	end
	return #out > 0 and out or nil
end

-- Each socketing item's sockets: how many the rule gives it, the runes in them, and whether they follow the
-- rule (every socket filled with the rule's runes), for the fair-test check.
local function collectSockets()
	local out = {}
	for _, slotName in ipairs(SOCKET_SLOTS) do
		local item = equippedItem(slotName)
		local cap, note = runes.socketCap(item)
		if item and (cap > 0 or note or #runes.of(item) > 0) then
			local names = runes.of(item)
			local ruled = #names == runes.expected(item, build.characterLevel)
			local fits = {}
			for _, name in ipairs(runes.candidates(item, build.characterLevel)) do
				fits[name] = true
			end
			for _, name in ipairs(names) do
				ruled = ruled and fits[name] == true
			end
			out[#out + 1] = { slot = slotName, item = itemLabel(item), sockets = cap, runes = names, rule = ruled, note = note }
		end
	end
	for _, slotName in ipairs(OUTSIDE_SLOTS) do
		local item = equippedItem(slotName)
		local own = runes.ownSockets(item)
		if own > 0 then
			-- its sockets are outside the rule: empty, unless the build brought its own (an import as built)
			out[#out + 1] = { slot = slotName, item = itemLabel(item), sockets = 0, runes = runes.of(item),
				rule = #runes.of(item) == 0, note = "outside the rule" }
		end
	end
	return out
end

-- How an imported build's uniques rolled (build_format.py: unique_rolls), put on the uniques this build has. Only the numbers
-- are used: `line` picks which of the unique's own lines gets one. For the result, those worn: { { name, lines = how many got
-- theirs } }.
local uniqueRolls = {}

-- A line as the data export has it (export_data.lua): no colour codes, single spaces.
local function plainLine(s)
	s = s:gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", ""):gsub("%s+", " ")
	return (s:gsub("^ ", ""):gsub(" $", ""))
end

-- Mod lines as the data export has them, a wrapped one as one: { { text, modLines } }. The rest of one (it starts with a lower-case
-- letter) goes with a start of the same choice (unique_picks.lua): right before it, before it, or after it, as Path of Building
-- puts its own copy's in any order.
local function joinedLines(modLines, textOf)
	local rows, out = {}, {}
	for _, modLine in ipairs(modLines) do
		local text = textOf(modLine)
		if text ~= "" then
			local ids = {}
			for id in pairs(modLine.variantList or {}) do
				ids[#ids + 1] = id
			end
			table.sort(ids)
			rows[#rows + 1] = { text = text, choice = table.concat(ids, ","), rest = modLine.extra and text:match("^%l") ~= nil, modLines = { modLine } }
		end
	end
	local function start(i, last, step)
		for k = i + step, last, step do
			if rows[k].choice == rows[i].choice and not rows[k].rest and not rows[k].whole then
				return rows[k]
			end
		end
	end
	for i, row in ipairs(rows) do
		local before = rows[i - 1]
		before = before and before.choice == row.choice and (before.its or before)
		local its = row.rest and (before and not before.rest and before or start(i, 1, -1) or start(i, #rows, 1))
		if its then
			its.text, its.whole, row.its = its.text .. " " .. row.text, true, its
			its.modLines[#its.modLines + 1] = row.modLines[1]
		else
			out[#out + 1] = row
		end
	end
	return out
end

local function applyRolls(item, rolls, warnings)
	local lines = {}
	for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {} }) do
		for _, line in ipairs(joinedLines(list, function(modLine)
			return item:CheckModLineVariant(modLine) and modLine.line and plainLine(modLine.line) or ""
		end)) do
			lines[#lines + 1] = line
		end
	end
	local set = 0
	for _, roll in ipairs(rolls) do
		local range = tonumber(roll.roll)
		local found
		for _, line in ipairs(lines) do
			if not line.taken and line.text == roll.line and range and range >= 0 and range <= 1 then
				found = line
				break
			end
		end
		if found then
			found.taken = true
			for _, modLine in ipairs(found.modLines) do
				modLine.range = range
			end
			set = set + 1
		else
			table.insert(warnings, "item '" .. (item.title or item.name) .. "': it has no line '" .. tostring(roll.line)
				.. "' here, so its roll isn't used")
		end
	end
	if set > 0 then
		item:BuildAndParseRaw()
		uniqueRolls[#uniqueRolls + 1] = { name = item.title or item.name, lines = set, item = item }
	end
end

-- A Mageblood's four Legacies (build_format.py: unique_rolls), as Path of Building chooses them: one chosen twice counts twice.
-- All four or none: with a name it doesn't have, the belt keeps the default four.
local function applyLegacies(item, names, warnings)
	local index, chosen = {}, {}
	if item.title == "Mageblood" and item.allowDuplicateVariants and #names == 4 then
		for i, name in ipairs(item.variantList) do
			index[name] = i
		end
	end
	for i, name in ipairs(names) do
		chosen[i] = index[name]
	end
	for i = 1, 4 do
		if not chosen[i] then
			table.insert(warnings, "item '" .. (item.title or item.name) .. "': it can't have these four Legacies, so it keeps the default ones")
			return false
		end
	end
	item.variant, item.variantAlt, item.variantAlt2, item.variantAlt3 = chosen[1], chosen[2], chosen[3], chosen[4]
	item:BuildAndParseRaw()
	return true
end

-- The Legacies of the Mageblood the character wears, for the result: { own = are they the imported build's, names }, or nil.
local beltLegacies

local function legaciesOf(item)
	local names = {}
	for _, n in ipairs({ item.variant or 0, item.variantAlt or 0, item.variantAlt2 or 0, item.variantAlt3 or 0 }) do
		names[#names + 1] = item.variantList[n]
	end
	return names
end

-- The other uniques with a choice of lines the character wears (unique_picks.lua), for the result: { { name, own, picks } }.
local pickedLines = {}

local function addItems(items, warnings)
	uniqueRolls = {}
	beltLegacies = nil
	pickedLines = {}
	local ownPicks = {}
	local ownLegacies = {}
	local added = {}
	local addedIndex = {}
	local claimed = {} -- slot name -> item name, for explicitly slotted items
	-- items a slot refused for now: a second two-handed weapon is allowed only once Giant's Blood is
	-- allocated, and Path of Building checks that against its last calculation (passives come later)
	local waiting = {}
	for index, spec in ipairs(items or {}) do
		local item
		if spec.unique then
			local base = findUnique(spec.unique)
			if not base then
				table.insert(warnings, "unknown unique '" .. spec.unique .. "'")
			else
				item = new("Item"):Item(base.raw, "UNIQUE", true)
				if spec.legacies then -- before the rolls: they go on the lines it has then
					ownLegacies[item] = applyLegacies(item, spec.legacies, warnings)
				end
				if spec.picks then
					if uniquePicks.set(item, spec.picks) then
						ownPicks[item] = spec.picks
					else
						table.insert(warnings, "item '" .. (item.title or item.name) .. "': it can't have these lines, so it keeps the default ones")
					end
				end
				if spec.rolls then
					applyRolls(item, spec.rolls, warnings)
				end
			end
		elseif spec.raw then
			item = new("Item"):Item(spec.raw)
			if not item.base then
				table.insert(warnings, "item '" .. (spec.label or "?") .. "': unknown base type")
				item = nil
			end
		end
		if item then
			quality.apply(item):BuildModList()
			if spec.slot and spec.slot ~= "" then
				build.itemsTab:AddItem(item, true)
				local slot = build.itemsTab.slots[weaponSet.slot(spec.slot)]
				if not slot then
					table.insert(warnings, "unknown item slot '" .. spec.slot .. "'")
				elseif not build.itemsTab:IsItemValidForSlot(item, weaponSet.slot(spec.slot)) then
					waiting[#waiting + 1] = { item = item, slot = spec.slot }
				else
					claimSlot(item, spec.slot, claimed, warnings)
				end
			else
				build.itemsTab:AddItem(item)
			end
			for _, line in ipairs(unparsedMods(item)) do
				if not (catalyst.takes(item) and line:match("^%+?2[05]%% to Maximum Quality$")) then -- (counted: catalyst.lua)
					table.insert(warnings, "item '" .. item.name .. "': PoB does not model mod '" .. line .. "'")
				end
			end
			added[#added + 1] = item
			addedIndex[#added] = index
		end
	end
	build.itemsTab:PopulateSlots()
	build.itemsTab:AddUndoState()
	build.buildFlag = true
	pendingItems = { added = added, index = addedIndex, waiting = waiting, claimed = claimed, ownLegacies = ownLegacies, ownPicks = ownPicks }
end

-- After the passives: place the items a slot refused before (now that Giant's Blood and the like count),
-- then work out where each item ended up. Returns { { name, slot } } for the result.
local function placeItems(warnings)
	local pending = pendingItems or { added = {}, index = {}, waiting = {}, claimed = {} }
	pendingItems = nil
	if #pending.waiting > 0 then
		build.buildFlag = true
		frame() -- the passives' flags into Path of Building's calculation
		for _, w in ipairs(pending.waiting) do
			if build.itemsTab:IsItemValidForSlot(w.item, weaponSet.slot(w.slot)) then
				claimSlot(w.item, w.slot, pending.claimed, warnings)
			else
				table.insert(warnings, "item '" .. w.item.name .. "' cannot go in slot '" .. w.slot .. "'")
			end
		end
		build.itemsTab:PopulateSlots()
		build.itemsTab:AddUndoState()
		build.buildFlag = true
	end
	local added, addedIndex = pending.added, pending.index
	-- Work out where each item ended up only after every item is placed.
	local report = {}
	local counts = {}
	lastItems = {}
	for n, item in ipairs(added) do
		local equippedIn
		for slotName, slot in pairs(build.itemsTab.slots) do
			if slot.selItemId == item.id and not slot.nodeId then
				equippedIn = weaponSet.slot(slotName)
			end
		end
		if not equippedIn and item.type == "Jewel" then
			-- not a slot it was refused: a jewel isn't gear
			table.insert(warnings, "jewel '" .. item.name .. "' isn't counted: jewels aren't gear, and a build keeps tree "
				.. "jewels only from an imported Path of Building code")
		elseif not equippedIn then
			table.insert(warnings, "item '" .. item.name .. "' is not equipped (slot taken or not valid)")
		elseif equippedIn:match("Swap") then
			table.insert(warnings, "item '" .. item.name .. "' is in a swap slot, so it does not count towards stats")
		end
		report[#report + 1] = { name = item.name, slot = equippedIn }
		lastItems[#lastItems + 1] = { index = addedIndex[n], item = item, slot = equippedIn }
		counts[item] = equippedIn and not equippedIn:match("Swap")
		if counts[item] and item.title == "Mageblood" and item.variantList then
			beltLegacies = { own = (pending.ownLegacies or {})[item] or false, names = legaciesOf(item) }
		end
	end
	pickedLines = {}
	for _, item in ipairs(added) do
		local names = counts[item] and item.rarity == "UNIQUE" and uniquePicks.names(item)
		if names then
			pickedLines[#pickedLines + 1] = { name = item.title or item.name, own = (pending.ownPicks or {})[item] ~= nil,
				picks = (pending.ownPicks or {})[item] or names, lines = {} }
			for i, line in ipairs(joinedLines(uniquePicks.lines(item), function(modLine) -- (with the numbers that count)
				return plainLine(itemLib.applyRange(modLine.line, modLine.range or main.defaultItemAffixQuality or 0.5, modLine.valueScalar, modLine.corruptedRange))
			end)) do
				pickedLines[#pickedLines].lines[i] = line.text
			end
		end
	end
	local used = {}
	for _, unique in ipairs(uniqueRolls) do
		if counts[unique.item] then
			used[#used + 1] = { name = unique.name, lines = unique.lines }
		end
	end
	uniqueRolls = used
	return report
end

local function gemLine(gem)
	local name = tostring(gem.name):gsub("[^%a%s':%-]", "")
	-- an imported build's corrupted gem: " C" and the level corruption gave or took
	local change = tonumber(gem.corrupted)
	local corrupted = change and (change == 0 and " C" or string.format(" C%+d", change)) or ""
	return string.format("%s %d/%d  1%s", name, tonumber(gem.level) or 20, tonumber(gem.quality) or 0, corrupted)
end

-- Position in the payload's skills of the group that became the main socket group.
local lastMainGroupIndex

local function addSkills(groups, warnings)
	local mainGroup
	local pasted = {}
	lastMainGroupIndex = nil
	for groupIndex, group in ipairs(groups or {}) do
		local lines = {}
		if group.slot then
			lines[#lines + 1] = "Slot: " .. group.slot
		end
		-- an imported build's skill used in one weapon set only (PoB's paste format; set 1 is the scored one)
		local sets = {}
		for _, set in ipairs(type(group.weapon_sets) == "table" and group.weapon_sets or {}) do
			if set == 1 or set == 2 then
				sets[#sets + 1] = tostring(weaponSet.set(set))
			end
		end
		table.sort(sets)
		if #sets > 0 then
			lines[#lines + 1] = "Weapon Set: Set " .. table.concat(sets, ", ")
		end
		for _, gem in ipairs(group.gems or {}) do
			lines[#lines + 1] = gemLine(gem)
		end
		local before = #build.skillsTab.socketGroupList
		build.skillsTab:PasteSocketGroup(table.concat(lines, "\n") .. "\n")
		local sg = build.skillsTab.socketGroupList[#build.skillsTab.socketGroupList]
		if #build.skillsTab.socketGroupList == before then
			table.insert(warnings, "skill group could not be parsed: " .. table.concat(lines, " | "))
		else
			pasted[#pasted + 1] = { sg = sg, gems = group.gems or {}, held = group.held }
			if group.full_dps ~= nil then
				sg.includeInFullDPS = group.full_dps == true -- PoB's "Include in Full DPS"
			end
			if group.main and not mainGroup then
				mainGroup = sg
				lastMainGroupIndex = groupIndex
			end
		end
	end
	for _, sg in ipairs(build.skillsTab.socketGroupList) do
		build.skillsTab:ProcessSocketGroup(sg)
	end
	frame()
	-- Gems PoB could not resolve, and the index of the main group.
	for _, sg in ipairs(build.skillsTab.socketGroupList) do
		for _, gem in ipairs(sg.gemList) do
			if not gem.gemData and not gem.grantedEffect then
				table.insert(warnings, "unknown gem '" .. tostring(gem.nameSpec) .. "'")
			end
		end
	end
	-- PoB silently fixes near-miss gem names; tell the caller what it picked.
	for _, p in ipairs(pasted) do
		for i, gem in ipairs(p.sg.gemList) do
			local asked = p.gems[i] and p.gems[i].name
			local got = gem.gemData and gem.gemData.name
			if asked and got and looseName(asked) ~= looseName(got) then
				table.insert(warnings, "note: gem '" .. asked .. "' was matched to '" .. got .. "'")
			end
		end
	end
	-- A skill a totem uses comes second, after the totem's gem: the group's main skill is the held gem's own.
	for _, p in ipairs(pasted) do
		local gem = p.held and p.sg.gemList[2]
		for i, skill in ipairs(gem and p.sg.displaySkillList or {}) do
			local effect = skill.activeEffect
			if effect and effect.srcInstance == gem and gem.gemData and effect.grantedEffect == gem.gemData.grantedEffect then
				p.sg.mainActiveSkill, p.sg.mainActiveSkillCalcs = i, i
				break
			end
		end
	end
	if mainGroup then
		for i, sg in ipairs(build.skillsTab.socketGroupList) do
			if sg == mainGroup then
				build.mainSocketGroup = i
			end
		end
	end
	build.buildFlag = true
end

-- PoB's Configuration tab options (cached module shared with the ConfigTab).
local configOptions
local function configOption(key)
	if not configOptions then
		configOptions = {}
		for _, varData in ipairs(require("Modules.ConfigOptions")) do
			if varData.var then
				configOptions[varData.var] = varData
			end
		end
	end
	return configOptions[key]
end

-- Validate a config value against the option's type, so bad input warns instead of breaking the calc.
local function checkConfigValue(key, value)
	local opt = configOption(key)
	if not opt or not build.configTab.varControls[key] then
		return false, "unknown config option '" .. tostring(key) .. "'"
	end
	local t = opt.type
	if t == "check" then
		if type(value) ~= "boolean" then
			return false, "config '" .. key .. "' expects true or false"
		end
	elseif t == "count" or t == "integer" or t == "float" then
		if type(value) ~= "number" then
			return false, "config '" .. key .. "' expects a number"
		end
	elseif t == "list" then
		local allowed = {}
		for _, entry in ipairs(opt.list or {}) do
			if entry.val == value then
				return true
			end
			allowed[#allowed + 1] = tostring(entry.val)
		end
		return false, "config '" .. key .. "' expects one of: " .. table.concat(allowed, ", ")
	elseif type(value) ~= "string" then
		return false, "config '" .. key .. "' expects text"
	end
	return true
end

local function applyConfig(config, warnings)
	if not config then
		return
	end
	for key, value in pairs(config) do
		local ok, err = checkConfigValue(key, value)
		if ok then
			build.configTab.input[key] = value
		else
			table.insert(warnings, err .. " (ignored)")
		end
	end
	build.configTab:BuildModList()
	build.buildFlag = true
end

---------------------------------------------------------------------------
-- Reporting
---------------------------------------------------------------------------

local function num(v)
	if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
		return math.floor(v * 100 + 0.5) / 100
	end
	return nil
end

-- Passive points a character of this level has after all quest rewards (PoB's own act table), without the
-- league's bonus point (playability.py: LEAGUE_POINT).
local function pointsAvailable(level)
	local acts = build.acts
	local quest = acts and build.maxActs and acts[build.maxActs] and acts[build.maxActs].questPoints or 0
	local extra = build.calcsTab.mainOutput and build.calcsTab.mainOutput.ExtraPoints or 0
	return (level - 1) + quest + extra
end

-- An imported build's two weapon sets (Full DPS): each skill group tied to its set adds that set's own
-- passives (PoB counts a weapon-set node only while its set is in use). Only Full DPS sees set 2.
-- The passives as PoB allocates them: ordinary ones first, then set 1's and set 2's in their own mode (PoB
-- paths a weapon-set node only through ordinary nodes or its own set's). A build without sets is as before.
local function refKey(ref)
	local id = tonumber(ref)
	return id and tostring(id) or lower(tostring(ref))
end

local function allocateBySet(spec, b, warnings)
	local marked, setRefs = {}, { {}, {} }
	local asked = {}
	for _, ref in ipairs(b.passives or {}) do
		asked[refKey(ref)] = true
	end
	for set, key in ipairs({ "set1_passives", "set2_passives" }) do
		for _, ref in ipairs(type(b[key]) == "table" and b[key] or {}) do
			local k = refKey(ref)
			-- (a Weapon Mastery the scored set asks for is that set's, whatever set 2 had)
			if not marked[k] and not (set == 2 and asked[k] and weaponMastery.is(spec, ref)) then
				marked[k] = set
				setRefs[set][#setRefs[set] + 1] = tonumber(ref) or ref
			end
		end
	end
	if not next(marked) then
		return allocatePassives(spec, b.passives, warnings)
	end
	local ordinary = {}
	for _, ref in ipairs(b.passives or {}) do
		if not marked[refKey(ref)] then
			ordinary[#ordinary + 1] = ref
		end
	end
	local allocated = allocatePassives(spec, ordinary, warnings)
	local lost = 0
	for set = 1, 2 do
		if #setRefs[set] > 0 then
			spec.allocMode = weaponSet.set(set)
			local quiet, refs = {}, {}
			for _, ref in ipairs(setRefs[set]) do
				-- set 2's mastery never buys Manifold Master for a build that doesn't take it (a variation of an import)
				if set == 2 and weaponMastery.is(spec, ref) and not weaponMastery.open(spec) then
					lost = lost + 1
				else
					refs[#refs + 1] = ref
				end
			end
			for _, a in ipairs(allocatePassives(spec, refs, quiet)) do
				allocated[#allocated + 1] = a
			end
			spec.allocMode = 0
			for _, w in ipairs(quiet) do
				if w:find("cannot be reached", 1, true) and (set == 2 or not w:find("free Weapon Mastery", 1, true)) then
					lost = lost + 1
				else
					warnings[#warnings + 1] = w
				end
			end
			if lost > 0 then
				table.insert(warnings, string.format("%d weapon-set %d passives lost their path and are not counted",
					lost, weaponSet.set(set)))
			end
			lost = 0
		end
	end
	spec:BuildAllDependsAndPaths()
	return allocated
end

-- How Full DPS adds up when it uses skills of both weapon sets (PoB's own: every skill "Included in Full
-- DPS", each in its own set, as if all were used all the time), or nil with one set.
local function collectFullDps(out)
	local used = {}
	for _, sg in ipairs(build.skillsTab.socketGroupList or {}) do
		if sg.enabled ~= false and sg.includeInFullDPS and sg.usingSkillSet then
			used[sg.usingSkillSet] = true
		end
	end
	-- each included skill's set, by name; a name used in both sets gets none (PoB's entries don't say which
	-- set each came from, and their order isn't the skill list's)
	local setOfName = {}
	for _, sg in ipairs(build.skillsTab.socketGroupList or {}) do
		if sg.enabled ~= false and sg.includeInFullDPS and sg.usingSkillSet then
			for _, gem in ipairs(sg.gemList or {}) do
				local name = gem.gemData and gem.gemData.name
				if name and not (gem.gemData.grantedEffect and gem.gemData.grantedEffect.support) then
					local known = setOfName[name]
					setOfName[name] = (known == nil or known == sg.usingSkillSet) and sg.usingSkillSet or false
				end
			end
		end
	end
	local function setOf(name)
		local set = setOfName[name]
		if set == nil then
			set = setOfName[(name:gsub("%s*%b()$", ""))]
		end
		return set or nil
	end
	local count = 0
	for _ in pairs(used) do
		count = count + 1
	end
	if count < 2 or not num(out.FullDPS) or out.FullDPS <= 0 then
		return nil
	end
	local skills = {}
	for _, s in ipairs(type(out.SkillDPS) == "table" and out.SkillDPS or {}) do
		if type(s) == "table" and num(s.dps) and s.dps > 0 and #skills < 12 then
			local name = tostring(s.name or "")
			skills[#skills + 1] = { name = name, dps = num(s.dps * (tonumber(s.count) or 1)),
				set = setOf(name) }
		end
	end
	return { total = num(out.FullDPS), sets = count, skills = skills }
end

-- What would stop this build being played as built, from PoB's own numbers: whether the main
-- skill works with the equipped weapons, what it costs against what is free to pay it, spirit and
-- mana left after reservations, unmet attribute requirements, and gems or items above the
-- character's level. playability.py turns this into plain sentences.
local function collectPlayability(out)
	local p = { requirements = {}, levelRequirements = {} }
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	if skill then
		local statSet = skill.activeEffect and skill.activeEffect.statSet
		local flags = (statSet and statSet.skillFlags) or skill.skillFlags or {}
		if flags.disable then
			p.mainSkillDisabled = skill.disableReason or "Path of Building disabled the main skill"
		end
		-- weapon types the skill accepts (its own, else those its supports ask for)
		local types, seen = {}, {}
		local granted = skill.activeEffect and skill.activeEffect.grantedEffect
		local effects = granted and granted.weaponTypes and { { grantedEffect = granted } } or skill.effectList or {}
		for _, effect in pairs(effects) do
			local wt = effect.grantedEffect and effect.grantedEffect.weaponTypes
			if type(wt) == "table" then
				for name, ok in pairs(wt) do
					if ok and not seen[name] then
						seen[name] = true
						types[#types + 1] = name
					end
				end
			end
		end
		table.sort(types)
		p.mainSkillWeapons = types
		local weapon1, weapon2 = skill.actor and skill.actor.weaponData1, skill.actor and skill.actor.weaponData2
		p.mainHand = weapon1 and weapon1.type or nil
		p.offHand = weapon2 and weapon2.type or nil
	end
	-- the main skill's own cost (Path of Building warns per skill; the main one decides playability)
	for pool, key in pairs({ mana = "ManaCost", life = "LifeCost", es = "ESCost", rage = "RageCost" }) do
		if out[key .. "Warning"] then
			p.costShort = p.costShort or {}
			local have = ({ mana = out.ManaUnreserved, life = out.LifeUnreserved, es = out.EnergyShield, rage = out.Rage })[pool]
			if pool == "mana" then
				have = out.ManaCostPayablePool or ((have or 0) + (out.EnergyShieldProtectsMana and out.EnergyShield or 0))
			end
			p.costShort[#p.costShort + 1] = { pool = pool, cost = num(out[key]), available = num(have) }
		end
	end
	p.spiritUnreserved = num(out.SpiritUnreserved)
	p.manaUnreserved = num(out.ManaUnreserved)
	p.lifeUnreserved = num(out.LifeUnreserved)
	for _, attr in ipairs({ "Str", "Dex", "Int" }) do
		local need, have = out["Req" .. attr], out[attr] or 0
		if type(need) == "number" and need > have then
			local src = out["Req" .. attr .. "Item"] or {}
			local from = (src.source == "Item" and src.sourceItem and src.sourceItem.name)
				or (src.source == "Gem" and src.sourceGem and src.sourceGem.nameSpec)
				or (src.source == "Support Gems" and "support gems") or nil
			p.requirements[#p.requirements + 1] = { attribute = attr, need = num(need), have = num(have), source = from }
		end
	end
	local level = build.characterLevel or 1
	for _, sg in ipairs(build.skillsTab.socketGroupList or {}) do
		if sg.enabled ~= false then
			for _, gem in ipairs(sg.gemList or {}) do
				local effect = gem.gemData and gem.gemData.grantedEffect
				local lv = effect and effect.levels and effect.levels[gem.level or 1]
				local req = lv and lv.levelRequirement
				if gem.enabled ~= false and type(req) == "number" and req > level then
					local fits = 0  -- the highest gem level this character can use
					for l, data in pairs(effect.levels) do
						if type(l) == "number" and data.levelRequirement and data.levelRequirement <= level and l > fits then
							fits = l
						end
					end
					p.levelRequirements[#p.levelRequirements + 1] = { kind = "gem", name = gem.gemData.name or gem.nameSpec,
						gemLevel = gem.level, level = req, maxGemLevel = fits > 0 and fits or nil }
				end
			end
		end
	end
	for name, slot in pairs(build.itemsTab.slots or {}) do
		local item = not slot.nodeId and slot.selItemId and slot.selItemId ~= 0 and build.itemsTab.items[slot.selItemId]
		local req = item and item.requirements and item.requirements.level
		if type(req) == "number" and req > level then
			p.levelRequirements[#p.levelRequirements + 1] = { kind = "item", name = item.name, slot = weaponSet.slot(name), level = req }
		end
	end
	table.sort(p.levelRequirements, function(a, b)
		return (a.name or "") < (b.name or "")
	end)
	return p
end

-- Gem stat lines Path of Building doesn't model: neither the skill's own stat map nor the shared one
-- handles them (PoB's gem tooltip shows these in red). Their effect is missing from every number, so a
-- gem like Herald of Blood (its Bleeding bonus) can look useless when it isn't. Cached per gem level.
local unmodelledCache = {}

-- Lines Exalt Engine counts itself (totem.lua).
local COUNTED_HERE = {
	["ancestral_warrior_totem_total_use_time_%_as_idle_after_animation"] = true,
	["allies_in_font_of_mana_radius_leech_%_of_my_physical_damage_as_mana"] = true,
	["font_of_mana_radius"] = true, -- (one line says both)
}

-- stageStat: a main skill's "per additional stage" stat while its number leaves stages out (per_second.lua).
local function unmodelledLines(gem, stageStat)
	local effect = gem.gemData and gem.gemData.grantedEffect
	if not (effect and effect.statSets and data.describeStats) then
		return nil
	end
	local key = tostring(effect.id) .. "|" .. tostring(gem.level) .. "|" .. tostring(gem.quality)
		.. "|" .. tostring(gem.corruptLevel or 0)
		.. "|" .. tostring(stageStat)
	if unmodelledCache[key] == nil then
		local lines = {}
		for _, statSet in ipairs(effect.statSets) do
			local okStats, stats = pcall(calcLib.buildSkillInstanceStats, gem, effect, statSet, false)
			if okStats and stats then
				local okDesc, descriptions, lineMap = pcall(data.describeStats, stats, statSet.statDescriptionScope)
				for _, line in ipairs(okDesc and descriptions or {}) do
					local stat = lineMap and lineMap[line]
					local counted = statSet.statMap and statSet.statMap[stat] or data.skillStatMap[stat]
					if stat and (not counted or stat == stageStat) and not COUNTED_HERE[stat] then
						lines[#lines + 1] = line
					end
				end
			end
		end
		unmodelledCache[key] = lines
	end
	return unmodelledCache[key]
end

-- The gems the build chose for what they add: supports and other skills (buffs, heralds...). Skills
-- granted by items or the tree aren't a choice the build can change. The main skill's own lines come
-- back apart (the second value): mechanics such as Worldcutter's stages, which are assumptions about its
-- number rather than a gem to judge.
local function collectUnmodelled()
	local found, seen, mainLines, mainChecked = {}, {}, nil, false
	local main = build.mainSocketGroup and build.skillsTab.socketGroupList[build.mainSocketGroup]
	local info = (build.calcsTab.mainOutput or {}).ExaltTotem
	local usedGem = info and info.held and build.calcsTab.mainEnv.player.mainSkill.activeEffect.srcInstance
	for _, sg in ipairs(build.skillsTab.socketGroupList or {}) do
		if sg.enabled ~= false and not sg.source then
			for _, gem in ipairs(sg.gemList or {}) do
				local name = gem.gemData and gem.gemData.name
				local isSupport = gem.gemData and gem.gemData.grantedEffect and gem.gemData.grantedEffect.support
				local mainActive = sg == main and not isSupport and (not usedGem or gem == usedGem)
				if mainActive and gem.enabled ~= false and name and not mainChecked then
					-- the main skill is the group's first active gem (or the one its totem holds); any other active gem is checked as below
					mainChecked, seen[name] = true, true
					local perUse = build.calcsTab.mainOutput and build.calcsTab.mainOutput.ExaltPerUse
					local known = type(perUse) == "table" and perUse.stages and perSecond.STAGES[perUse.id]
					local lines = unmodelledLines(gem, known and known.stat or nil)
					mainLines = lines and #lines > 0 and { gem = name, lines = lines } or nil
				elseif gem.enabled ~= false and name and not seen[name] then
					seen[name] = true
					local lines = unmodelledLines(gem)
					if lines and #lines > 0 then
						found[#found + 1] = { gem = name, lines = lines }
					end
				end
			end
		end
	end
	table.sort(found, function(a, b)
		return a.gem < b.gem
	end)
	return found, mainLines
end

-- A resource the main skill spends on every use that Path of Building doesn't count: it computes the
-- skill as if it could be used nonstop. Charges come from the build (a skill, item, passive or support
-- that grants them); Glory is built up by other actions over time, so a Glory skill never runs nonstop.
local RESOURCE_STATS = {
	active_skill_requires_X_frenzy_charges = { "frenzy" },
	active_skill_requires_X_power_charges = { "power" },
	active_skill_requires_X_endurance_charges = { "endurance" },
	active_skill_requires_X_power_or_endurance_charges = { "power", "endurance" },
	active_skill_requires_X_glory = { "glory" },
}

-- Lines that mention gaining a charge without being a way to get one in a boss fight: amplifiers ("when
-- you gain a Frenzy Charge, gain an additional one"), reactions ("Generating a Power Charge with Supported Skills
-- provides a Buff", Charged Sparks), conversions, conditions, charges for allies, and
-- charges from kills or dying enemies (a Pinnacle boss gives none).
-- Lua patterns; %f[%a] starts a word, so "kill" doesn't match "skill".
local NOT_A_SOURCE = { "cannot generate", "cannot gain", "when you gain", "would gain", "%f[%a]ve gained",
	"have gained", "instead of", "on gaining", "charge with supported skills", "%f[%a]all[yi]", "%f[%a]spent", "%f[%a]consumed", "%f[%a]kill",
	"%f[%a]cull", "%f[%a]dies", "%f[%a]death", "%f[%a]dying", "%f[%a]corpse", "%f[%a]dismember", "%f[%a]slain" }

-- Skills that give their charges only for a kill. One of their lines ("Unique monsters grant 3 Power Charges") doesn't say
-- so, and Boneshatter, which gives them for a Heavy Stun, has the same line: so by name.
local ONLY_FOR_KILLS = { KillingPalmPlayer = true, RendingDashPlayer = true, CullTheWeakPlayer = true }

local function grantsResource(line, words)
	local l = " " .. tostring(line):lower():gsub("%s+", " ") .. " "
	for _, pattern in ipairs(NOT_A_SOURCE) do
		if l:find(pattern) then
			return false
		end
	end
	for _, w in ipairs(words) do
		-- "gain a Frenzy Charge", "grants you an Endurance Charge", "Gain a Power or Frenzy Charge each second"
		-- (whole words: Charge Regulation's "gain powerful Buffs based on your active Charges" gives none)
		for _, verb in ipairs({ "gain", "grant", "generat" }) do
			if l:find(verb .. "[^.;]-%f[%a]" .. w .. "%f[%A][^.;]-charge") then
				return true
			end
		end
	end
	return false
end

local function allLines(gem)
	local effect = gem.gemData and gem.gemData.grantedEffect
	local lines = { effect and effect.description or nil }
	if not (effect and effect.statSets and data.describeStats) then
		return lines
	end
	for _, statSet in ipairs(effect.statSets) do
		local okStats, stats = pcall(calcLib.buildSkillInstanceStats, gem, effect, statSet, false)
		if okStats and stats then
			local okDesc, descriptions = pcall(data.describeStats, stats, statSet.statDescriptionScope)
			for _, line in ipairs(okDesc and descriptions or {}) do
				lines[#lines + 1] = line
			end
		end
	end
	return lines
end

-- Does this support work on a skill the build can use? Second: when it's only on one that lacks its weapon, { gem = the
-- skill, weapon = the weapon, support = the support }. Path of Building lists with each skill the supports that fit it
-- (one of a family: the last one in the group).
local function supportsASkill(gem)
	local unusable
	for _, skill in ipairs(build.calcsTab.mainEnv.player.activeSkillList or {}) do
		for _, effect in ipairs(skill.effectList or {}) do
			if effect.srcInstance == gem and effect.grantedEffect and effect.grantedEffect.support then
				local weapon = skillWeapon.missingFor(build, skill)
				if not weapon then
					return true
				end
				-- (the gem's name: Shockwave Totem's skill is called Shockwave Slam)
				local active = skill.activeEffect
				unusable = unusable or { gem = (active.gemData or active.grantedEffect).name, weapon = weapon,
					support = gem.gemData.name }
			end
		end
	end
	return false, unusable
end

-- Is this gem a way to get the charge? Second: what the build lacks for it to be one: { parry = it gives the charge only
-- by consuming Parried, and nothing applies that (parried.lua), weapon = { gem, weapon, support }: the weapon it, or the
-- skill it supports, is used with (skill_weapon.lua),
-- kill = it gives them only for a kill, so nothing will do, fit = it's a support that fits no skill in its group }.
local function gemGrantsResource(gem, words)
	local effect = gem.gemData.grantedEffect
	for _, line in ipairs(allLines(gem)) do
		if grantsResource(line, words) then
			if ONLY_FOR_KILLS[effect.id] then
				return false, { kill = true }
			end
			local weapon = skillWeapon.missing(build, effect, gem.gemData)
			weapon = weapon and { gem = gem.gemData.name, weapon = weapon }
			if effect.support then
				local works, unusable = supportsASkill(gem)
				if not works and not unusable then
					return false, { fit = true }
				end
				weapon = unusable
			end
			local lacks = { parry = parried.consumes(effect) and not parried.applied(build, effect), weapon = weapon }
			if lacks.parry or lacks.weapon then
				return false, lacks
			end
			return true
		end
	end
	return false
end

-- What the main skill spends: {words, amount, needed by}, from its own effects, its supports, and the
-- gems of its group (a meta gem such as Spell Totem carries the requirement for the skill it holds).
local function mainResourceNeed()
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	if not (skill and skill.activeEffect and skill.activeEffect.grantedEffect) then
		return nil
	end
	-- (with Ancestral Bond placing a totem takes no charges)
	local placing = totem.placing(env)
	local placingEffect = placing and placing.activeEffect.grantedEffect
	local free = placing and env.player.modDB:Flag(nil, "AncestralBond")
	local effects = {}
	for _, effect in ipairs(skill.effectList or { skill.activeEffect }) do
		effects[#effects + 1] = effect.grantedEffect
	end
	local sg = build.mainSocketGroup and build.skillsTab.socketGroupList[build.mainSocketGroup]
	for _, gem in ipairs(sg and sg.gemList or {}) do
		if gem.enabled ~= false and gem.gemData and gem.gemData.grantedEffect then
			effects[#effects + 1] = gem.gemData.grantedEffect
		end
	end
	for _, granted in ipairs(effects) do
		for _, statSet in ipairs(granted and not (free and granted == placingEffect) and granted.statSets or {}) do
			for _, stat in ipairs(statSet.constantStats or {}) do
				if RESOURCE_STATS[stat[1]] then
					return { words = RESOURCE_STATS[stat[1]], amount = stat[2], neededBy = granted.name,
						placing = placing and granted == placingEffect or nil }
				end
			end
			for _, stat in ipairs(statSet.stats or {}) do  -- a level-dependent amount (e.g. Skyfall's Glory)
				if RESOURCE_STATS[stat] then
					return { words = RESOURCE_STATS[stat], neededBy = granted.name }
				end
			end
		end
	end
	return nil
end

-- Is this gem a way to get what the main skill spends? (The optimizer keeps such supports: they add
-- no damage, but without them the build's number can't be trusted.)
local function gemIsResourceSource(gem)
	local need = mainResourceNeed()
	if not need or need.words[1] == "glory" or not gem or not gem.gemData then
		return false
	end
	return (gemGrantsResource(gem, need.words))
end

-- Supports whose bonus Path of Building counts but not what it needs or spends (checked by hand against
-- its skill data, 0.26.0). The optimizer doesn't add them; a build whose main skill has one is
-- unverified, as its number counts the bonus every use. A support PoB doesn't model at all (Profanity,
-- Combo Finisher) only leaves damage out, so it isn't here.
local LIMITED_SUPPORTS = {
	SupportHitAndRunPlayer = "it can only be used after moving 10 metres, and Path of Building gives its speed bonus on "
		.. "every use",
	SupportFerocityPlayer = "it spends a Frenzy Charge on every use, and Path of Building gives its speed bonus as if "
		.. "one were always there",
	SupportRageforgedPlayer = "it spends Rage on every use, and Path of Building gives its damage bonus whenever Rage "
		.. "is 10 or more",
	SupportConcoctPlayer = "it spends Life Flask charges on every use, and Path of Building gives its bonus as if the "
		.. "flasks never ran dry",
	SupportAmbrosiaPlayer = "it spends Mana Flask charges on every use, and Path of Building gives its bonus as if the "
		.. "flasks never ran dry",
}
LIMITED_SUPPORTS.SupportRageforgedPlayerTwo = LIMITED_SUPPORTS.SupportRageforgedPlayer
LIMITED_SUPPORTS.SupportConcoctPlayerTwo = LIMITED_SUPPORTS.SupportConcoctPlayer
LIMITED_SUPPORTS.SupportAmbrosiaPlayerTwo = LIMITED_SUPPORTS.SupportAmbrosiaPlayer

local function limitedSupportReason(gemData)
	local granted = gemData and gemData.grantedEffect
	return granted and granted.id and LIMITED_SUPPORTS[granted.id] or nil
end

-- Supports the optimizer never adds, for what Path of Building counts wrongly or not at all (checked by hand
-- against its skill data, 0.27.0). Unlike LIMITED_SUPPORTS they don't make a build unverified. One the build
-- already has stays where it is, so every version of the build is ranked with it, and the result says so.
local WARD = "it costs Runic Ward, and whether the build has enough isn't checked"
local LIFE = "it spends life on every use, which isn't counted"
local MINIONS = "it needs minions the build may not have, and what it takes from them isn't counted"
local BOLTS = "its bolts are counted as minions that are always there"
local OWN_AILMENT = "it stops the skill inflicting the ailment its bonus needs, so something else has to inflict it"
local UNCOUNTED_SUPPORTS = {
	SupportScouringFlamePlayer = WARD,
	SupportRunicInfusionPlayer = WARD,
	SupportRunicExtractionPlayer = WARD,
	SupportFistOfKalguurPlayer = "it spends Runic Ward when it can, and neither that nor what it gives is counted",
	SupportOlrothsConvictionPlayer = WARD,
	SupportOlrothsHubrisPlayer = WARD,
	SupportExtractionPlayer = LIFE,
	SupportSacrificalOfferingPlayer = LIFE, -- (PoB's spelling)
	SupportGuatelitzisAblationPlayer = LIFE,
	SupportMinionPactPlayer = MINIONS,
	SupportMinionPactPlayerTwo = MINIONS,
	SupportLivingLightningPlayer = BOLTS,
	SupportLivingLightningPlayerTwo = BOLTS,
	SupportInevitableCriticalsPlayer = "its critical hit chance is counted at its highest on every hit, though a "
		.. "critical hit resets it", -- Inexorable Critical
	SupportBleedPlayerFour = OWN_AILMENT, -- Bleed IV
	SupportBloodlustPlayer = OWN_AILMENT,
	SupportImmolatePlayer = OWN_AILMENT,
	SupportElementalFocusPlayer = "it stops the skill's own elemental ailments, and an enemy set as chilled, shocked "
		.. "or ignited still counts as that",
	SupportSwiftAfflictionPlayerThree = "its shorter duration is counted twice, so its bonus for lasting under a "
		.. "second comes too easily", -- Acute Affliction
}

-- Why the optimizer never adds this support to the main skill, or nil; then whether its number can't be trusted, so
-- one the build already has stays in its place (the others may be swapped for something better); then whether it's
-- only that Path of Building marks it as no longer obtainable.
local function uncountedSupportReason(gemData, mainSkill)
	local granted = gemData and gemData.grantedEffect
	if not granted or not granted.support then
		return nil
	end
	if UNCOUNTED_SUPPORTS[granted.id] then
		return UNCOUNTED_SUPPORTS[granted.id], true
	end
	local level = type(granted.levels) == "table" and granted.levels[1]
	if level and (tonumber(level.cooldown) or 0) > 0 then -- Hourglass, Expanse, Execrate, Excise, Burst Nova...
		-- (hits wait for the cooldown, and so do the bleeding, burning and poison they inflict: Path of Building counts
		-- how many are up from it. A skill's own damage over time doesn't. Never added all the same: it only makes
		-- the mana last by not using the skill.)
		return "its cooldown counts for the mana cost but not for the damage over time, which is counted as always on",
			mainSkill and mainSkill.skillTypes and mainSkill.skillTypes[SkillType.DamageOverTime] or false
	end
	if (granted.id == "SupportCloseCombatPlayer" or granted.id == "SupportCloseCombatPlayerTwo")
			and not (mainSkill and mainSkill.skillTypes and mainSkill.skillTypes[SkillType.Melee]) then
		return "its bonus needs the enemy right beside you, and this isn't a melee skill", true
	end
	if granted.legacy then
		return "Path of Building marks it as no longer obtainable", false, true
	end
	return nil
end

-- The ones on the main skill a player should know about: { { gem = "Immolate", reason = "...", legacy = nil } }, or nil.
local function collectUncountedSupports()
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	local out, seen = {}, {}
	for _, effect in ipairs(skill and skill.effectList or {}) do
		local granted = effect.grantedEffect
		local why, uncounted, legacy = uncountedSupportReason(effect, skill)
		if why and (uncounted or legacy) and not seen[granted.id] then
			seen[granted.id] = true
			out[#out + 1] = { gem = granted.name, reason = why, legacy = legacy }
		end
	end
	return #out > 0 and out or nil
end

-- The limited supports that apply to the main skill: { { gem = "Hit and Run", reason = "..." } }, or nil.
local function collectLimitedSupports()
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	local out, seen = {}, {}
	for _, effect in ipairs(skill and skill.effectList or {}) do
		local granted = effect.grantedEffect
		local why = granted and granted.support and granted.id and LIMITED_SUPPORTS[granted.id]
		if why and not seen[granted.id] then
			seen[granted.id] = true
			out[#out + 1] = { gem = granted.name, reason = why }
		end
	end
	return #out > 0 and out or nil
end

-- Whether the main skill's mana cost can be paid use after use: Path of Building's cost per second against
-- what comes back each second (regeneration, leech with mana on hit, and one mana flask at the rate its
-- charges allow), worked out for every calculation by mana_sustain.lua; a cost paid in life or energy shield
-- instead is checked against that pool's regeneration and leech. nil when it costs nothing a second.
local function collectManaSustain(out)
	local s = type(out.ExaltManaSustain) == "table" and out.ExaltManaSustain or nil
	if not s then
		return nil
	end
	local flask = s.flask
	return { costPerSecond = s.costPerSecond, regen = s.regen, leech = s.leech, income = s.income,
		deficit = s.deficit, manaDeficit = s.manaDeficit, costPerUse = s.costPerUse, pool = s.pool, life = s.life,
		energyShield = s.energyShield, battery = s.battery, castSpeedCost = s.castSpeedCost, channelShare = s.channelShare,
		placing = s.placing, font = s.font and { perSecond = s.font.perSecond } or nil, needsFont = s.needsFont,
		flask = flask and { name = flask.name, default = flask.default, perUse = flask.perUse,
			chargesPerUse = flask.chargesPerUse, chargesPerSecond = flask.chargesPerSecond,
			perSecond = flask.perSecond, full = flask.full, blocked = flask.blocked, stripped = flask.stripped,
			in_regen = flask.in_regen } or nil }
end

local function collectResourceNeed()
	local found = mainResourceNeed()
	if not found then
		return nil
	end
	local skill = build.calcsTab.mainEnv.player.mainSkill
	local words = found.words
	local names = {}
	for i, w in ipairs(words) do
		names[i] = w .. " charge"
	end
	local need = {
		skill = skill.activeEffect.grantedEffect.name,
		neededBy = found.neededBy,
		resource = words[1] == "glory" and "Glory" or table.concat(names, " or "),
		amount = found.amount,
		placing = found.placing, -- spent to place each totem, not on every use
		glory = words[1] == "glory",
		sources = {},
	}
	if need.glory then
		return need
	end
	local seen = {}
	local function source(name)
		name = tostring(name or "?")
		if not seen[name] and #need.sources < 5 then
			seen[name] = true
			need.sources[#need.sources + 1] = name
		end
	end
	local mainGem = skill.activeEffect.srcInstance
	local fewest
	for _, sg in ipairs(build.skillsTab.socketGroupList or {}) do
		if sg.enabled ~= false then
			for _, gem in ipairs(sg.gemList or {}) do
				if gem.enabled ~= false and gem ~= mainGem and gem.gemData then
					local grants, lacks = gemGrantsResource(gem, words)
					if grants then
						source(gem.gemData.name)
					elseif lacks then
						-- (one gem's only: the one that lacks least is the easiest to put right)
						local count = lacks.kill and 4 or lacks.fit and 3 or (lacks.parry and 1 or 0) + (lacks.weapon and 1 or 0)
						if not fewest or count < fewest then
							fewest = count
							need.needsParried = lacks.parry and gem.gemData.name or nil
							need.needsWeapon = lacks.weapon or nil
							need.onlyForKills = lacks.kill and gem.gemData.name or nil
							need.fitsNoSkill = lacks.fit and gem.gemData.name or nil
						end
					end
				end
			end
		end
	end
	for slotName, slot in pairs(build.itemsTab.slots or {}) do
		local item = slot.selItemId and slot.selItemId ~= 0 and build.itemsTab.items[slot.selItemId]
		local inUse = item and not weaponSet.slot(tostring(slotName)):find("Swap", 1, true)
			and (not slot.nodeId or build.spec.allocNodes[slot.nodeId])
		if inUse then
			for key, lines in pairs(item) do
				if type(key) == "string" and key:find("ModLines$") and type(lines) == "table" then
					for _, ml in ipairs(lines) do
						local current = type(ml) == "table"
							and (not item.CheckModLineVariant or item:CheckModLineVariant(ml))
						if current and grantsResource(ml.line or "", words) then
							source(item.name)
						end
					end
				end
			end
		end
	end
	for _, node in pairs(build.spec.allocNodes or {}) do
		for _, line in ipairs(node.sd or {}) do
			if grantsResource(line, words) then
				source(node.dn)
			end
		end
	end
	return need
end

-- What Boss DPS (PoB's CombinedDPS) is made of: (hit + impale + damage over time) x culling x reservation.
-- Without this, a gap such as a Bleed's share of the number is a mystery.
local function damageSplit(out)
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	local average = skill and skill.skillData and skill.skillData.showAverage
	local function v(...)
		for _, key in ipairs({ ... }) do
			local x = num(out[key])
			if x then
				return x
			end
		end
		return nil
	end
	-- a per-use skill whose Boss DPS was made per second (per_second.lua): its hit and impale at its use rate
	local converted = type(out.ExaltPerUse) == "table" and out.ExaltPerUse.converted and out.ExaltPerUse or nil
	if average and not converted then
		-- PoB counts no damage over time for a skill it shows per use (CombinedDPS is the average hit plus
		-- impale, times culling and reservation), so its bleed or ignite isn't part of the number
		return {
			hit = v("AverageDamage"),
			hitIsAverage = true,
			impale = v("ImpaleDPS"),
			cullMultiplier = v("CullMultiplier"),
			reservationMultiplier = v("ReservationDpsMultiplier"),
			combined = v("CombinedDPS"),
		}
	end
	return {
		hit = converted and converted.hit or v("TotalDPS"),
		impale = converted and converted.impale or v("ImpaleDPS"),
		perUse = converted and {
			damage = converted.perUse, rate = converted.rate, source = converted.source,
			ownAttackTime = converted.ownAttackTime, multiplier = converted.multiplier,
			fullChannel = converted.fullChannel,
		} or nil,
		stages = type(out.ExaltPerUse) == "table" and out.ExaltPerUse.stages or nil,
		skillDot = v("TotalDot"),
		bleed = v("TotalBleedDPS", "BleedDPS"),
		ignite = v("TotalIgniteDPS", "IgniteDPS"),
		poison = v("TotalPoisonDPS", "PoisonDPS"),
		otherDot = (v("CausticGroundDPS") or 0) + (v("BurningGroundDPS") or 0) + (v("CorruptingBloodDPS") or 0)
			+ (v("DecayDPS") or 0),
		dotCapped = out.showTotalDotDPS and true or nil,
		cullMultiplier = v("CullMultiplier"),
		reservationMultiplier = v("ReservationDpsMultiplier"),
		combined = v("CombinedDPS"),
	}
end

-- When the main skill's damage is dealt by what it summons, which isn't counted (the numbers here are the character's own):
-- its kind, "companion" or "minion", and what still has to be chosen in Path of Building, "beast" or "monster" (an import
-- doesn't keep the choice, so the skill has no minion then). nil for a skill with damage of its own, for one whose minion
-- deals none either (a Skeletal Cleric heals), and for one Path of Building has no minion for (Mist Raven).
-- name: grantedEffect.name isn't used, as Path of Building writes the last beast it worked out into that shared table
-- ("Companion: {0}" when there was none), whichever skill is the main one.
local function minionDamage(out)
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	local gem = skill and skill.activeEffect and skill.activeEffect.grantedEffect
	if not gem or type(gem.minionList) ~= "table" or (num(out.CombinedDPS) or 0) > 0 then
		return nil
	end
	if skill.minion and not (type(out.Minion) == "table" and (num(out.Minion.CombinedDPS) or 0) > 0) then
		return nil
	end
	local companion = skill.skillTypes and skill.skillTypes[SkillType.Companion]
	local source = skill.activeEffect.srcInstance or {}
	local calcs = package.loaded["Modules.CalcBase"]
	return {
		name = skill.minion and calcs.getActiveSkillDisplayName(skill) or source.nameSpec or source.gemData and source.gemData.name,
		kind = companion and "companion" or "minion",
		choose = not skill.minion and (companion and "beast" or "monster") or nil,
	}
end

-- How near, in metres, one enemy has to be for the character to be Surrounded by it alone (Constricting Command), when
-- Path of Building counts that; nil when it takes more enemies, it's too far, or the build's own setting says so.
local function surroundedByOne(out)
	local env = build.calcsTab.mainEnv
	local modDB = env and env.player and env.player.modDB
	if not modDB or not modDB.conditions.Surrounded or build.configTab.input.conditionSurrounded then
		return nil
	end
	return math.max(modDB:Sum("BASE", nil, "SurroundedMinimum"), 1) == 1 and num(out.SurroundedRadiusMetres) or nil
end

local function collectStats()
	local out = build.calcsTab.mainOutput or {}
	local stats = {}
	for _, key in ipairs(HEADLINE) do
		stats[key] = num(out[key])
	end
	local spec = build.spec
	local used, ascUsed, _, _, set1Used, set2Used, set3Used = spec:CountAllocNodes()
	-- PoB's rule: a weapon-set point is spent once for a node in every set, so only the most used set costs
	-- points (Build.lua EstimatePlayerProgress); each set has its quest points, plus converted ones
	local setsUsed = { set1Used or 0, set2Used or 0, set3Used or 0 }
	local mostUsed = math.max(setsUsed[1], setsUsed[2], setsUsed[3])
	used = used - (setsUsed[1] + setsUsed[2] + setsUsed[3] - mostUsed)

	-- How high a level these points need (PoB's own estimate), then restore the level.
	local requestedLevel = build.characterLevel
	local autoMode = build.characterLevelAutoMode
	build.characterLevelAutoMode = true
	build:EstimatePlayerProgress()
	local requiredLevel = build.characterLevel
	build.characterLevelAutoMode = autoMode
	if build.characterLevel ~= requestedLevel then
		setLevel(requestedLevel)
		build.buildFlag = true
		frame()
		out = build.calcsTab.mainOutput or {}
		for _, key in ipairs(HEADLINE) do
			stats[key] = num(out[key])
		end
	end

	local mainSkill
	local env = build.calcsTab.mainEnv
	if env and env.player and env.player.mainSkill and env.player.mainSkill.activeEffect then
		mainSkill = env.player.mainSkill.activeEffect.grantedEffect.name
	end

	local okMinion, minion = pcall(minionDamage, out)
	local pobWarnings = {}
	for _, line in pairs(build.controls.warnings.lines or {}) do
		pobWarnings[#pobWarnings + 1] = (tostring(line):gsub("%^%x", ""):gsub("%^x%x%x%x%x%x%x", ""))
	end

	local allocatedIds = {}
	for id in pairs(spec.allocNodes) do
		allocatedIds[#allocatedIds + 1] = id
	end
	table.sort(allocatedIds)

	local unmodelled, mainUnmodelled = collectUnmodelled()
	local okNeed, resourceNeed = pcall(collectResourceNeed)
	local okSplit, split = pcall(damageSplit, out)
	local okLimited, limited = pcall(collectLimitedSupports)
	local okUncounted, uncounted = pcall(collectUncountedSupports)
	local okSustain, sustain = pcall(collectManaSustain, out)
	local okSockets, sockets = pcall(collectSockets)
	local perUse = type(out.ExaltPerUse) == "table" and out.ExaltPerUse or nil
	local okFull, fullDps = pcall(collectFullDps, out)
	-- a pasted code's main skill can be one of its other weapon set
	local mainGroup = build.skillsTab.socketGroupList[build.mainSocketGroup]
	local okBuffs, buffs = pcall(conditionalBuffs.describe, build.calcsTab.mainEnv)
	local okMastery, mastery = pcall(weaponMastery.readout, spec, mainGroup and mainGroup.usingSkillSet or weaponSet.set(1))
	local setMax
	if mostUsed > 0 then
		local quest = build.acts and build.maxActs and build.acts[build.maxActs] and build.acts[build.maxActs].questPoints or 0
		setMax = quest + (tonumber(out.PassivePointsToWeaponSetPoints) or 0)
	end
	return {
		class = spec.curClassName,
		ascendancy = spec.curAscendClassName ~= "None" and spec.curAscendClassName or nil,
		level = build.characterLevel,
		mainSkill = okMinion and minion and minion.name or mainSkill,
		stats = stats,
		passivePointsUsed = used,
		ascendancyPointsUsed = ascUsed,
		levelNeededForPassives = requiredLevel,
		passivePointsAvailable = pointsAvailable(build.characterLevel),
		weaponSetPointsUsed = mostUsed > 0 and { setsUsed[1], setsUsed[2] } or nil,
		weaponSetPointsAvailable = setMax,
		fullDps = okFull and fullDps or nil,
		allocatedNodes = allocatedIds,
		pobWarnings = pobWarnings,
		playability = collectPlayability(out),
		unmodelled = unmodelled,
		mainUnmodelled = mainUnmodelled,
		resourceNeed = okNeed and resourceNeed or nil,
		damageSplit = okSplit and split or nil,
		perUse = perUse,
		totem = type(out.ExaltTotem) == "table" and out.ExaltTotem or nil, -- a totem uses the main skill (totem.lua)
		minionDamage = okMinion and minion or nil,
		weaponMastery = okMastery and mastery or nil, -- Master at Arms' free one for the scored set (weapon_mastery.lua)
		barrage = type(out.ExaltBarrage) == "table" and out.ExaltBarrage or nil, -- its repeats, left out (barrage.lua)
		surroundedByOne = surroundedByOne(out), -- the radius, when the boss alone is enough
		conditionalBuffs = okBuffs and buffs or nil, -- buffs left out of Boss DPS (conditional_buffs.lua)
		limitedSupports = okLimited and limited or nil,
		uncountedSupports = okUncounted and uncounted or nil,
		manaSustain = okSustain and sustain or nil,
		sockets = okSockets and #sockets > 0 and sockets or nil,
		choicesNotPicked = #choiceNotes > 0 and choiceNotes or nil,
		attributeNodes = attributeNodeCounts(spec),
		choices = (function()
			local c = chosenOptions(spec)
			return #c > 0 and c or nil
		end)(),
	}
end

---------------------------------------------------------------------------
-- Operations
---------------------------------------------------------------------------

local ops = {}

function ops.ping()
	return { pong = true, treeVersion = build.spec and build.spec.treeVersion }
end

-- Every passive node id the latest tree has (the one builds are put together on, not the tree of the last
-- code scored): a code from a newer Path of Building can have nodes this one doesn't know, which the
-- importer then leaves out.
function ops.tree_nodes()
	local tree = main.tree[latestTreeVersion]
	if not tree then
		tree = main:LoadTree(latestTreeVersion)
		-- loading a tree sets the jewel radii for its version: put the loaded build's back
		if build.spec and build.spec.treeVersion then
			data.setJewelRadiiGlobally(build.spec.treeVersion)
		end
	end
	local ids = {}
	for id in pairs(tree.nodes) do
		if type(id) == "number" then
			ids[#ids + 1] = id
		end
	end
	table.sort(ids)
	return { treeVersion = latestTreeVersion, ids = ids }
end

function ops.classes()
	local tree = build.spec.tree
	local list = {}
	for classId, class in pairs(tree.classes) do
		local asc = {}
		for ascId, ascClass in pairs(class.classes or {}) do
			if ascId ~= 0 then
				asc[#asc + 1] = ascClass.name
			end
		end
		table.sort(asc)
		list[#list + 1] = { class = class.name, ascendancies = asc }
	end
	table.sort(list, function(a, b)
		return a.class < b.class
	end)
	return { treeVersion = build.spec.treeVersion, classes = list }
end

local attributesAsBuilt = {} -- rememberAttributes' for the last build assemble made

-- Assemble a fresh build from a driver payload (see build_format.py) and summarise it.
local function assemble(b)
	local warnings = {}
	choiceNotes, deliberateChoices = {}, {}
	newBuild()
	weaponSet.used = b.weapon_set == 2 and 2 or 1
	build.itemsTab.activeItemSet.weaponSet = weaponSet.used
	hookPerSecond()
	checkPrompt()
	local spec = build.spec
	indexNodes(spec)
	selectClass(spec, b.class, b.ascendancy, warnings)
	questRewards.allocateUsual(spec)
	setLevel(tonumber(b.level) or 90)
	-- Items first: item-granted skills add their own socket groups.
	addItems(b.items, warnings)
	frame()
	addSkills(b.skills, warnings)
	readPathJewels(spec, b.path_jewels, warnings)
	readTreeJewels(b.tree_jewels, warnings)
	local allocated = allocateBySet(spec, b, warnings)
	equipPathJewels(spec) -- one no path needed yet: its socket is taken, so it's in the build all the same
	equipTreeJewels(spec)
	local items = placeItems(warnings)
	applyRunes(b.runes, warnings, false)
	local catalysts = applyCatalysts(b.catalysts, warnings)
	noteDefaultChoices(spec, warnings)
	attributesAsBuilt = rememberAttributes(spec)
	applyAttributePreference(spec, b.attribute_preference, b.attribute_split)
	spec:AddUndoState()
	applyConfig(b.config, warnings)
	perSecond.useFullChannels(build)
	build.buildFlag = true
	frame()
	local result = collectStats()
	for _, group in ipairs(b.skills or {}) do
		if group.main and group.held and not (result.totem and result.totem.held) then
			result.playability.totemLost = group.gems[1].name -- its totem can't use the main skill
		end
	end
	-- one point over, all quests done: the league's bonus point, which the server's own note explains
	local leaguePoint = result.passivePointsUsed == result.passivePointsAvailable + 1
		and result.levelNeededForPassives == result.level + 1
	if result.levelNeededForPassives and result.levelNeededForPassives > result.level and not leaguePoint then
		table.insert(warnings, string.format("these passives need about level %d, but the build is level %d",
			result.levelNeededForPassives, result.level))
	end
	result.warnings = warnings
	result.items = items
	result.pathedTargets = allocated
	for _, j in ipairs(pathJewels) do
		result.pathJewels = result.pathJewels or {}
		table.insert(result.pathJewels, { jewel = j.jewel, of = j.of, socket = j.socket, equipped = j.equipped })
	end
	result.treeJewels = countTreeJewels(spec)
	result.catalysts = catalysts
	result.uniqueRolls = #uniqueRolls > 0 and uniqueRolls or nil
	result.legacies = beltLegacies
	result.uniquePicks = #pickedLines > 0 and pickedLines or nil
	return result
end

-- What the optimizer needs from the driver.
local ctx = {
	assemble = assemble,
	-- the build assemble just made, with another attribute setting: the same numbers as assembling it again, far sooner
	switchAttributes = function(pref, split)
		switchAttributes(build.spec, attributesAsBuilt, pref, split)
	end,
	pickAttributes = true, -- the optimizer picks what the +attribute nodes give (not for an imported build)
	frame = frame,
	num = num,
	configOption = configOption,
	checkConfigValue = checkConfigValue,
	lastItems = function()
		return lastItems
	end,
	lastMainGroupIndex = function()
		return lastMainGroupIndex
	end,
	isResourceSource = function(gem)
		local ok, yes = pcall(gemIsResourceSource, gem)
		return ok and yes
	end,
	limitedSupportReason = limitedSupportReason,
	uncountedSupportReason = uncountedSupportReason,
}

-- A full-channel skill's number (per_second.lua) assumes full channels back to back, so two others go beside
-- it: the same build releasing at one stage every time (scored by the same rule), and at the most stages its
-- shortest possible Channel reaches when that's more than one; and what Path of Building
-- itself shows, the damage of one use at the stages the build came with. Calculates the build again for each
-- and then puts it back, so only a build being scored gets them, not the optimizer's trials.
local function addChannelNumbers(info)
	if not (type(info) == "table" and info.converted and info.fullChannel) then
		return
	end
	local group = build.skillsTab.socketGroupList[build.mainSocketGroup]
	local gem
	for _, g in ipairs(group and group.gemList or {}) do
		local effect = g.gemData and g.gemData.grantedEffect or g.grantedEffect
		if effect and effect.id == info.id then
			gem = g
			break
		end
	end
	if not gem then
		return
	end
	local full, fullCalcs = gem.skillStageCount, gem.skillStageCountCalcs
	local function at(stages)
		gem.skillStageCount = stages
		build.buildFlag = true
		frame()
		local other = (build.calcsTab.mainOutput or {}).ExaltPerUse
		return type(other) == "table" and other or {}
	end
	local own = perSecond.ownStages(gem)
	perSecond.comparing = true
	local ok, err = pcall(function()
		local one = at(1)
		info.fullChannel.oneStage = one.converted
		-- (PoB's minimum channel time, whatever the stages)
		local shortest = info.fullChannel.minimum and info.time
			and math.min(info.fullChannel.stages, math.floor(info.fullChannel.minimum / info.time + 1e-9)) or 1
		if shortest > 1 and shortest < info.fullChannel.stages then
			info.fullChannel.shortestStages, info.fullChannel.shortest = shortest, at(shortest).converted
		end
		info.fullChannel.pobStages = own
		if info.fullChannel.countedSeconds then
			perSecond.ownChannelTime = true -- (PoB's own number has the build's own "Channeling for" setting)
			info.fullChannel.pobPerUse = at(own).perUse
		else
			info.fullChannel.pobPerUse = (own == full and info or own == 1 and one or at(own)).perUse
		end
	end)
	perSecond.comparing, perSecond.ownChannelTime = nil, nil
	gem.skillStageCount, gem.skillStageCountCalcs = full, fullCalcs
	build.buildFlag = true
	frame()
	if not ok then
		error(err, 0)
	end
end

-- What Boss DPS would be with each buff that's left out up (conditional_buffs.lua). Calculates the build again for each
-- and then puts it back, so only a build being scored gets them, not the optimizer's trials.
local function addBuffNumbers(buffs)
	local counting
	local ok, err = pcall(function()
		for _, buff in ipairs(buffs or {}) do
			if not buff.counted then
				counting = buff.id
				conditionalBuffs.count(counting, true)
				build.buildFlag = true
				frame()
				buff.with = num((build.calcsTab.mainOutput or {}).CombinedDPS)
				conditionalBuffs.count(counting, false)
				counting = nil
			end
		end
	end)
	if counting then
		conditionalBuffs.count(counting, false)
	end
	if buffs then
		build.buildFlag = true
		frame()
	end
	if not ok then
		error(err, 0)
	end
end

function ops.score(req)
	local b = req.build or error("missing 'build'", 0)
	local result = assemble(b)
	pcall(addChannelNumbers, result.perUse) -- (without them the number itself still stands)
	pcall(addBuffNumbers, result.conditionalBuffs)
	result.xml = build:SaveDB("exalt-engine")
	result.conditions = optimizer.conditions(b.config, ctx)
	return result
end

-- Validate and fill rare items and tune the main skill's supports (see optimizer.lua).
-- Sends progress lines before the final response.
function ops.optimize(req)
	local b = req.build or error("missing 'build'", 0)
	ctx.progress = function(done, total, message)
		boot.emit({ id = req.id, progress = { done = done, total = total, message = message } })
	end
	return optimizer.optimize(b, type(req.options) == "table" and req.options or {}, ctx)
end

-- Load a PoB XML build. `config` (optional) is set over the build's own Configuration tab, after
-- the keys in `reset` (optional list) are cleared back to PoB's defaults; e.g. a goal fixing the enemy.
-- Returns the code with its Time-Lost jewels' missing words when that counts for the build, or nil (jewels.lua: mend).
local function loadXml(xml, name, config, reset, warnings)
	local mended, jewelWords = jewels.mend(xml)
	weaponSet.used = 1 -- a code keeps its own slots
	choiceNotes, deliberateChoices = {}, {} -- an imported build keeps its own choices
	hookPerSecond()
	loadBuildFromXML(mended, name or "imported")
	checkPrompt()
	frame()
	if not build.spec then
		error("PoB could not load this build", 0)
	end
	-- A code with none of the quest rewards' passives is from before Path of Building had them (or never had
	-- them ticked): give it the usual ones. A Path of Building that still has them in its Configuration tab
	-- (0.26.0 and older) counts them itself.
	if not configOption(questRewards.USUAL["Gembloom Skull"].key) then
		if questRewards.giveLoaded(build) > 0 then
			local chosen = questRewards.chosenInConfig(build.configTab.input)
			table.insert(warnings, "this code has no campaign quest rewards on its passive tree (older Path of Building "
				.. "versions kept them in the Configuration tab), so the usual ones are counted: Spirit, life, mana and "
				.. "resistances" .. (chosen > 0 and string.format("; the %d it picked an option for %s left out", chosen,
				chosen == 1 and "is" or "are") or ""))
		end
		build.buildFlag = true
	end
	-- a code's choice passive options are its own choices
	for id, node in pairs(build.spec.allocNodes or {}) do
		local override = build.spec.hashOverrides and build.spec.hashOverrides[id]
		if node.isMultipleChoiceVariant and override and override.variantEffectId then
			deliberateChoices[id] = true
		end
	end
	if type(reset) == "table" then
		local cleared = {}
		for _, key in ipairs(reset) do
			if type(key) == "string" and build.configTab.input[key] ~= nil then
				build.configTab.input[key] = nil
				cleared[#cleared + 1] = key
			end
		end
		if #cleared > 0 then
			table.sort(cleared)
			table.insert(warnings, "reset the build's own enemy settings: " .. table.concat(cleared, ", "))
			build.configTab:BuildModList()
			build.buildFlag = true
		end
	end
	if type(config) == "table" then
		applyConfig(config, warnings)
	end
	if perSecond.useFullChannels(build) then
		build.buildFlag = true
	end
	frame()
	local counts, did = false, {}
	for socket, control in pairsSortByKey(build.itemsTab.sockets) do
		local j = jewelWords[control.selItemId]
		if j and build.spec.allocNodes[socket] then
			counts = counts or j.given > 0
			did[#did + 1] = { name = j.name, socket = socket, given = j.given, left = j.left }
		end
	end
	for _, note in ipairs(jewels.wordsNotes(did, true)) do
		table.insert(warnings, note)
	end
	return counts and mended or nil
end

function ops.score_xml(req)
	local xml = req.xml or error("missing 'xml'", 0)
	local warnings = {}
	local mended = loadXml(xml, req.name, req.config, req.reset_config, warnings)
	-- its own weapons and runes are the set's it is used in (what the lists of runes and sources read)
	weaponSet.used = build.itemsTab.activeItemSet.weaponSet == 2 and 2 or 1
	local result = collectStats()
	pcall(addChannelNumbers, result.perUse)
	pcall(addBuffNumbers, result.conditionalBuffs)
	result.warnings = warnings
	result.xml = build:SaveDB("exalt-engine")
	result.mendedXml = mended
	if req.conditions then
		-- what the build's own Configuration tab assumes (the goal's own settings aside)
		local own = {}
		for key, value in pairs(build.configTab.input) do
			if type(req.config) ~= "table" or req.config[key] == nil then
				own[key] = value
			end
		end
		result.conditions = optimizer.conditions(own, ctx)
	end
	return result
end

---------------------------------------------------------------------------
-- Optimizing an imported (XML) build
---------------------------------------------------------------------------
-- The optimizer works on a driver payload and rebuilds every variant through ctx.assemble. For an
-- imported build the payload is a thin view of the XML: `items` lists its rares in the slots the
-- optimizer may edit, as bare bases (no explicit mods, base implicits only) so they are re-rolled
-- like an AI build's (item level and roll from the options); `skills` mirrors its socket groups
-- gem by gem. assembleXml reloads the XML each time and applies just those two things, so the
-- passive tree, jewels, flasks, charms and weapon-swap gear stay exactly as the build has them.
-- Uniques are kept but set to mid rolls, like the uniques an AI build gets.

local XML_EDITABLE_SLOTS = {
	["Weapon 1"] = true, ["Weapon 2"] = true, Helmet = true, ["Body Armour"] = true, Gloves = true,
	Boots = true, Amulet = true, ["Ring 1"] = true, ["Ring 2"] = true, Belt = true,
}

local function sortedSlotNames()
	local names = {}
	for name, slot in pairs(build.itemsTab.slots) do
		if not slot.nodeId then
			names[#names + 1] = name
		end
	end
	table.sort(names)
	return names
end

local function gemName(gem)
	return (gem.gemData and gem.gemData.name) or (gem.grantedEffect and gem.grantedEffect.name) or gem.nameSpec or ""
end

-- Text a rare item line may hold (as build_format.py allows for item names).
local function cleanName(s)
	s = tostring(s or ""):gsub("[%c]", " "):gsub("^%s+", ""):gsub("%s+$", "")
	if s == "" or #s > 60 then
		return "Exalt Engine Target"
	end
	return s
end

local function midRollUniques()
	local mid = main.defaultItemAffixQuality or 0.5
	for _, name in ipairs(sortedSlotNames()) do
		local slot = build.itemsTab.slots[name]
		local item = slot.selItemId and slot.selItemId ~= 0 and build.itemsTab.items[slot.selItemId]
		if item and (item.rarity == "UNIQUE" or item.rarity == "RELIC") then
			local changed = false
			for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {} }) do
				for _, modLine in ipairs(list) do
					if modLine.range and modLine.range ~= mid then
						modLine.range = mid
						changed = true
					end
				end
			end
			if changed then
				item:BuildAndParseRaw()
				item:BuildModList()
				build.buildFlag = true
			end
		end
	end
end

-- The driver payload view of the loaded XML build (see above).
local function xmlPayload()
	local spec = build.spec
	-- an item that grants the main skill stays as it is: a new item in its slot would take the skill away
	local main = build.skillsTab.socketGroupList[build.mainSocketGroup]
	local keepSlot = main and type(main.source) == "string" and main.source:match("^Item:") and main.slot
	local items, catalysts = {}, {}
	for _, name in ipairs(sortedSlotNames()) do
		local slot = build.itemsTab.slots[name]
		local item = slot.selItemId and slot.selItemId ~= 0 and build.itemsTab.items[slot.selItemId]
		if item and XML_EDITABLE_SLOTS[name] and name ~= keepSlot and item.rarity == "RARE" and item.baseName then
			local raw = table.concat({ "Rarity: RARE", cleanName(item.title), item.baseName, "Implicits: 0" }, "\n")
			items[#items + 1] = { raw = raw, slot = name, label = item.name }
			local c = catalyst.of(item)
			if c then -- (the re-rolled piece keeps its kind; uniques keep theirs from the code)
				catalysts[#catalysts + 1] = { slot = name, kind = c.kind, quality = c.quality }
			end
		end
	end
	local skills = {}
	for i, sg in ipairs(build.skillsTab.socketGroupList) do
		local gems = {}
		for k, gem in ipairs(sg.gemList) do
			gems[k] = { name = gemName(gem), level = gem.level, quality = gem.quality }
		end
		local info = i == build.mainSocketGroup and (build.calcsTab.mainOutput or {}).ExaltTotem
		skills[i] = { main = (i == build.mainSocketGroup), gems = gems, held = info and info.held or nil }
	end
	return {
		class = spec.curClassName,
		ascendancy = spec.curAscendClassName ~= "None" and spec.curAscendClassName or nil,
		level = build.characterLevel,
		items = items,
		skills = skills,
		catalysts = #catalysts > 0 and catalysts or nil,
	}
end

-- The support with this name (only supports are changed in a code). A few share theirs with a skill: Unleash.
local supportByName
local function findSupport(name)
	if not supportByName then
		supportByName = {}
		local ids = {}
		for id in pairs(data.gems) do
			ids[#ids + 1] = id
		end
		table.sort(ids)
		for _, id in ipairs(ids) do
			local g = data.gems[id]
			if type(g.name) == "string" and g.grantedEffect and g.grantedEffect.support and not supportByName[g.name] then
				supportByName[g.name] = g
			end
		end
	end
	return supportByName[name]
end

local function makeXmlAssemble(req, state)
	return function(p)
		local warnings = {}
		loadXml(req.xml, req.name, req.config, req.reset_config, warnings)
		-- The payload's skill groups, in the order the XML loads them. A new item in a slot takes away the
		-- skill group the old item granted (Path of Building removes it), and every group after it moves up
		-- one: the payload's groups are matched to these, not to a position in the live list.
		local loaded = {}
		for i, sg in ipairs(build.skillsTab.socketGroupList) do
			loaded[i] = sg
		end
		midRollUniques()
		-- Rares from the payload replace what the build has in their slots.
		local placed, report = {}, {}
		for index, spec in ipairs(p.items or {}) do
			local item = spec.raw and new("Item"):Item(spec.raw)
			if not item or not item.base then
				table.insert(warnings, "item '" .. tostring(spec.label or "?") .. "': unknown base type")
			else
				quality.apply(item):BuildModList()
				local slot = spec.slot and build.itemsTab.slots[spec.slot]
				if not slot or slot.nodeId or not build.itemsTab:IsItemValidForSlot(item, spec.slot) then
					table.insert(warnings, "item '" .. item.name .. "' cannot go in slot '" .. tostring(spec.slot) .. "'")
				else
					build.itemsTab:AddItem(item, true)
					slot:SetSelItemId(item.id)
					placed[#placed + 1] = { index = index, item = item }
				end
			end
		end
		build.itemsTab:PopulateSlots()
		build.itemsTab:AddUndoState()
		-- the build's own runes and soul cores out, the payload's in (one rule for every build)
		applyRunes(p.runes, warnings, true)
		applyCatalysts(p.catalysts, warnings, true)
		build.buildFlag = true
		frame()
		state.lastItems = {}
		for _, entry in ipairs(placed) do
			local equippedIn
			for slotName, slot in pairs(build.itemsTab.slots) do
				if slot.selItemId == entry.item.id and not slot.nodeId then
					equippedIn = slotName
				end
			end
			if not equippedIn then
				table.insert(warnings, "item '" .. entry.item.name .. "' is not equipped (slot taken or not valid)")
			end
			report[#report + 1] = { name = entry.item.name, slot = equippedIn }
			state.lastItems[#state.lastItems + 1] = { index = entry.index, item = entry.item, slot = equippedIn }
		end
		-- Gems the payload changes (the optimizer only changes the main group's supports), in the group
		-- they belong to: a group an item granted may be gone now.
		local live = {}
		for _, sg in ipairs(build.skillsTab.socketGroupList) do
			live[sg] = true
		end
		for i, group in ipairs(p.skills or {}) do
			local sg = live[loaded[i]] and loaded[i] or nil
			local changed = false
			for k, gem in ipairs(sg and group.gems or {}) do
				local liveGem = sg.gemList[k]
				if liveGem and type(gem.name) == "string" and gem.name ~= gemName(liveGem) then
					local gemData = findSupport(gem.name)
					if not gemData then
						table.insert(warnings, "unknown gem '" .. gem.name .. "'")
					else
						liveGem.gemId, liveGem.skillId, liveGem.nameSpec = gemData.id, nil, gemData.name
						liveGem.level, liveGem.quality = tonumber(gem.level) or 1, tonumber(gem.quality) or 0
						liveGem.enabled, liveGem.corrupted, liveGem.corruptLevel = true, false, 0
						changed = true
					end
				end
			end
			if changed then
				build.skillsTab:ProcessSocketGroup(sg)
				build.buildFlag = true
			end
		end
		frame()
		-- the main group's place in the payload, not in the live list
		local mainGroup = build.skillsTab.socketGroupList[build.mainSocketGroup]
		state.lastMainGroupIndex = nil
		for i, sg in ipairs(loaded) do
			if sg == mainGroup then
				state.lastMainGroupIndex = i
			end
		end
		local result = collectStats()
		result.warnings = warnings
		result.items = report
		return result
	end
end

-- For the tests: the optimizer's quick attribute trials against assembling each setting from scratch.
-- req: {build, settings = {{preference?, split?}, ...}}. The settings are tried in turn on one live build, as the
-- optimizer does. Per setting: how many of Path of Building's numbers were compared (and what each attribute passive
-- gives, as "passive <id>"), the ones that differ, each attribute passive's text, and the damage.
function ops.attribute_trials(req)
	local function numbers(t, prefix, out, depth)
		for k, v in pairs(t) do
			if type(k) ~= "table" then
				local name = prefix .. tostring(k)
				if type(v) == "table" then
					if depth < 3 then
						numbers(v, name .. ".", out, depth + 1)
					end
				elseif type(v) == "number" then
					out[name] = string.format("%.17g", v)
				elseif type(v) ~= "function" then
					out[name] = tostring(v)
				end
			end
		end
		return out
	end
	local function read()
		local out, passives = numbers(build.calcsTab.mainOutput or {}, "", {}, 0), {}
		for id, node in pairs(build.spec.allocNodes) do
			if node.isAttribute then
				passives[tostring(id)] = table.concat(node.sd or {}, " / ")
				out["passive " .. id] = passives[tostring(id)]
			end
		end
		return { out = out, passives = passives,
			dps = num((build.calcsTab.mainOutput or {}).CombinedDPS) }
	end
	local function with(setting)
		local b = {}
		for k, v in pairs(req.build) do
			b[k] = v
		end
		b.attribute_preference, b.attribute_split = setting.preference, setting.split
		return b
	end
	local fresh, quick, list = {}, {}, {}
	for i, setting in ipairs(req.settings) do
		assemble(with(setting))
		fresh[i] = read()
	end
	assemble(with(req.settings[1]))
	for i, setting in ipairs(req.settings) do
		switchAttributes(build.spec, attributesAsBuilt, setting.preference, setting.split)
		quick[i] = read()
	end
	for i in ipairs(req.settings) do
		local a, b, compared, differ = fresh[i].out, quick[i].out, 0, {}
		for name, v in pairs(a) do
			compared = compared + 1
			if b[name] ~= v then
				differ[#differ + 1] = name
			end
		end
		for name in pairs(b) do
			if a[name] == nil then
				differ[#differ + 1] = name
			end
		end
		table.sort(differ)
		list[i] = { compared = compared, differ = differ, dps = fresh[i].dps, passives = fresh[i].passives }
	end
	return { trials = list }
end

-- Optimize an imported build: the same optimizer entry as "optimize", on the XML view above.
-- req: {xml, name?, config?, reset_config?, options?}. The result is optimize's, plus `payload`
-- (the view the optimizer ran on, for reference).
function ops.optimize_xml(req)
	if type(req.xml) ~= "string" then
		error("missing 'xml'", 0)
	end
	loadXml(req.xml, req.name, req.config, req.reset_config, {})
	-- the main skill as the code has it: the optimizer's first build already has bare bases for its rares
	local env = build.calcsTab.mainEnv
	local loadedMain = env and env.player and env.player.mainSkill and env.player.mainSkill.activeEffect
		and env.player.mainSkill.activeEffect.grantedEffect.name
	local payload = xmlPayload()
	payload.config = type(req.config) == "table" and req.config or {}
	local state = { lastItems = {} }
	local xctx = {}
	for k, v in pairs(ctx) do
		xctx[k] = v
	end
	xctx.assemble = makeXmlAssemble(req, state)
	xctx.pickAttributes = false -- the imported tree, attribute picks included, is kept as it is
	xctx.mainSkillName = loadedMain
	xctx.ownTotems = ((build.calcsTab.mainOutput or {}).ExaltTotem or {}).keeps or 1
	xctx.lastItems = function()
		return state.lastItems
	end
	xctx.isResourceSource = ctx.isResourceSource
	xctx.limitedSupportReason = ctx.limitedSupportReason
	xctx.lastMainGroupIndex = function()
		return state.lastMainGroupIndex
	end
	xctx.progress = function(done, total, message)
		boot.emit({ id = req.id, progress = { done = done, total = total, message = message } })
	end
	local result = optimizer.optimize(payload, type(req.options) == "table" and req.options or {}, xctx)
	return result
end

-- Other supports for the main skill on a pasted build, everything else as its code has it (optimizer.lua ownSupports).
-- req: {xml, name?, config?, reset_config?, options?}. Each set in the result also has `xml`: the code with only
-- those supports changed, which score_xml (same config) scores the same.
function ops.own_supports(req)
	if type(req.xml) ~= "string" then
		error("missing 'xml'", 0)
	end
	loadXml(req.xml, req.name, req.config, req.reset_config, {})
	local xctx = {}
	for k, v in pairs(ctx) do
		xctx[k] = v
	end
	xctx.lastMainGroupIndex = function()
		return build.mainSocketGroup
	end
	xctx.progress = function(done, total, message)
		boot.emit({ id = req.id, progress = { done = done, total = total, message = message } })
	end
	local found = optimizer.ownSupports(xmlPayload(), type(req.options) == "table" and req.options or {}, xctx)
	for _, set in ipairs(found.sets) do
		loadXml(req.xml, req.name, req.config, req.reset_config, {})
		local sg = build.skillsTab.socketGroupList[build.mainSocketGroup]
		for _, place in ipairs(set.places) do
			local gem, gemData = sg.gemList[place.position], findSupport(place.name)
			gem.gemId, gem.skillId, gem.nameSpec = gemData.id, nil, gemData.name
			gem.level, gem.quality, gem.enabled, gem.corrupted, gem.corruptLevel = 1, 0, true, false, 0
		end
		build.skillsTab:ProcessSocketGroup(sg)
		build.buildFlag = true
		frame()
		set.places = nil
		set.xml = build:SaveDB("exalt-engine")
	end
	return found
end

---------------------------------------------------------------------------
-- Main loop
---------------------------------------------------------------------------

boot.emit({ id = 0, ok = true, result = { ready = true } })

for line in io.stdin:lines() do
	if line:match("%S") then
		local req, _, err = json.decode(line)
		if type(req) ~= "table" then
			boot.emit({ id = json.null, ok = false, error = "bad JSON: " .. tostring(err) })
		elseif req.op == "shutdown" then
			boot.emit({ id = req.id, ok = true, result = {} })
			break
		else
			local handler = ops[req.op or ""]
			if not handler then
				boot.emit({ id = req.id, ok = false, error = "unknown op '" .. tostring(req.op) .. "'" })
			else
				local ok, res = xpcall(function()
					return handler(req)
				end, function(e)
					-- Full traceback goes to stderr (pob.py keeps the tail); the caller gets the message.
					io.stderr:write(debug.traceback(tostring(e), 2), "\n")
					return tostring(e)
				end)
				if ok then
					boot.emit({ id = req.id, ok = true, result = res })
				else
					boot.emit({ id = req.id, ok = false, error = tostring(res) })
				end
			end
		end
	end
end
