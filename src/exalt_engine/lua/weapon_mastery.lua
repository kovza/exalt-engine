-- Master at Arms' Weapon Mastery passives: Manifold Master gives one free for each weapon set. Path of Building's
-- tree marks them free (isFreeAllocate) and only a weapon set's (isOnlyWeaponSet). Its point counter leaves them out
-- of the points spent, but still counts each as one of its weapon set's points: a set with all its points used then
-- reads as one over, and a tree with a mastery in every set as cheaper than it is.
local M = {}

-- Count a spec's points without its free passives (hooking it again does nothing).
function M.install(classes)
	local class = classes and classes.PassiveSpec
	if not class or class.exaltCountAllocNodes then
		return
	end
	class.exaltCountAllocNodes = class.CountAllocNodes
	class.CountAllocNodes = function(self)
		local used, asc, secondary, sockets, set1, set2, set3 = class.exaltCountAllocNodes(self)
		local sets = { set1, set2, set3 }
		for _, node in pairs(self.allocNodes) do
			if node.isFreeAllocate and sets[node.allocMode] then
				sets[node.allocMode] = sets[node.allocMode] - 1
			end
		end
		return used, asc, secondary, sockets, sets[1], sets[2], sets[3]
	end
end

-- The Weapon Mastery a weapon set already has, other than `node`, or nil.
function M.other(spec, node, set)
	for _, other in pairs(spec.allocNodes) do
		if other.isOnlyWeaponSet and other ~= node and other.allocMode == set then
			return other
		end
	end
end

-- Whether a passive the build asks for (an id or a name) is a Weapon Mastery.
function M.is(spec, ref)
	local node = spec.nodes[tonumber(ref)]
	if node then
		return node.isOnlyWeaponSet == true
	end
	return tostring(ref):lower():find("^weapon mastery: ") ~= nil
end

-- Whether the build has the passive that gives the masteries (Manifold Master).
function M.open(spec)
	for _, node in pairs(spec.nodes) do
		if node.isOnlyWeaponSet then
			for _, from in ipairs(node.linked or {}) do
				if from.alloc and not from.isOnlyWeaponSet then
					return true
				end
			end
		end
	end
	return false
end

-- What to say of the mastery of weapon set `set`: { name, uncounted = its lines Path of Building has no effect for }, or
-- { missing = true } when the build could have one for free and has none. nil when it can't have one.
function M.readout(spec, set)
	local mastery = M.other(spec, nil, set)
	if mastery then
		local uncounted = {}
		for i, line in ipairs(mastery.sd or {}) do
			local mod = mastery.mods and mastery.mods[i]
			if not mod or not mod.list or mod.extra then
				uncounted[#uncounted + 1] = line
			end
		end
		return { name = mastery.dn, uncounted = #uncounted > 0 and uncounted or nil }
	end
	return M.open(spec) and { missing = true } or nil
end

return M
