-- Four buffs left out of Boss DPS: Freezing Mark's, Voltaic Mark's, Mana Tempest's and Mana Battery's.
--
-- Path of Building counts each one all the time once its gem is in the build. In the game the marks give their "gain damage
-- as extra Cold / Lightning" only once the marked enemy is Frozen / Electrocuted, which uses the mark up; and Mana Tempest
-- empowers spells only while you stand in it, draining mana faster the more you spend, which nothing here counts; Mana Battery is that storm for 8 seconds after
-- using a mana flask. How often a
-- build has them up in a boss fight isn't in the data, so they aren't counted, for any build; the result says so, with what
-- Boss DPS would be with each one up beside it. That figure never ranks.
--
-- The buffs are taken out of PoB's skill data, which every way of scoring a build reads (its own list, a pasted code, an
-- import, the optimizer's trials), so all of them change together. The marks' freeze and electrocute build-up stays.

local M = {}

M.BUFFS = {
	FreezingMarkPlayer = { stat = "freezing_mark_damage_buff_damage_%_to_gain_as_cold" },
	VoltaicMarkPlayer = { stat = "thaumaturgist_mark_damage_buff_damage_%_to_gain_as_lightning" },
	ManaTempestPlayer = { stat = "non_skill_base_all_damage_%_to_gain_as_lightning_with_spells_from_buff", baseMods = true },
	-- (Mana Battery. No item in PoB's data grants it yet)
	EternalManaTempestPlayer = { stat = "non_skill_base_all_damage_%_to_gain_as_lightning_with_spells_from_buff" },
}

local kept = {} -- skill id -> what PoB's data had: { set, map, baseMods }

local function givesStat(set, stat)
	for _, s in ipairs(set.stats or {}) do
		if s == stat then
			return true
		end
	end
	for _, s in ipairs(set.constantStats or {}) do
		if s[1] == stat then
			return true
		end
	end
	return false
end

-- Take them out of PoB's skill data (once). One whose stat PoB has renamed is left as it is, and describe() says so.
function M.install(skills)
	for id, buff in pairs(M.BUFFS) do
		local set = skills[id] and skills[id].statSets and skills[id].statSets[1]
		if set and not kept[id] and givesStat(set, buff.stat) then
			local map = set.statMap and set.statMap[buff.stat]
			if type(map) == "table" and next(map) ~= nil then
				kept[id] = { set = set, map = map, baseMods = buff.baseMods and set.baseMods or nil }
				M.count(id, false)
			end
		end
	end
end

-- Count one skill's buff again (for the figure beside Boss DPS), or leave it out.
function M.count(id, on)
	local k = kept[id]
	k.set.statMap[M.BUFFS[id].stat] = on and k.map or {}
	if k.baseMods then
		k.set.baseMods = on and k.baseMods or {}
	end
end

-- The build's own skills among them, by name: { id, name, counted = PoB may still count it }.
function M.describe(env)
	local found, seen = {}, {}
	for _, skill in ipairs(env and env.player and env.player.activeSkillList or {}) do
		local effect = skill.activeEffect and skill.activeEffect.grantedEffect
		if effect and M.BUFFS[effect.id] and not seen[effect.id] then
			seen[effect.id] = true
			found[#found + 1] = { id = effect.id, name = effect.name, counted = not kept[effect.id] or nil }
		end
	end
	table.sort(found, function(a, b)
		return a.name < b.name
	end)
	return #found > 0 and found or nil
end

return M
