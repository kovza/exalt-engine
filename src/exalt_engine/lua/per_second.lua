-- Boss DPS per second for skills Path of Building shows per use.
--
-- For some skills the game data says "show average damage instead of DPS" (Worldcutter, traps with a
-- cooldown, channelled releases...). PoB then makes CombinedDPS the damage of one use, without damage
-- over time, while every other skill's CombinedDPS is damage per second, so the two can't be ranked
-- against each other. PoB still works out the per-second parts for these skills: TotalDPS (average
-- damage x its use rate, cooldown included), impale per use, and damage over time. Where that use rate is
-- known to be right (the hand-checked RATES table below), this module makes CombinedDPS what PoB would
-- give with the per-use view off, as PoB itself does for self-cast cooldown skills and for traps without
-- a cooldown:
--   (TotalDPS + impale per use x use rate + damage over time) x culling x reservation
-- and keeps the per-use number beside it. Where the use rate isn't known to be right, CombinedDPS stays
-- per use and the skill is marked unverified (it can't win a run; see tuning.py).
--
-- It hooks PoB's calcs.offence once, so the optimizer, which reads PoB's output table directly, ranks
-- the same converted number.

local M = {}

-- Per-use skills whose use rate is known, by granted effect id, with where the rate comes from. Checked
-- by hand (Path of Building's numbers against each skill's description, December 2026): each use is one
-- of PoB's per-use hits, and a boss lets it be used back to back. A per-use skill that isn't listed is
-- unverified: an honest "unverified" is better than a guessed rate.
--   "attack time": PoB's attack rate (weapon, attack speed);  "cast time": PoB's cast rate;
--   "own attack time": the skill has its own attack time, which PoB's main hand ignores (it uses the
--   weapon's; its off hand doesn't). The hook below has the main hand swing at the skill's own time, as
--   the off hand does, so everything PoB works out from the attack rate (ailments, impale, flat attack
--   time) is at the skill's real rate.
M.RATES = {
	ChargedSlashPlayer = "attack time",
	ChannelledSandScourPlayer = "attack time",
	EngagePlayer = "attack time",
	EscapeShotPlayer = "attack time",
	FangsOfAgnarDividePlayer = "attack time",
	HandOfChayulaPlayer = "attack time",
	InfernalStepPlayer = "attack time",
	KillingPalmPlayer = "attack time",
	LeapSlamPlayer = "attack time",
	RakePlayer = "attack time",
	RollingSlamPlayer = "attack time",
	ShatteringPalmPlayer = "attack time",
	SkewerPlayer = "attack time",
	StaggeringPalmPlayer = "attack time",
	SunderPlayer = "attack time",
	ThunderousLeapPlayer = "attack time",
	ViperStrikePlayer = "attack time",
	VipersBitePlayer = "attack time",
	WhirlingAssaultPlayer = "attack time",
	GeyserPlayer = "cast time",
	WorldcutterPlayer = "own attack time",
}

-- Skills with stages that Path of Building scores at one stage, by granted effect id, checked by hand
-- against PoB's skill data and the game text (December 2026). Worldcutter: "Maximum 3 Stages", "150% more
-- Damage per additional Stage". Boss DPS stays PoB's one-stage number (how long the stages take isn't in
-- its data, so full stages every use isn't certain); the full-stage figure is shown beside it as "up to",
-- an estimate. PoB 0.26.0 can't count the stages at all and lists the line as left out; 0.27.0 counts the
-- number set in the build, one by default, as its `multiplier` (a code can come with more set). Either way
-- the line (`stat`) is listed as left out while stages are missing from the number: it's likely understated.
M.STAGES = {
	WorldcutterPlayer = { perStage = 150, stages = 3, multiplier = "Multiplier:WorldcutterStageAfterFirst",
		stat = "world_cutter_damage_+%_final_per_additional_stage" },
}

-- Per-use skills checked and found to have no use rate PoB can give, with why (finishes "... because ").
local CHANNEL = "it is Channelled, and Path of Building doesn't give how long each use's Channel takes"
local GLORY = "each use needs maximum Glory"
local TRIGGERED = "it is Triggered, so how often it goes off depends on what triggers it"
local TRAP = "it is a trap, and Path of Building doesn't count a trap's cooldown or arming time"
M.NO_RATE = {
	BladePlungePlayer = CHANNEL,
	BladeVortexPlayer = CHANNEL,
	BearRampagePlayer = CHANNEL,
	CandlemakersIncineratePlayer = CHANNEL,
	FlameblastPlayer = CHANNEL,
	GatheringStormPlayer = CHANNEL,
	IncineratePlayer = CHANNEL,
	KineticOverloadPlayer = CHANNEL,
	PerfectStrikePlayer = CHANNEL,
	RunicReprievePlayer = CHANNEL,
	SoulExtractionPlayer = CHANNEL,
	VolcanoPlayer = CHANNEL,
	MountedChargePlayer = GLORY,
	RainOfSteelPlayer = GLORY,
	SkyfallPlayer = GLORY,
	WalkingCalamityPlayer = GLORY,
	TriggeredBloodNovaFromLifeFlaskPlayer = TRIGGERED,
	TriggeredImpalingBladeOnStunPlayer = TRIGGERED,
	TriggeredMountainsWakePlayer = TRIGGERED,
	TriggeredMoonbeamFromPowerChargePlayer = TRIGGERED,
	ChayulaCloneBodySwapPlayer = TRIGGERED,
	ClusterTrapPlayer = TRAP,
	ConcussiveTrapPlayer = TRAP,
	ConcussiveTrapThrowPlayer = TRAP,
	ElectrocutionTrapPlayer = TRAP,
	FireTrapPlayer = TRAP,
	FreezingTrapPlayer = TRAP,
	NullTrapPlayer = TRAP,
	BlazingGlarePlayer = "it answers an enemy's Hit, so how often it goes off depends on the boss",
	DuplicityPlayer = "it answers an enemy's Hit, so how often it goes off depends on the boss",
	RedirectionPlayer = "it answers an enemy's Hit, so how often it goes off depends on the boss",
	SnapPlayer = "it Consumes ailments on the enemy, which Path of Building doesn't track over time",
	ElementalSunderingPlayer = "it Consumes ailments on enemies, which Path of Building doesn't track over time",
	LightningWarpPlayer = "it only explodes enemies under the Cull threshold",
	LivingBombPlayer = "it only explodes after enough damage is dealt to the enemy",
	FrozenLocusPlayer = "its explosion needs its Ice Crystal destroyed",
	GrimPillarsPlayer = "each use spends Runic Ward",
	BitterDeadPlayer = "each use spends Runic Ward and needs Corpses",
	SlicingWindsPlayer = "each use Consumes Frenzy Charges",
	FlamewalkerPlayer = "it is a buff whose damage comes from what you do while it lasts",
	RadiancePlayer = "it is a buff whose damage comes from what you do while it lasts",
	StampedePlayer = "its speed depends on movement speed and how far it charges",
}

-- Above this many uses per second a converted number is not believed (PoB caps actions at 30 a second).
M.MAX_RATE = 20

local function finite(x)
	return type(x) == "number" and x == x and x ~= math.huge and x ~= -math.huge
end

-- What the main skill's number is, worked out from its PoB output; nil for a skill PoB shows per second.
-- ownTime: the skill's own attack time in seconds when the hook had PoB use it (see M.install).
function M.convert(output, activeSkill, actor, ownTime)
	local skillData = activeSkill and activeSkill.skillData
	if not (skillData and skillData.showAverage) then
		return nil
	end
	local effect = activeSkill.activeEffect and activeSkill.activeEffect.grantedEffect
	local id = effect and effect.id
	local name = effect and effect.name
	local perUse = output.CombinedDPS
	local speed = output.HitSpeed or output.Speed
	local info = {
		id = id,
		name = name,
		perUse = finite(perUse) and perUse or nil,
		averageDamage = finite(output.AverageDamage) and output.AverageDamage or nil,
		speed = finite(speed) and speed or nil,
		time = finite(output.Time) and output.Time or nil,
		cooldown = finite(output.Cooldown) and output.Cooldown or nil,
		storedUses = finite(output.StoredUses) and output.StoredUses or nil,
		repeats = finite(output.Repeats) and output.Repeats or nil,
		dpsMultiplier = finite(output.DpsMultiplier) and output.DpsMultiplier or nil,
		totalDPS = finite(output.TotalDPS) and output.TotalDPS or nil,
		impalePerUse = finite(output.ImpaleDPS) and output.ImpaleDPS or nil,
		dot = finite(output.TotalDotDPS) and output.TotalDotDPS or nil,
	}
	local flags = activeSkill.skillFlags or {}
	info.trap = flags.trap or nil
	info.mine = flags.mine or nil
	info.totem = flags.totem or nil
	info.channel = activeSkill.skillTypes and activeSkill.skillTypes[SkillType.Channel] or nil
	local modList = activeSkill.skillModList
	if type(modList) == "table" and modList.Flag and modList:Flag(nil, "Condition:WarcryMaxHit") then
		-- the "Max Hit" warcry setting: PoB shows one fully boosted hit, which can't be repeated every use
		info.reason = "Path of Building is set to show its single biggest warcry-boosted hit (the Max Hit warcry setting)"
		return info
	end
	local source = id and M.RATES[id]
	if not source then
		info.reason = id and M.NO_RATE[id] or "Exalt Engine hasn't checked how often it can be used"
		return info
	end
	if not (info.speed and info.speed > 0 and info.totalDPS and info.totalDPS >= 0) then
		info.reason = "Path of Building gives it no use rate"
		return info
	end
	local rate = info.speed
	if source == "own attack time" then
		if not (finite(ownTime) and ownTime > 0) then
			info.reason = "Path of Building gives it no attack time"
			return info
		end
		info.ownAttackTime = ownTime
	end
	if info.averageDamage and info.averageDamage > 0 then
		-- hits per use PoB counts beyond one (DpsMultiplier, quantity): per use x rate x this = hit damage
		local m = info.totalDPS / (info.averageDamage * info.speed)
		if finite(m) and math.abs(m - 1) > 1e-6 then
			info.multiplier = m
		end
	end
	if not (finite(rate) and rate > 0 and rate <= M.MAX_RATE) then
		info.reason = "its use rate didn't come out as a believable number"
		return info
	end
	local cull = math.max(1, finite(output.CullMultiplier) and output.CullMultiplier or 1)
	local reservation = finite(output.ReservationDpsMultiplier) and output.ReservationDpsMultiplier or 1
	-- TotalDPS is the average damage at PoB's rate, which is this rate. Impale is per use. Damage over time
	-- is already per second and is added once.
	local hit = info.totalDPS
	local impale = (info.impalePerUse or 0) * rate
	local converted = (hit + impale + (info.dot or 0)) * cull * reservation
	if not (finite(converted) and converted >= 0) then
		info.reason = "its per-second number didn't come out as a number"
		return info
	end
	info.converted = converted
	info.rate = rate
	info.hit = hit
	info.impale = impale
	info.source = source
	info.limitedBy = source
	return info
end

-- Hook PoB's offence calculation once: the main skill's CombinedDPS becomes per second where it can be.
function M.install(calcs)
	if calcs.exaltPerSecond then
		return
	end
	local offence = calcs.offence
	calcs.exaltPerSecond = true
	calcs.offence = function(env, actor, activeSkill, ...)
		local main = actor and env and actor == env.player and activeSkill and activeSkill == actor.mainSkill
		local ownTime, weapon, weaponRate, stages = nil, nil, nil, nil
		if main then
			local effect = activeSkill.activeEffect and activeSkill.activeEffect.grantedEffect
			stages = effect and M.STAGES[effect.id] or nil
			local attackTime = activeSkill.skillData and activeSkill.skillData.attackTime
			weapon = actor.weaponData1
			if effect and M.RATES[effect.id] == "own attack time" and finite(attackTime) and attackTime > 0
					and type(weapon) == "table" and finite(weapon.AttackRate) then
				-- swing at the skill's own attack time, as PoB's off hand does (attack speed still applies)
				ownTime, weaponRate = attackTime / 1000, weapon.AttackRate
				weapon.AttackRate = 1000 / attackTime
			end
		end
		local ok, r = pcall(offence, env, actor, activeSkill, ...)
		if weaponRate then
			weapon.AttackRate = weaponRate
		end
		if not ok then
			error(r, 0)
		end
		if main then
			local output = actor.output
			local ok, info = pcall(M.convert, output, activeSkill, actor, ownTime)
			if stages and not ok then
				-- the conversion failed: its number stays per use, and the build is unverified for it
				info, ok = { reason = "its per-second number couldn't be worked out" }, true
			end
			if ok and info and stages and info.converted then
				-- the "up to" figure at full stages: every part scales with the more damage but ignite's chance,
				-- so it's close, not exact
				local more = function(n)
					return 1 + stages.perStage * (n - 1) / 100
				end
				local mods = activeSkill.skillModList
				local counted = 1 + (mods and mods:Sum("BASE", activeSkill.skillCfg, stages.multiplier) or 0)
				if counted < stages.stages then
					local multiplier = more(stages.stages) / more(counted)
					info.stages = { count = stages.stages, counted = counted, perStage = stages.perStage,
						multiplier = multiplier, upTo = info.converted * multiplier }
				end
			end
			if ok and info then
				output.ExaltPerUse = info
				if info.converted then
					output.CombinedDPS = info.converted
				end
			end
		end
		return r
	end
end

return M
