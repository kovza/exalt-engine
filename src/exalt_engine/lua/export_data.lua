-- Export searchable game data (gems, passives, uniques) from PoB to compact JSON.
-- Usage: scripts/pob-lua.sh src/exalt_engine/lua/export_data.lua <outDir> [pobCommit]
--
-- Writes <outDir>/{classes,skills,supports,passives,uniques,meta}.json; see docs/DATA.md.
-- Object keys are emitted sorted (dkjson default) and lists are sorted by name,
-- so regenerating from the same PoB commit gives a stable diff (except meta.generated).
-- Taken before pob_boot sandboxes io.open (PoB code itself may not write files).
local writeOpen = io.open
local boot = require("pob_boot")
local choices = require("choices")
local questRewards = require("quest_rewards")
local uniquePicks = require("unique_picks")
local outDir = assert(boot.args[1], "usage: export_data.lua <outDir> [pobCommit] [pobVersion]")
local pobCommit = boot.args[2] or "unknown"
local pobVersion = boot.args[3] -- PoB's own version number (manifest.xml), e.g. "0.26.0"
outDir = outDir:gsub("/+$", "")

-- Strip PoB colour codes and collapse whitespace (stat descriptions can wrap with "\n").
local function clean(s)
	s = s:gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", "")
	s = s:gsub("%s+", " ")
	return (s:gsub("^ ", ""):gsub(" $", ""))
end

local function byName(a, b)
	if a.name ~= b.name then
		return a.name < b.name
	end
	return (a.id or a.gemId or a.base or "") < (b.id or b.gemId or b.base or "")
end

local function writeJson(name, obj)
	local path = outDir .. "/" .. name
	local f = assert(writeOpen(path, "w"))
	f:write(boot.json.encode(obj), "\n")
	f:close()
end

------------------------------------------------------------------------------
-- Gems
------------------------------------------------------------------------------

local colorNames = { [1] = "str", [2] = "dex", [3] = "int" }
-- Tags that only restate the gem colour or which file the gem is in.
local skipTags = { strength = true, dexterity = true, intelligence = true, grants_active_skill = true, support = true }
local MAX_STAT_LINES = 40

local function splitDescription(desc)
	local parts = {}
	for piece in (desc .. "\n"):gmatch("([^\n]*)\n") do
		piece = clean(piece)
		if piece ~= "" then
			if #parts > 0 and piece:match("^%l") then
				parts[#parts] = parts[#parts] .. " " .. piece
			else
				parts[#parts + 1] = piece
			end
		end
	end
	return parts
end

-- Readable stat lines for one granted effect at a given gem level, as PoB's gem tooltip shows them.
local function effectStatLines(grantedEffect, level, out, prefix)
	for index, statSet in ipairs(grantedEffect.statSets or {}) do
		local ok, stats = pcall(calcLib.buildSkillInstanceStats, { level = level, quality = 0 }, grantedEffect, statSet)
		if ok and stats then
			local okDesc, lines = pcall(data.describeStats, stats, statSet.statDescriptionScope)
			if okDesc and lines then
				local label = prefix
				if index > 1 and statSet.label and statSet.label ~= "" and statSet.label ~= grantedEffect.name then
					label = statSet.label
				end
				for _, desc in ipairs(lines) do
					-- One description can hold several stats separated by "\n"; a "\n" before a
					-- lower-case word is just a wrapped line.
					for _, line in ipairs(splitDescription(desc)) do
						if #out >= MAX_STAT_LINES then
							return
						end
						out[#out + 1] = label and (label .. ": " .. line) or line
					end
				end
			end
		end
	end
end

local function gemStatLines(gem)
	local out = {}
	local level = gem.naturalMaxLevel or 1
	effectStatLines(gem.grantedEffect, level, out, nil)
	for _, extra in ipairs(gem.additionalGrantedEffects or {}) do
		if extra and extra.statSets then
			local name = extra.name ~= "" and extra.name or nil
			effectStatLines(extra, level, out, not extra.support and name or nil)
		end
	end
	return out
end

-- Which gems a player can socket. PoB's own gem picker (Classes/GemSelectControl.lua)
-- hides skills granted by items or the passive tree and (by default) legacy gems.
-- Non-support entries with no attribute requirement are skills granted by unique items,
-- ascendancy nodes, runes or weapons (Parry, default weapon attacks, ...), never
-- standalone gems, so they are excluded too.
local function isSocketable(gem)
	local ge = gem.grantedEffect
	if not ge or ge.fromItem or ge.fromTree or ge.legacy or ge.hidden then
		return false
	end
	-- Template placeholders such as "Soul Crystal: {0}" are not real gems.
	if (gem.name or ""):find("[{}]") then
		return false
	end
	if ge.support then
		return true
	end
	return (gem.reqStr or 0) + (gem.reqDex or 0) + (gem.reqInt or 0) > 0
end

-- How many active skills one gem gives, when it's more than one (Ancestral Cry): Path of Building's "main active skill"
-- of a group counts skills, not gems, and the importer has to tell which gem it means.
local function activeSkills(gem)
	local n = 0
	for _, effect in ipairs(gem.grantedEffectList or {}) do
		n = n + (effect.support and 0 or 1)
	end
	return n > 1 and n or nil
end

local skills, supports = {}, {}
local seenGemName = { skills = {}, supports = {} }
local gemIds = {}
for gemId in pairs(data.gems) do
	gemIds[#gemIds + 1] = gemId
end
table.sort(gemIds)
for _, gemId in ipairs(gemIds) do
	local gem = data.gems[gemId]
	if isSocketable(gem) then
		local ge = gem.grantedEffect
		local kind = ge.support and "supports" or "skills"
		if not seenGemName[kind][gem.name] then
			seenGemName[kind][gem.name] = true
			local tags = {}
			for tag, on in pairs(gem.tags or {}) do
				if on and not skipTags[tag] then
					tags[#tags + 1] = tag
				end
			end
			table.sort(tags)
			local reqLevel = 1
			if ge.levels and ge.levels[1] and ge.levels[1].levelRequirement then
				reqLevel = math.max(1, ge.levels[1].levelRequirement)
			end
			local entry = {
				name = gem.name,
				gemId = gemId,
				skillId = gem.grantedEffectId,
				tags = tags,
				color = colorNames[ge.color] or "none",
				reqLevel = reqLevel,
				description = ge.description and clean(ge.description) or "",
				stats = gemStatLines(gem),
				weaponReq = gem.weaponRequirements,
			}
			if kind == "skills" then
				entry.activeSkills = activeSkills(gem)
			end
			if kind == "supports" then
				supports[#supports + 1] = entry
			else
				skills[#skills + 1] = entry
			end
		end
	end
end
table.sort(skills, byName)
table.sort(supports, byName)

------------------------------------------------------------------------------
-- Passives: notables, keystones and all ascendancy nodes (except the start nodes)
------------------------------------------------------------------------------

local tree = build.spec.tree
local ascToClass = {}
for _, class in pairs(tree.classes) do
	for ascId, asc in pairs(class.classes or {}) do
		if ascId ~= 0 then
			ascToClass[asc.name] = class.name
		end
	end
end

local passives = {}
for id, node in pairs(tree.nodes) do
	local asc = node.ascendancyName
	local wanted
	if asc then
		wanted = node.type ~= "AscendClassStart" and node.type ~= "OnlyImage"
	else
		-- Unlinked notables/keystones cannot be allocated on the tree (jewel-only nodes).
		wanted = (node.type == "Notable" or node.type == "Keystone") and #(node.linkedId or {}) > 0
	end
	if wanted then
		local stats = {}
		for _, line in ipairs(node.sd or {}) do
			stats[#stats + 1] = clean(line)
		end
		-- A choice passive (one passive, options to pick from): its options, each asked for as
		-- "<passive>: <option>" (or the option's name alone).
		local options
		if node.isMultipleChoiceVariant and not node.isAttribute then
			options = {}
			for _, option in ipairs(node.options or {}) do
				local optionStats = {}
				for _, line in ipairs(option.stats or {}) do
					optionStats[#optionStats + 1] = clean(line)
				end
				options[#options + 1] = {
					name = choices.optionName(node, option),
					effect_id = option.effectId,
					ask_as = (node.dn or node.name) .. ": " .. choices.optionName(node, option),
					stats = optionStats,
				}
			end
		end
		passives[#passives + 1] = {
			id = id,
			name = node.dn or node.name,
			type = node.type,
			ascendancy = asc,
			class = asc and ascToClass[asc] or nil,
			stats = stats,
			options = options,
		}
	end
end
table.sort(passives, byName)

------------------------------------------------------------------------------
-- Uniques: the default (current) variant of each unique, as PoB shows it
------------------------------------------------------------------------------

local function joinLines(lines)
	local out = {}
	for _, modLine in ipairs(lines) do
		local text = clean(modLine.line)
		if text ~= "" then
			-- Wrapped mods continue on a line starting with a lower-case letter.
			if #out > 0 and modLine.extra and text:match("^%l") then
				out[#out] = out[#out] .. " " .. text
			else
				out[#out + 1] = text
			end
		end
	end
	return out
end

local function modLines(item, lines)
	local its = {}
	for _, modLine in ipairs(lines or {}) do
		if item:CheckModLineVariant(modLine) and modLine.line then
			its[#its + 1] = modLine
		end
	end
	return joinLines(its)
end

local uniques = {}
for _, item in pairs(main.uniqueDB.list) do
	uniques[#uniques + 1] = {
		name = item.title,
		base = item.baseName,
		itemType = item.type,
		reqLevel = item.requirements and item.requirements.level or 1,
		implicits = modLines(item, item.implicitModLines),
		mods = modLines(item, item.explicitModLines),
		-- Mageblood: the Legacies its four can be, the same one more than once too (its mods show the default four)
		legacies = item.title == "Mageblood" and item.allowDuplicateVariants and item.variantList or nil,
		-- one that can have different lines: what each choice is from (its mods show the default)
		picks = uniquePicks.export(item, joinLines),
	}
end
table.sort(uniques, byName)

------------------------------------------------------------------------------
-- Weapon and off-hand bases: what a rare weapon can be built on (rare items name a base).
-- Bases that can't drop (hidden or not_for_sale: unique-only and quest bases) are left out, and so are
-- bases a rare can't name: a name always means the first base PoB lists under it (data.getItemBase).
------------------------------------------------------------------------------

local OFF_HANDS = { Focus = true, Quiver = true } -- shields go by their tag: PoB has a type for each kind
local SPELL_WEAPONS = { Wand = true, Sceptre = true, Staff = true } -- no attack stats, still weapons
local DAMAGE_TYPES = { "Physical", "Fire", "Cold", "Lightning", "Chaos" }

local function round2(x)
	return x and math.floor(x * 100 + 0.5) / 100 or nil
end

local bases = {}
for _, base in pairs(data.itemBases) do
	local tags = base.tags or {}
	if (base.weapon or tags.shield or OFF_HANDS[base.type] or SPELL_WEAPONS[base.type]) and not tags.not_for_sale
		and not base.hidden and data.getItemBase(base.name) == base then
		local entry = {
			name = base.name,
			itemType = base.type,
			subType = base.subType,
			hands = (tags.twohand or tags.two_hand_weapon) and 2 or 1,
			reqLevel = base.req and base.req.level or 1,
			reqStr = base.req and base.req.str or nil,
			reqDex = base.req and base.req.dex or nil,
			reqInt = base.req and base.req.int or nil,
			implicit = base.implicit and clean(base.implicit) or nil,
		}
		local w = base.weapon
		if w then
			local damage = {}
			for _, kind in ipairs(DAMAGE_TYPES) do
				if w[kind .. "Min"] and w[kind .. "Max"] then
					damage[kind:lower()] = { w[kind .. "Min"], w[kind .. "Max"] }
				end
			end
			entry.damage = damage
			entry.critChance = round2(w.CritChanceBase)
			entry.attacksPerSecond = round2(w.AttackRateBase)
			entry.reloadTime = round2(w.ReloadTimeBase)
		end
		if base.armour and base.armour.BlockChance then
			entry.block = base.armour.BlockChance
		end
		bases[#bases + 1] = entry
	end
end
table.sort(bases, function(a, b)
	if a.itemType ~= b.itemType then
		return a.itemType < b.itemType
	end
	if a.reqLevel ~= b.reqLevel then
		return a.reqLevel < b.reqLevel
	end
	return a.name < b.name
end)

------------------------------------------------------------------------------

-- Classes and ascendancies (for prompt completion and the viewer's picker),
-- exactly as the driver's "classes" op lists them.
local classes = {}
local ascendancyCount = 0
for _, class in pairs(build.spec.tree.classes) do
	local asc = {}
	for ascId, ascClass in pairs(class.classes or {}) do
		if ascId ~= 0 then
			asc[#asc + 1] = ascClass.name
			ascendancyCount = ascendancyCount + 1
		end
	end
	table.sort(asc)
	classes[#classes + 1] = { class = class.name, ascendancies = asc }
end
table.sort(classes, function(a, b)
	return a.class < b.class
end)

writeJson("classes.json", classes)
writeJson("skills.json", skills)
writeJson("supports.json", supports)
writeJson("passives.json", passives)
writeJson("uniques.json", uniques)
writeJson("bases.json", bases)
local counts = { skills = #skills, supports = #supports, passives = #passives, uniques = #uniques,
	bases = #bases, classes = #classes, ascendancies = ascendancyCount }
-- The quest rewards' passives (free, beside the tree): the importer leaves them to the driver, which gives
-- every build the usual ones (quest_rewards.lua). None on a Path of Building older than 0.27.0.
local questNodes = {}
for id, node in pairs(build.spec.tree.nodes) do
	if questRewards.isReward(node) then
		questNodes[#questNodes + 1] = { id = id, name = node.dn or node.name,
			usual = questRewards.usual(node) ~= nil }
	end
end
table.sort(questNodes, function(a, b)
	return a.id < b.id
end)
writeJson("meta.json", {
	pobCommit = pobCommit,
	pobVersion = pobVersion,
	treeVersion = build.spec.treeVersion,
	generated = os.date("!%Y-%m-%d"),
	counts = counts,
	questNodes = #questNodes > 0 and questNodes or nil,
})
boot.emit({ ok = true, counts = counts, path = outDir })
