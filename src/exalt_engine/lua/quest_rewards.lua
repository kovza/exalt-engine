-- The campaign's permanent quest rewards (Spirit, life, mana, resistances): shared by the driver and the
-- data exports.
--
-- Up to 0.26.0 Path of Building kept them in its Configuration tab, and the ones without a choice were on
-- by default. From 0.27.0 they are free passives beside the tree, and none is allocated by default, so a
-- build put together without them is 100 Spirit, 10% elemental resistances and some life and mana short of
-- any character that finished the campaign. Exalt Engine gives every build the same ones as before.
--
-- Left out, as before: rewards with a choice (a charm slot or charm duration, ...), and the ones 0.27.0
-- added that no earlier version counted (Vorana's, Medved's and Uhtred's Boon). On a Path of Building
-- without these passives nothing here does anything.

local M = {}

-- Each usual reward's passive, its key in the Configuration tab of 0.26.0 and older (a code from there holds
-- the key only when the player turned the reward off), and what it gives.
M.USUAL = {
	["Head of the Winter Wolf"] = { key = "questAct 1ClearfellBeira", stat = "+10% to Cold Resistance" },
	["Gembloom Skull"] = { key = "questAct 1FreythornKing In The Mists", stat = "+30 to Spirit" },
	["Candlemass' Essence"] = { key = "questAct 1Ogham ManorCandlemass", stat = "+20 to maximum Life" },
	["Sisters of Garukhan"] = { key = "questAct 2Spires of DesharSisters of Garukhan Shrine", stat = "+10% to Lightning Resistance" },
	["Gemrot Skull"] = { key = "questAct 3Azak BogIgnagduk", stat = "+30 to Spirit" },
	["The Flame Core"] = { key = "questAct 3Jiquani's MachinariumBlackjaw", stat = "+10% to Fire Resistance" },
	["Eye of Hinekora"] = { key = "questAct 4Eye of HinekoraSilent Hall", stat = "5% increased maximum Mana" },
	["Mysterious Vial"] = { key = "questInterlude 2Khari CrossingMolten Shrine", stat = "5% increased maximum Life" },
	["Gemcrust Skull"] = { key = "questInterlude 3Kriar VillageLythara", stat = "+40 to Spirit" },
}

function M.isReward(node)
	return node.isQuestReward == true
end

-- A usual reward's entry above, or nil for any other passive.
function M.usual(node)
	if not M.isReward(node) or node.isMultipleChoiceVariant then
		return nil
	end
	return M.USUAL[node.dn or node.name]
end

function M.anyAllocated(spec)
	for _, node in pairs(spec.allocNodes) do
		if M.isReward(node) then
			return true
		end
	end
	return false
end

-- Allocate the usual rewards (they are free: no points, no path). input: the Configuration tab's values;
-- a reward turned off there stays off. Returns how many were added.
function M.allocateUsual(spec, input)
	local added = 0
	for id, node in pairs(spec.nodes) do
		local reward = M.usual(node)
		if reward and not node.alloc and not (input and input[reward.key] == false) then
			node.alloc = true
			node.allocMode = 0
			spec.allocNodes[id] = node
			added = added + 1
		end
	end
	if added > 0 then
		spec:BuildAllDependsAndPaths()
	end
	return added
end

-- The custom modifiers' title for the rewards a loaded code is given without passives. It also marks the code
-- as seen to, so our own export of it isn't given them again. pob_import.py knows the title too.
M.BLOCK = "Campaign quest rewards (Exalt Engine)"

-- Give a loaded code that has no reward's passive the usual ones, less any its Configuration tab turned off.
-- A code keeps its own tree version, and the trees before 1_0 don't have the passives: there the rewards are
-- custom modifiers. Returns how many were given.
function M.giveLoaded(build)
	local configSet = build.configTab.configSets[build.configTab.activeConfigSetId]
	local blocks = configSet.customModsList or {}
	for _, block in ipairs(blocks) do
		if block.title == M.BLOCK then
			return 0
		end
	end
	if M.anyAllocated(build.spec) then
		return 0
	end
	local inTree = false
	for _, node in pairs(build.spec.nodes) do
		inTree = inTree or M.usual(node) ~= nil
	end
	local input, lines = build.configTab.input, {}
	if inTree then
		local added = M.allocateUsual(build.spec, input)
		if added > 0 then
			return added
		end
	else
		for _, reward in pairs(M.USUAL) do
			if input[reward.key] ~= false then
				lines[#lines + 1] = reward.stat
			end
		end
		table.sort(lines)
	end
	-- with every reward turned off the block is empty: only the mark, as a save drops the turned-off keys
	blocks[#blocks + 1] = { title = M.BLOCK, enabled = true, text = table.concat(lines, "\n") }
	configSet.customModsList = blocks
	build.configTab:BuildModList()
	return #lines
end

-- How many rewards with a choice an older code's Configuration tab has set (their options aren't carried over).
function M.chosenInConfig(input)
	local n = 0
	for key, value in pairs(input or {}) do
		if type(key) == "string" and (key:match("^questAct %d") or key:match("^questInterlude %d"))
				and type(value) == "string" and value ~= "None" then
			n = n + 1
		end
	end
	return n
end

return M
