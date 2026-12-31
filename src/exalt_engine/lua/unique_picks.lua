-- Uniques that can have different lines: Morior Invictus has three of ten, a Byrnabas is the lightning or the cold one.
-- Path of Building calls each choice a variant, and shows a default one. Only what a piece really differs by: not the
-- older versions of a unique, jewels (imported with their own lines), flasks and charms (not counted) or a Mageblood
-- (driver.lua applyLegacies: it can have the same one twice).

local M = {}

local NOT_THESE = { Jewel = true, Flask = true, Charm = true }

local function older(name)
	return name == "Current" or name:match("^Pre ") ~= nil or name:match("^%d") ~= nil
end

local ALTERNATES = { "", "2", "3", "4", "5" }

-- What the item chooses: { { group = id or nil, count = how many of these it has, ids = { variant id } } }, or nil.
function M.choices(item)
	if NOT_THESE[item.type] or item.allowDuplicateVariants or not item.variantList then
		return nil
	end
	local out = {}
	if item:HasVariantGroups() then
		for group in pairs(item.variantGroups) do
			local ids = item:GetVariantGroupOptions(group, false)
			if #ids > 1 then
				out[#out + 1] = { group = group, count = 1, ids = ids }
			end
		end
		table.sort(out, function(a, b) return a.group < b.group end)
	else
		local ids, real, count = {}, 0, 1
		for id, name in ipairs(item.variantList) do
			ids[id] = id
			real = real + (older(name) and 0 or 1)
		end
		for _, alternate in ipairs(ALTERNATES) do
			count = count + (item["hasAltVariant" .. alternate] and 1 or 0)
		end
		if real > 1 then
			out[1] = { count = count, ids = ids }
		end
	end
	return #out > 0 and out or nil
end

-- The variants it has now, in the order of M.choices.
local function chosen(item, choices)
	local out = {}
	for _, choice in ipairs(choices) do
		if choice.group then
			out[#out + 1] = item.variantGroupSelections[choice.group]
		else
			out[#out + 1] = item.variant
			for _, alternate in ipairs(ALTERNATES) do
				if item["hasAltVariant" .. alternate] then
					out[#out + 1] = item["variantAlt" .. alternate]
				end
			end
		end
	end
	return out
end

-- Their names, or nil when the item has nothing to choose.
function M.names(item)
	local choices = M.choices(item)
	local out = choices and {}
	for i, id in ipairs(choices and chosen(item, choices) or {}) do
		out[i] = item.variantList[id]
	end
	return out
end

-- Can one piece have these? Not the same line in two versions ("Life" and "Life (Pre 0.4.0)"), and of several choices with
-- versions of their own among them (Morior Invictus: "Current") one is the version.
local function together(item, choice, names)
	local seen, lines, has = {}, 0, false
	for _, id in ipairs(choice.ids) do
		has = has or older(item.variantList[id])
	end
	for _, name in ipairs(names) do
		local kind = older(name) and "" or name:gsub(" %(Pre [^)]*%)$", "")
		if name ~= "None" then
			if seen[kind] then
				return false
			end
			seen[kind] = true
			lines = lines + (kind == "" and 0 or 1)
		end
	end
	return choice.count == 1 or not has or lines < choice.count
end

-- Choose by name, in the order of M.choices: all of them or nothing (false). "None" is a line the piece doesn't have or that
-- can't be told: it counts nothing. Path of Building always has something chosen, so there one it already has is chosen again
-- (it counts once), or the group's lines are switched off.
function M.set(item, names)
	local choices = M.choices(item)
	local n, used, set, off, any = 0, {}, {}, {}, false
	for _, choice in ipairs(choices or {}) do
		local first
		local mine = {}
		for k = 1, choice.count do
			mine[k] = tostring(names[n + k])
		end
		if not together(item, choice, mine) then
			return false
		end
		for k = n + 1, n + choice.count do
			for _, id in ipairs(choice.ids) do
				if item.variantList[id] == names[k] and not used[id] then
					set[k], used[id] = id, names[k] ~= "None"
					first, any = first or id, true
					break
				end
			end
			if not set[k] and names[k] ~= "None" then
				return false
			end
		end
		for k = n + 1, n + choice.count do
			if not set[k] and choice.group then
				off[choice.group] = true
			elseif not set[k] and first then
				set[k] = first
			elseif not set[k] then
				return false
			end
		end
		n = n + choice.count
	end
	if not any or n ~= #names then
		return false
	end
	n = 0
	for _, choice in ipairs(choices) do
		n = n + 1
		if choice.group then
			for _, id in ipairs(off[choice.group] and choice.ids or {}) do
				if not used[id] then -- (one no other group has)
					set[n], used[id] = id, true
					break
				end
			end
			item.variantGroupSelections[choice.group] = set[n]
		else
			item.variant = set[n]
			for _, alternate in ipairs(ALTERNATES) do
				if item["hasAltVariant" .. alternate] then
					n = n + 1
					item["variantAlt" .. alternate] = set[n]
				end
			end
		end
	end
	for _, modLine in ipairs(M.lines(item)) do
		for group in pairs(modLine.variantGroupList or {}) do
			if off[group] and modLine.variantList[item.variantGroupSelections[group]] then
				modLine.disabled = true
			end
		end
	end
	item:BuildAndParseRaw()
	return true
end

-- The lines it has by choice.
function M.lines(item)
	local out = {}
	for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {} }) do
		for _, modLine in ipairs(list) do
			if modLine.variantList and not modLine.disabled and modLine.line and item:CheckModLineVariant(modLine) then
				out[#out + 1] = modLine
			end
		end
	end
	return out
end

-- For the data export: { { count, default = { names }, from = { { name, lines = { text }, desecrated } } } }. `join` makes
-- the texts of a list of lines, a wrapped one as one.
function M.export(item, join)
	local choices = M.choices(item)
	if not choices then
		return nil
	end
	local names, n, out = M.names(item), 0, {}
	for i, choice in ipairs(choices) do
		out[i] = { count = choice.count, default = {}, from = {} }
		for k = 1, choice.count do
			n = n + 1
			out[i].default[k] = names[n]
		end
		for k, id in ipairs(choice.ids) do
			local its, desecrated = {}, false
			for _, list in ipairs({ item.implicitModLines or {}, item.explicitModLines or {} }) do
				local mine = {}
				for _, modLine in ipairs(list) do
					local groups, versions = modLine.variantGroupList, modLine.versionList
					if modLine.variantList and modLine.variantList[id] and modLine.line
						and (not versions or versions[item.selectedVersion])
						and (not groups or choice.group and groups[choice.group]) then
						mine[#mine + 1] = modLine
						desecrated = desecrated or modLine.desecrated == true
					end
				end
				for _, text in ipairs(join(mine)) do
					its[#its + 1] = text
				end
			end
			out[i].from[k] = { name = item.variantList[id], lines = its, desecrated = desecrated or nil }
		end
	end
	return out
end

return M
