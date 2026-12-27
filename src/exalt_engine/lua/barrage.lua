-- Barrage, left out of Boss DPS.
--
-- Barrage empowers the player's NEXT attack (3 with Olroth's Conviction) to repeat (2 repeats at 50% less damage, one
-- more per Frenzy Charge consumed, each making the attack 5% longer), then is on cooldown for 2 seconds plus several
-- of that attack's own attack times. Path of Building counts
-- the repeats on every attack: 0.28.0 doubles the DPS of any bow or spear attack Barrage can empower, and 0.27.0
-- adds 1 to 2%. Casting it takes attack time too (0.7 seconds before cast speed), so in a steady boss fight a fast
-- attacker gains nothing without Frenzy Charges. So its repeats aren't counted, for any build; the result says so,
-- with what one empowered attack deals beside it. That figure never ranks.
--
-- PoB adds the repeats as a "DPS" bonus while it works a skill out, and more than the hit reads it (ailments, leech,
-- on-hit rates), so the bonus itself is dropped as it's added, rather than divided out afterwards.

local M = {}

local SOURCE = "Barrage Repeats" -- the bonus's name in PoB; its crossbow bolts fired one by one share it

local function finite(x)
	return type(x) == "number" and x == x and x > -math.huge and x < math.huge
end

local function repeats(mods, cfg)
	local n = mods:Sum("BASE", cfg, "BarrageRepeats")
	return finite(n) and n or 0
end

-- Would PoB have this skill repeat with Barrage? (its own conditions, CalcOffence.lua)
local function applies(skill, mods, cfg)
	return SkillType.Barrageable and skill.skillTypes[SkillType.Barrageable] and repeats(mods, cfg) > 0
		and not mods:Flag(nil, "OneShotProj") and not mods:Flag(nil, "NoAdditionalProjectiles")
		and not mods:Flag(nil, "TriggeredBySnipe")
end

-- Before PoB works out a skill's offence: from here to `after`, the repeats' bonus isn't added to it.
function M.before(skill)
	local mods, cfg = skill and skill.skillModList, skill and skill.skillCfg
	if type(mods) ~= "table" or type(mods.NewMod) ~= "function" or repeats(mods, cfg) <= 0 then
		return nil
	end
	local own, newMod = rawget(mods, "NewMod"), mods.NewMod
	local state = { skill = skill, mods = mods, own = own }
	mods.NewMod = function(self, name, kind, value, source, ...)
		if name == "DPS" and source == SOURCE and repeats(self, cfg) > 0 then
			state.dropped = true
			return
		end
		return newMod(self, name, kind, value, source, ...)
	end
	return state
end

-- After it, whether or not it worked: PoB's own function goes back.
function M.after(state)
	if state then
		state.mods.NewMod = state.own
	end
end

-- What the result says about it, or nil when Barrage does nothing for the skill. perHit: an attack's hit damage.
-- counted: PoB applies Barrage but added no bonus we know, so its repeats may be in the number.
function M.describe(state, perHit)
	if not state then
		return nil
	end
	local skill, mods = state.skill, state.mods
	local cfg = skill.skillCfg
	if not state.dropped then
		return applies(skill, mods, cfg) and { counted = true } or nil
	end
	local n, damage = repeats(mods, cfg), calcLib.mod(mods, cfg, "BarrageRepeatDamage")
	if not finite(damage) then
		return { repeats = n }
	end
	local multiplier = 1 + n * damage
	return { repeats = n, multiplier = multiplier, empowered = finite(perHit) and perHit > 0 and perHit * multiplier or nil }
end

return M
