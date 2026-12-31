"""What "a better build" means: the one place the optimizer and the tuning loop get it from.

A goal names the Path of Building output the optimizer maximizes and turns a build summary
into one number that the tuning rules compare (the 50% drop, the 5% early stop, best-so-far).
Only boss damage exists today; a clear-speed or balanced goal can be added here later
without touching the loop.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


# PoB settings that describe the enemy itself (its level, boss type, defences and damage).
# A goal fixes the enemy, so builds may not change these. Enemy *conditions* (enemyCondition...,
# critical weakness stacks, distance, size, presence time) are the build's business and allowed.
ENEMY_STAT_KEYS = frozenset({
    "enemyIsBoss", "enemyLevel", "enemyPhysicalReduction", "enemyLightningResist", "enemyColdResist",
    "enemyFireResist", "enemyChaosResist", "enemyMaxResist", "enemyBlockChance", "enemyEvasion",
    "enemyArmour", "enemyDamageRollRange", "enemyDamageType", "enemySpeed", "enemyMultiplierPvpDamage",
    "enemyCritChance", "enemyCritDamage", "enemyPhysicalDamage", "enemyPhysicalOverwhelm",
    "enemyLightningDamage", "enemyLightningPen", "enemyColdDamage", "enemyColdPen", "enemyFireDamage",
    "enemyFirePen", "enemyChaosDamage",
})


# How scores are worked out. Scores made with different versions aren't comparable.
#   1: skills Path of Building shows per use (Worldcutter, Leap Slam...) scored per use
#   2: those skills scored per second where their use rate is known (lua/per_second.lua); Worldcutter at all
#      3 stages (from 3c30c1b), and mana "can't sustain" made a number unverified
#   3: Worldcutter at one stage, as Path of Building has it ("up to" beside it); "can't sustain" is a warning
#   4: one mana flask counted in mana sustain, the optimizer pays for sustain at the lowest damage cost, and
#      "can't sustain" (life or energy shield costs included) makes a number unverified again
#   5: every socket filled by one rule (lua/runes.lua: common runes at the best tier), an imported build's own
#      runes and soul cores replaced
#   6: a skill a totem uses scored as one totem's (lua/totem.lua): the wait between an Ancestral Warrior Totem's
#      attacks, its bonuses and ailments for one totem, its mana at every use, Font of Mana; when paying for mana costs
#      over 30% of the damage, the stronger build is the answer (unverified), beside the one that sustains;
#      Flameblast scored as full 10-stage channels, with what grows while channelling (Burgeon) counted; an
#      import used in weapon set 2 scored in set 2 (Rigwald's Ferocity); Barrage's repeats left out (lua/barrage.lua)
#   7: every rare weapon and armour piece at 20% quality (lua/quality.lua), as uniques already were; the buffs of
#      Freezing Mark, Voltaic Mark, Mana Tempest and Mana Battery left out (lua/conditional_buffs.lua)
#   8: an imported build's uniques at their own rolls (build_format.py: unique_rolls), on every build of a run that uses the
#      same ones, and its Mageblood with its own four Legacies; at average rolls and with the default Legacies before
#   9: an imported build's uniques with their own lines, where a unique can have different ones (lua/unique_picks.lua:
#      Morior Invictus, Loreweave...), and its rolls where the line rolled in another range; the default lines before
SCORE_VERSION = 9


@dataclass(frozen=True)
class Goal:
    key: str
    label: str
    pob_stat: str  # PoB output the optimizer maximizes
    summary_stat: str  # the same value in Exalt Engine's summary["stats"]
    unit: str
    # PoB configuration the goal is measured under. It always wins over the build's own config,
    # and builds that try to change the enemy are refused by the tools (see enemy_overrides).
    config: dict[str, Any] = field(default_factory=dict)
    describe: str = ""

    def score(self, summary: dict[str, Any]) -> float:
        """The number the loop compares. Missing, negative or non-finite values count as 0."""
        value = (summary.get("stats") or {}).get(self.summary_stat)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        value = float(value)
        return value if math.isfinite(value) and value > 0 else 0.0

    def apply(self, driver_payload: dict[str, Any]) -> dict[str, Any]:
        """Driver payload measured under this goal (the goal's config set, overriding the build's)."""
        return {**driver_payload, "config": {**(driver_payload.get("config") or {}), **self.config}}

    def enemy_overrides(self, config: dict[str, Any]) -> list[str]:
        """Config keys that would change the enemy the goal is measured against (see ENEMY_STAT_KEYS)."""
        return sorted(k for k, v in config.items() if k in ENEMY_STAT_KEYS and self.config.get(k, object()) != v)

    def optimizer_options(self) -> dict[str, Any]:
        return {"objective": self.pob_stat}

    def info(self) -> dict[str, Any]:
        return {"goal": self.key, "label": self.label, "measures": self.describe, "unit": self.unit}


BOSS_DPS = Goal(
    key="boss_dps",
    label="Maximum boss damage",
    pob_stat="CombinedDPS",
    summary_stat="combined_dps",
    unit="DPS",
    config={"enemyIsBoss": "Pinnacle"},
    describe=(
        "Path of Building's combined DPS of the main skill against a Pinnacle boss "
        "(level 82, 50% elemental resistance). Conditions such as charges, buffs or enemy ailments "
        "count only when the build switches them on; ones with no source in the build are flagged. "
        "Defenses are always reported, but not optimized."
    ),
)

GOALS = {g.key: g for g in (BOSS_DPS,)}
DEFAULT_GOAL = BOSS_DPS.key


def get_goal(key: str | None = None) -> Goal:
    try:
        return GOALS[key or DEFAULT_GOAL]
    except KeyError:
        raise ValueError(f"unknown goal {key!r}; available: {', '.join(GOALS)}") from None
