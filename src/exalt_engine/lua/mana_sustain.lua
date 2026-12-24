-- Whether the main skill's mana cost (or the life or energy shield it costs instead) can be paid use after use
-- in a boss fight.
--
-- Path of Building gives the cost a second (ManaPerSecondCost), regeneration (ManaRegenRecovery) and leech
-- with mana on hit (ManaLeechGainRate). It counts a flask only while the flask is running, which says nothing
-- about how often it can run. This module adds one mana flask as a steady rate: the mana one use gives, times
-- the uses a second its charges allow (charges gained a second / charges a use). Charges from kills aren't
-- counted (a boss fight has few), and no fight length is assumed, so a full flask at the start of a fight is
-- reported beside the number but not counted in it.
--
-- The flask counted is the build's own mana flask (Flask 2), or else a default one: a normal Mana Flask, the
-- best base the character's level allows, at 20% quality (cheap to get), as every character carries one. A
-- Flask 2 that isn't unique counts as a normal flask of its base at 20% quality, like the default: nothing
-- checks its mods against what can roll, and a build can't give its items quality, so every build gets the same
-- flask rules (a unique's mods are the game's own).
--
-- It hooks PoB's calcs.perform once and puts the result in the output table as ExaltManaSustain, so the
-- optimizer (which reads PoB's what-if output) and the scored build see the same numbers.

local M = {}

M.TOLERANCE = 0.05 -- mana a second: a shortfall this small is float noise
M.DEFAULT_QUALITY = 20

local function finite(v)
	return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge and v or nil
end

local defaultFlasks = {}

-- The default flask for a character level: a normal Mana Flask on the best base it can use, as a PoB item.
function M.defaultFlask(level)
	level = math.max(1, math.floor(tonumber(level) or 1))
	if defaultFlasks[level] ~= nil then
		return defaultFlasks[level] or nil
	end
	local best
	local ids = {}
	for id in pairs(data.itemBases) do
		ids[#ids + 1] = id
	end
	table.sort(ids)
	for _, id in ipairs(ids) do
		local base = data.itemBases[id]
		if base.type == "Flask" and base.subType == "Mana" and not base.hidden and base.flask and finite(base.flask.mana)
			and (base.req and base.req.level or 1) <= level and data.getItemBase(base.name) == base then
			local lvl, bestLvl = base.req and base.req.level or 1, best and (best.req and best.req.level or 1)
			if not best or lvl > bestLvl or (lvl == bestLvl and base.flask.mana > best.flask.mana) then
				best = base
			end
		end
	end
	local item
	if best then
		item = new("Item"):Item(string.format("Rarity: NORMAL\n%s\nQuality: %d", best.name, M.DEFAULT_QUALITY))
		item:BuildModList()
		if not (item.base and item.flaskData and finite(item.flaskData.manaTotal)) then
			item = nil
		end
	end
	defaultFlasks[level] = item or false
	return item
end

local normalFlasks = {}

-- A normal flask item of a base, at a quality (cached).
local function normalFlask(baseName, quality)
	local key = baseName .. "\0" .. quality
	if normalFlasks[key] == nil then
		local item = new("Item"):Item(string.format("Rarity: NORMAL\n%s\nQuality: %d", baseName, quality))
		item:BuildModList()
		normalFlasks[key] = (item.base and item.base.flask and item.base.flask.mana and item.flaskData
			and finite(item.flaskData.manaTotal)) and item or false
	end
	return normalFlasks[key] or nil
end

-- The build's own mana flask, if Flask 2 holds one, and whether mods of its were left out (not unique).
local function ownFlask(build)
	local items = build and build.itemsTab
	local slot = items and items.slots and items.slots["Flask 2"]
	local id = slot and slot.selItemId
	local item = id and id ~= 0 and items.items[id]
	if not (item and item.base and item.base.flask and item.base.flask.mana and item.flaskData
		and finite(item.flaskData.manaTotal)) then
		return nil
	end
	if item.rarity ~= "UNIQUE" and item.rarity ~= "RELIC" then
		local plain = item.baseName and normalFlask(item.baseName, M.DEFAULT_QUALITY)
		return plain, plain and (#(item.explicitModLines or {}) + #(item.implicitModLines or {}) > 0)
	end
	return item, false
end

-- Path of Building already counts a mana flask in regeneration, as if it ran nonstop, while one is switched
-- on and its effect isn't removed when mana is full: counted again here, it would count twice.
local function flaskInRegen(env)
	local modDB = env.player.modDB
	for item in pairs(env.flasks or {}) do
		local fd = type(item) == "table" and item.flaskData
		if fd and item.base and item.base.flask and item.base.flask.mana
			and (fd.manaEffectNotRemoved or modDB:Flag(nil, "ManaFlaskEffectNotRemoved")) then
			return true
		end
	end
	return false
end

-- What one mana flask gives a second, with this build's modifiers.
local function flaskIncome(env, build)
	local modDB = env.player.modDB
	local item, stripped = ownFlask(build)
	local default = false
	if not item then
		item, default = M.defaultFlask(build and build.characterLevel), true
	end
	if not item then
		return nil
	end
	local fd = item.flaskData
	local durInc = modDB:Sum("INC", nil, "FlaskDuration")
	local recovery = (1 + modDB:Sum("INC", nil, "FlaskManaRecovery") / 100) * modDB:More(nil, "FlaskManaRecovery")
	local perUse = ((fd.manaGradual or 0) * (1 + durInc / 100) + (fd.manaInstant or 0)) * recovery
	local duration = (fd.duration or 1) * (1 + durInc / 100) / (1 + modDB:Sum("INC", nil, "FlaskRecoveryRate") / 100)
		/ (1 + modDB:Sum("INC", nil, "FlaskManaRecoveryRate") / 100)
	local used = math.max(1, (fd.chargesUsed or 10)
		* (1 + modDB:Sum("INC", nil, "FlaskChargesUsed", "ManaFlaskChargesUsed") / 100))
	-- PoB's own sum (its calc breakdown's ManaFlaskChargeGen), plus the flask's own charges a second
	-- ("increased flask charges gained" isn't applied, as PoB doesn't: if anything, the flask is undercounted)
	local gain = modDB:Sum("BASE", nil, "FlaskChargesGenerated") + modDB:Sum("BASE", nil, "ManaFlaskChargesGenerated")
		+ (fd.gainBase or 0)
	local applies = not modDB:Flag(nil, "FlasksDoNotApplyToPlayer") and not modDB:Flag(nil, "ManaFlaskDoesNotApply")
	local perSecond = 0
	local inRegen = applies and flaskInRegen(env)
	if applies and not inRegen and perUse > 0 and gain > 0 then
		-- it can't give more than it does running back to back
		perSecond = math.min(perUse * gain / used, duration > 0 and perUse / duration or perUse)
	end
	return {
		name = item.baseName or item.name,
		default = default or nil,
		-- the build's flask, counted without its mods (not when PoB already counts it, as it is, in regeneration)
		stripped = (stripped and not inRegen) or nil,
		in_regen = inRegen or nil, -- already in regeneration (PoB counts a switched-on one as running nonstop)
		perUse = perUse,
		chargesPerUse = used,
		chargesPerSecond = gain,
		perSecond = finite(perSecond) or 0,
		-- a full flask, beside the number (not counted: it runs out)
		full = applies and math.floor((fd.chargesMax or 0) / used) * perUse or 0,
		blocked = not applies or nil, -- the build's flasks don't work for it
	}
end

-- Leech (with gain on hit, which PoB's leech gain already includes) a second for a resource ("Mana", "Life",
-- "EnergyShield"). For a skill shown per use PoB gives the gain per hit, and the use rate makes it per second.
local function leechPerSecond(output, resource, rate)
	local leech = finite(output[resource .. "LeechGainRate"]) or 0
	if leech == 0 and rate then
		leech = (finite(output[resource .. "LeechGainPerHit"]) or 0) * rate
	end
	return leech
end

-- How long the main skill's totem lasts, in seconds, or nil when nothing says. A totem gem that holds another
-- skill (Ancestral Warrior Totem) keeps its duration on its own gem: PoB doesn't carry it over to the skill it
-- holds, whose TotemDuration is then 0, so it's read from that gem.
local function totemDuration(env, output)
	local own = finite(output.TotemDuration)
	if own and own > 0 then
		return own
	end
	local skill = env.player.mainSkill
	for _, effect in ipairs(skill.effectList or {}) do
		local holder = effect.gemData and effect.gemData.grantedEffect
		for _, set in ipairs(holder and holder.statSets or {}) do
			for _, stat in ipairs(set.constantStats or {}) do
				if stat[1] == "base_totem_duration" and finite(stat[2]) and stat[2] > 0 then
					local mods, cfg = skill.skillModList, skill.skillCfg
					local inc = mods and mods:Sum("INC", cfg, "TotemDuration") or 0
					local more = mods and mods:More(cfg, "TotemDuration") or 1
					local seconds = stat[2] / 1000 * (1 + inc / 100) * more
					return seconds > 0 and seconds or nil
				end
			end
		end
	end
	return nil
end

-- PoB charges a totem skill's cost as if a new totem were placed nonstop. A totem stays and fights until its
-- time is up, so only replacing it costs anything: this is the share of PoB's cost a second that's really paid
-- (1 for any other skill, and when nothing says how long the totem lasts). PoB's hit damage is one totem's,
-- whatever the limit, so one totem's upkeep is counted beside it. (Its bleeding, poison and ignite can count
-- stacks from every totem allowed: the mana of the others isn't counted then.)
local function totemShare(env, output)
	local skill = env.player.mainSkill
	local placed = finite(output.TotemPlacementSpeed) -- (PoB works it out for totem skills only)
	if not (skill and placed and placed > 0) then
		return 1
	end
	local seconds = totemDuration(env, output)
	if not seconds then
		return 1
	end
	-- (PoB divides the cost a second by how often a placement repeats, so that's put back)
	return math.min(1, (finite(output.Repeats) or 1) / seconds / placed)
end

-- Skills whose text says "Modifiers to cast speed also affect this skill's cost" (the stat
-- cast_speed_modifiers_apply_to_over_time_cost, which PoB shows but doesn't count), by granted effect id. Only
-- those whose number needs it: without it cast speed would look free.
M.CAST_SPEED_COST = { FlameblastPlayer = true }

-- What PoB's cost a second is multiplied by for them: the skill's cast speed modifiers, rounded as PoB does.
-- (Action speed isn't a cast speed modifier.)
local function castSpeedCost(env)
	local skill = env.player.mainSkill
	local effect = skill and skill.activeEffect and skill.activeEffect.grantedEffect
	if not (effect and M.CAST_SPEED_COST[effect.id] and skill.skillModList) then
		return 1
	end
	local mods, cfg = skill.skillModList, skill.skillCfg
	return math.max(0, round((1 + mods:Sum("INC", cfg, "Speed") / 100) * mods:More(cfg, "Speed"), 2))
end

-- The share of the time a full-channel skill is channelling: its cost is per second of channelling, and the
-- release after it isn't that. (That the release costs nothing is our assumption: no source says.)
local function channelShare(output)
	local full = type(output.ExaltPerUse) == "table" and output.ExaltPerUse.fullChannel
	local time, release = full and finite(full.channelTime), full and finite(full.release)
	return time and release and time > 0 and time / (time + release) or 1
end

-- The sustain check for an environment PoB has just calculated, or nil when the main skill costs nothing a
-- second. Mana is the check; a cost the skill pays in life instead (Lifetap) is checked the same way against
-- life regeneration and leech, so moving the cost can't hide it. With Eldritch Battery PoB moves the mana cost
-- to energy shield, which pays first, and mana once it runs out: that cost is checked against both pools'
-- regeneration and leech, and the mana flask (energy shield recharge isn't counted: being hit stops it).
-- deficit is the whole shortfall, each check counted only past the tolerance (as server.py's verdict does);
-- manaDeficit the mana check's part of it.
function M.compute(env)
	local output = env and env.player and env.player.output
	if not output then
		return nil
	end
	local ok, share = pcall(totemShare, env, output)
	share = ok and share or 1
	local speedOk, speedCost = pcall(castSpeedCost, env)
	speedCost = speedOk and finite(speedCost) or 1
	local channelling = channelShare(output)
	share = share * speedCost * channelling
	local cost = (finite(output.ManaPerSecondCost) or 0) * share
	local lifeCost = (finite(output.LifePerSecondCost) or 0) * share
	local esCost = (finite(output.ESPerSecondCost) or 0) * share
	if cost <= 0 and lifeCost <= 0 and esCost <= 0 then
		return nil
	end
	local battery = esCost > 0 and env.player.modDB:Flag(nil, "EnergyShieldProtectsMana")
	local rate = type(output.ExaltPerUse) == "table" and finite(output.ExaltPerUse.rate) or nil
	local s = { costPerSecond = cost, costPerUse = finite(output.ManaCost),
		pool = finite(output.ManaCostPayablePool) or finite(output.Mana), deficit = 0, manaDeficit = 0,
		castSpeedCost = speedCost ~= 1 and speedCost or nil,
		channelShare = channelling ~= 1 and channelling or nil }
	if battery then
		-- Eldritch Battery: one check for both pools
		s.costPerSecond = cost + esCost
		s.battery = { costPerSecond = esCost, regen = finite(output.EnergyShieldRegenRecovery) or 0,
			leech = leechPerSecond(output, "EnergyShield", rate) }
	end
	if s.costPerSecond > 0 then
		s.regen = finite(output.ManaRegenRecovery) or 0
		s.leech = leechPerSecond(output, "Mana", rate)
		local flaskOk, flask = pcall(flaskIncome, env, env.build or build)
		s.flask = flaskOk and flask or nil
		s.income = s.regen + s.leech + (s.flask and s.flask.perSecond or 0)
			+ (battery and s.battery.regen + s.battery.leech or 0)
		s.manaDeficit = math.max(0, s.costPerSecond - s.income)
		s.deficit = s.manaDeficit > M.TOLERANCE and s.manaDeficit or 0
	end
	local parts = { { "life", lifeCost, "Life", "LifeRegenRecovery" } }
	if not battery then
		parts[2] = { "energyShield", esCost, "EnergyShield", "EnergyShieldRegenRecovery" }
	end
	for _, part in ipairs(parts) do
		local key, c, resource, regenKey = part[1], part[2], part[3], part[4]
		if c > 0 then
			local regen = finite(output[regenKey]) or 0
			local leech = leechPerSecond(output, resource, rate)
			local deficit = math.max(0, c - regen - leech)
			s[key] = { costPerSecond = c, regen = regen, leech = leech, income = regen + leech, deficit = deficit }
			s.deficit = s.deficit + (deficit > M.TOLERANCE and deficit or 0)
		end
	end
	return s
end

-- Hook PoB's calcs.perform once: every calculation's output gets ExaltManaSustain.
function M.install(calcs)
	if calcs.exaltManaSustain then
		return
	end
	local perform = calcs.perform
	calcs.exaltManaSustain = true
	calcs.perform = function(env, ...)
		local r = perform(env, ...)
		local output = env and env.player and env.player.output
		if output then
			local ok, sustain = pcall(M.compute, env)
			output.ExaltManaSustain = ok and sustain or nil
		end
		return r
	end
end

return M
