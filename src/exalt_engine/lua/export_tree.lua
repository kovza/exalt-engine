-- Export the latest passive tree from PoB to a compact JSON file for the viewer.
-- Usage: scripts/pob-lua.sh src/exalt_engine/lua/export_tree.lua <out.json>
--
-- Schema (see docs/DATA.md):
-- {
--   treeVersion, bounds = {minX, minY, maxX, maxY},
--   classes = [ {id, name, startNode, ascendancies = [ {id, name, startNode} ]} ],
--   nodes = { ["<id>"] = { n = name, t = type, x, y, s = {stat lines}, a = ascendancy?, attr = true?,
--                          q = true? (a campaign quest reward: free, not a passive point),
--                          o = { {e = effect id, n = option name, s = {stat lines}} }? (a choice passive) } },
--   edges = [ [a, b] | [a, b, cx, cy, r] ]   -- 5 entries = arc on a group orbit (centre cx,cy radius r)
-- }
-- Taken before pob_boot sandboxes io.open (PoB code itself may not write files).
local writeOpen = io.open
local boot = require("pob_boot")
local choices = require("choices")
local questRewards = require("quest_rewards")
local outPath = assert(boot.args[1], "usage: export_tree.lua <out.json>")

local tree = build.spec.tree

local function round1(v)
	return math.floor(v * 10 + 0.5) / 10
end

local nodes = {}
local ids = {}
for id, node in pairs(tree.nodes) do
	if node.type ~= "OnlyImage" and node.x and node.y then
		local stats = {}
		for _, line in ipairs(node.sd or {}) do
			stats[#stats + 1] = line
		end
		-- a choice passive's options: { e = effect id (a build's VariantOverride), n = name, s = stat lines }
		local options
		if node.isMultipleChoiceVariant and not node.isAttribute then
			options = {}
			for _, option in ipairs(node.options or {}) do
				options[#options + 1] = { e = option.effectId, n = choices.optionName(node, option), s = option.stats or {} }
			end
		end
		nodes[tostring(id)] = {
			n = node.dn or node.name,
			t = node.type,
			x = round1(node.x),
			y = round1(node.y),
			s = stats,
			a = node.ascendancyName,
			attr = node.isAttribute or nil,
			o = options,
			q = questRewards.isReward(node) or nil,
		}
		ids[#ids + 1] = id
	end
end

local edges = {}
local seen = {}
local scale = tree.scaleImage or 1

-- Mirrors PassiveTreeClass:BuildConnector: a connection with a non-zero `orbit` is an arc of that
-- orbit's radius whose centre sits beside the chord; nodes on the same orbit of the same group
-- arc around the group centre; anything else is a straight line.
local function makeEdge(node, other, orbit)
	local a, b = math.min(node.id, other.id), math.max(node.id, other.id)
	if orbit and orbit ~= 0 and tree.orbitRadii[math.abs(orbit) + 1] then
		local r = tree.orbitRadii[math.abs(orbit) + 1] * scale
		local dx, dy = other.x - node.x, other.y - node.y
		local dist = math.sqrt(dx * dx + dy * dy)
		if dist > 0 and dist < r * 2 then
			local perp = math.sqrt(r * r - dist * dist / 4) * (orbit > 0 and 1 or -1)
			local cx = node.x + dx / 2 + perp * (dy / dist)
			local cy = node.y + dy / 2 - perp * (dx / dist)
			return { a, b, round1(cx), round1(cy), round1(r) }
		end
		return { a, b }
	end
	if node.group and node.group == other.group and node.o == other.o and node.o and node.o > 0 then
		local r = tree.orbitRadii[node.o + 1]
		if r then
			return { a, b, round1(node.group.x), round1(node.group.y), round1(r * scale) }
		end
	end
	return { a, b }
end

local function addEdge(node, other, orbit)
	if not other or not nodes[tostring(other.id)] then
		return
	end
	-- skip the invisible links between a class start and its ascendancy start
	if node.ascendancyName ~= other.ascendancyName then
		return
	end
	local key = math.min(node.id, other.id) .. ":" .. math.max(node.id, other.id)
	if seen[key] then
		return
	end
	seen[key] = true
	edges[#edges + 1] = makeEdge(node, other, orbit)
end

-- Explicit connections first (they carry the orbit), then any remaining links.
for _, id in ipairs(ids) do
	local node = tree.nodes[id]
	for _, conn in ipairs(node.connections or {}) do
		addEdge(node, tree.nodes[conn.id], conn.orbit)
	end
end
for _, id in ipairs(ids) do
	local node = tree.nodes[id]
	for _, otherId in ipairs(node.linkedId or {}) do
		addEdge(node, tree.nodes[otherId], 0)
	end
end
table.sort(edges, function(p, q)
	return p[1] < q[1] or (p[1] == q[1] and p[2] < q[2])
end)

local classes = {}
for classId, class in pairs(tree.classes) do
	local asc = {}
	for ascId, ascClass in pairs(class.classes or {}) do
		if ascId ~= 0 then
			asc[#asc + 1] = { id = ascId, name = ascClass.name, startNode = ascClass.startNodeId }
		end
	end
	table.sort(asc, function(p, q)
		return p.id < q.id
	end)
	classes[#classes + 1] = { id = classId, name = class.name, startNode = class.startNodeId, ascendancies = asc }
end
table.sort(classes, function(p, q)
	return p.id < q.id
end)

local out = {
	treeVersion = build.spec.treeVersion,
	bounds = { minX = round1(tree.min_x), minY = round1(tree.min_y), maxX = round1(tree.max_x), maxY = round1(tree.max_y) },
	classes = classes,
	nodes = nodes,
	edges = edges,
}
local f = assert(writeOpen(outPath, "w"))
f:write(boot.json.encode(out))
f:close()
boot.emit({ ok = true, nodes = #ids, edges = #edges, path = outPath })
