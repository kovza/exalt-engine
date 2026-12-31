"""Can this build be played as built? Plain-words problems from Path of Building's own numbers.

A build that breaks a rule of the game (too many passive points, a skill without its weapon, a
skill it can't pay for, unmet attribute or level requirements) gets no damage number: its DPS
would describe a character nobody can make. The server checks twice:

- before optimizing (`STRUCTURAL` problems): things the optimizer can't change, like the passive
  tree, the weapon, gem levels. The build is refused with the exact fix, and nothing is scored;
- after optimizing (every problem): the optimizer avoids unplayable gear where it can, and a
  build still unplayable after that is recorded as not playable, with no DPS.
"""

from __future__ import annotations

import re
from typing import Any

MAX_ASCENDANCY_POINTS = 8

# One passive point more than levels and quests give. Once a league's first level 100 character has been
# sacrificed (the "Martyr of the First Edict"), every character in that league can claim it at the Site of the
# Chosen (GGG: pathofexile2.com/news/12548). Path of Building's own count leaves it out. A build may use it,
# with LEAGUE_POINT_NOTE; `passive_points_available`, what a new build is designed to, stays without it.
LEAGUE_POINT = 1
LEAGUE_POINT_NOTE = (
    "Assumes: the league's bonus passive point, as its tree uses one point more than levels and quests give. It's "
    "claimed at the Site of the Chosen, once someone in the league has sacrificed a level 100 character; without "
    "it, remove one passive")
# the notes about an imported build's other tree jewels (tree_jewel_notes)
TREE_JEWELS_USED = re.compile(r"Assumes: \d+ tree jewels? of the imported build, as rolled there: (.+)$")
TREE_JEWELS_SAID = re.compile(r"(Assumes: )?\d+ tree jewels? of the imported build|of [^,].*, only the keystone it changes is counted"
                              r"|Time-Lost jewel: '")  # (the last: lua/jewels.lua wordsNotes)
# starts the note about catalysts (catalyst_note); only an imported build has them, but a build sent for a score is taken at its word
CATALYSTS_USED = "Assumes: an imported build's catalysts, "
# starts the note about an imported build's uniques (unique_rolls_note), and the one about being Surrounded by the boss alone
UNIQUE_ROLLS_USED = "Assumes: the imported build's own rolls on "
LEGACIES_OWN = "Assumes: the imported build's own Legacies on Mageblood: "
LEGACIES_DEFAULT = "Assumes: a Mageblood with the Legacies of "
PICKS_OWN = "Assumes: the imported build's own lines on "
PICKS_DEFAULT = "Assumes: Path of Building's default lines on "
SURROUNDED_BY_ONE = "Assumes: the boss is within "
PATH_JEWEL_NOTE = "Assumes: a "  # starts the note about a jewel the build's tree needs (path_jewel_note)
POB_TOO_MANY_POINTS = "You have too many passive points allocated"  # PoB's own warning, at level 100 (Build.lua)

# Problems the optimizer can't fix (it changes rares and supports, never passives, weapons or gem levels).
STRUCTURAL = frozenset({"passive_points", "weapon_set_points", "ascendancy_points", "weapon", "disabled", "gem_level", "totem"})

# PoB's disable reasons that are about the equipped weapons (CalcActiveSkill.lua); others are shown as they are.
_WEAPON_REASONS = frozenset({"Main Hand weapon is not usable with this skill", "Off Hand weapon is not usable with this skill",
                             "No usable weapon equipped", "Weapon Types Need to be Different", "This skill requires a Shield"})

_ATTRIBUTE = {"Str": "strength", "Dex": "dexterity", "Int": "intelligence"}
_POOL = {"mana": "mana", "life": "life", "es": "energy shield", "rage": "rage"}

# What each totem gem that holds a skill can use, by the game's own texts.
TOTEM_USES = {
    "Ancestral Warrior Totem": "it uses mace attacks only, and none that are channelled, triggered or have a cooldown",
    "Spell Totem": "it uses spells only, and none that are triggered or have a cooldown",
    "Mortar Cannon": "it fires grenades only, and none that are triggered",
}

# Stats that describe damage: a build that isn't playable reports none of them.
DAMAGE_STATS = ("combined_dps", "hit_dps", "dot_dps", "average_hit", "uses_per_second", "crit_chance_pct",
                "crit_multiplier", "hit_chance_pct")


def _n(v: Any) -> int | None:
    return round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def path_jewel_note(jewel: dict[str, Any]) -> str:
    """What a build with one of the two path jewels (build_format.PATH_JEWELS) assumes."""
    name, of = jewel.get("jewel"), jewel.get("of")
    if name == "Split Personality":
        what = f"which lets passives be taken from the {of}'s starting point too"
    else:
        what = (f"which lets passives around the {of} keystone be taken without a path to them (each still costs a "
                f"point, and {of} itself needs a path)")
    return f"{PATH_JEWEL_NOTE}{name} jewel ({of}) in its passive tree, {what}"


def path_jewel_unused(jewel: dict[str, Any]) -> str:
    """Why a path jewel the build came with does nothing: the passives it opened each need a path."""
    return (f"its {jewel.get('jewel')} jewel ({jewel.get('of')}) isn't used, as the build doesn't take the jewel's "
            f"socket (passive {jewel.get('socket')}); without it, the passives it opened each need a path")


def tree_jewel_notes(raw: Any) -> list[str]:
    """What a build with an imported build's other tree jewels assumes (lua/driver.lua countTreeJewels)."""
    jewels = [j for j in raw if isinstance(j, dict)] if isinstance(raw, list) else []
    used, unused = ([j for j in jewels if (j.get("counted") is True) is want] for want in (True, False))
    names = lambda js: ", ".join(str(j.get("name"))[:60] for j in js)  # noqa: E731
    notes = []
    if used:
        notes.append(f"Assumes: {len(used)} tree jewel{'' if len(used) == 1 else 's'} of the imported build, as rolled there: "
                     f"{names(used)}")
        if timeless := [j for j in used if j.get("timeless")]:
            notes.append(f"of {names(timeless)}, only the keystone it changes is counted, not what it does to other passives")
    if unused:
        one = len(unused) == 1
        notes.append(f"{len(unused)} tree jewel{'' if one else 's'} of the imported build {'isn' if one else 'aren'}'t counted, as this "
                     f"build has no socket for {'it' if one else 'them'} (its tree doesn't take the socket, or what granted it is "
                     f"gone): {names(unused)}")
    return notes


def catalyst_note(raw: Any) -> list[str]:
    """What a build with an imported build's catalysts assumes (lua/driver.lua applyCatalysts)."""
    used = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    return [CATALYSTS_USED + ", ".join(f"{c.get('kind')} {_n(c.get('quality'))}% ({c.get('slot')})" for c in used)] if used else []


def unique_rolls_note(raw: Any) -> list[str]:
    """What a build with an imported build's own unique rolls assumes (lua/driver.lua applyRolls)."""
    names = list(dict.fromkeys(str(u.get("name"))[:60] for u in raw if isinstance(u, dict))) if isinstance(raw, list) else []
    return [f"{UNIQUE_ROLLS_USED}{', '.join(names)}; any other unique is at average rolls"] if names else []


def legacies_note(raw: Any) -> list[str]:
    """Which Legacies a build's Mageblood has (lua/driver.lua beltLegacies): the imported build's own, or the default four."""
    names = [str(x)[:40].removeprefix("Legacy of ") for x in raw.get("names") or []] if isinstance(raw, dict) else []
    if not names:
        return []
    times = {1: "", 2: " (twice)", 3: " (three times)"}
    each = [x + times.get(names.count(x), " (four times)") for x in dict.fromkeys(names)]
    if raw.get("own"):
        return [LEGACIES_OWN + ", ".join(each)]
    return [f"{LEGACIES_DEFAULT}{', '.join(each[:-1])} and {each[-1]} (Path of Building's default; a real belt has four at random)"]


_PICKS_BY_LINE = {"Loreweave", "Grip of Kulemak"}  # Path of Building's names for their choices say nothing ("Glowswarm 1")


def picks_note(raw: Any) -> list[str]:
    """Which lines the uniques that can have different ones have (lua/unique_picks.lua): the imported build's own, or the default."""
    out = []
    for start, own in ((PICKS_OWN, True), (PICKS_DEFAULT, False)):
        each = []
        for u in raw if isinstance(raw, list) else []:
            if isinstance(u, dict) and bool(u.get("own")) == own:
                by_line = u.get("name") in _PICKS_BY_LINE
                names = [str(x)[:160] for x in u.get("lines" if by_line else "picks") or [] if x not in ("Current", "None") and (len(u.get("picks") or []) == 1 or not str(x).startswith("Pre "))]
                text = "; ".join(names).replace(":; ", ": ").replace(",; ", ", ") if by_line else ", ".join(names)  # (one line in rows)
                each.append(f"{str(u.get('name'))[:60]} ({text or 'none'})")
        if each:
            out.append(start + " and ".join(each) + ("" if own else "; a real one can have others"))
    return out


def surrounded_note(metres: Any) -> list[str]:
    """When one enemy is enough for the character to be Surrounded, so the boss alone counts (lua/driver.lua surroundedByOne)."""
    if not isinstance(metres, (int, float)) or isinstance(metres, bool) or metres <= 0:
        return []
    return [f"{SURROUNDED_BY_ONE}{metres:g} metres, which is what makes this character Surrounded in a fight against it alone"]


def needed_jewels(warnings: list[str] | None) -> list[str]:
    """The unique tree jewels a scored build uses, by name, from its warnings: its path jewels, and an imported build's
    others."""
    from .build_format import PATH_JEWELS

    out = [j for j in PATH_JEWELS if any(w.startswith(f"{PATH_JEWEL_NOTE}{j} jewel (") for w in warnings or [])]
    for w in warnings or []:
        if said := TREE_JEWELS_USED.match(w):
            out += [n for n in said[1].split(", ") if not n.startswith(("rare ", "magic "))]
    return out


def says_tree_jewels(warning: str) -> bool:
    return bool(TREE_JEWELS_SAID.match(warning))


def uses_league_point(summary: dict[str, Any]) -> bool:
    """Whether the build's tree needs the league's bonus point (and is within its points with it)."""
    used, available = _n(summary.get("passive_points_used")), _n(summary.get("passive_points_available"))
    return used is not None and available is not None and available < used <= available + LEAGUE_POINT


def problems(summary: dict[str, Any], readout: dict[str, Any] | None, main_skill: str | None = None) -> list[dict[str, str]]:
    """Every reason the build can't be played as built, each {"kind", "text"}; [] when it can.

    `summary` is the server's summary of a scored build (level, passive point counts, stats) and
    `readout` the driver's playability readout for it."""
    out: list[dict[str, str]] = []
    skill = main_skill or summary.get("main_skill") or "the main skill"
    level = summary.get("level")
    used, available = _n(summary.get("passive_points_used")), _n(summary.get("passive_points_available"))
    if used is not None and available is not None and used > available + LEAGUE_POINT:
        out.append({"kind": "passive_points", "text": (
            f"the passive tree uses {used} points (counting the paths to the chosen nodes), but a level {level} "
            f"character has {available}: remove {used - available} ({used - available - LEAGUE_POINT} with the "
            "league's bonus point)" + "".join(f"; {t}" for t in summary.get("path_jewels_unused") or []))})
    sets, set_max = summary.get("weapon_set_points_used"), _n(summary.get("weapon_set_points_available"))
    for n, raw_used in enumerate(sets if isinstance(sets, list) else [], start=1):
        used_in_set = _n(raw_used)
        if set_max is not None and used_in_set is not None and used_in_set > set_max:
            out.append({"kind": "weapon_set_points", "text": (
                f"weapon set {n} uses {used_in_set} weapon-set passive points, but a character has {set_max}: "
                f"remove {used_in_set - set_max}")})
    asc = _n(summary.get("ascendancy_points_used"))
    if asc is not None and asc > MAX_ASCENDANCY_POINTS:
        out.append({"kind": "ascendancy_points", "text": (
            f"it uses {asc} ascendancy points (at most {MAX_ASCENDANCY_POINTS}): remove {asc - MAX_ASCENDANCY_POINTS}")})
    p = readout or {}
    reason = p.get("mainSkillDisabled")
    if reason in _WEAPON_REASONS:
        off = reason.startswith(("Off Hand", "This skill requires a Shield"))
        held = p.get("offHand" if off else "mainHand")
        held = "nothing" if not held or held == "None" else f"a {held}"
        weapons = [w for w in p.get("mainSkillWeapons") or [] if w and w != "None"]
        if reason == "This skill requires a Shield":
            need = "needs a shield"
        elif reason == "Weapon Types Need to be Different":
            need = "needs two different weapon types"
        else:
            need = f"needs {' or '.join(weapons)}" if weapons else "can't be used with these weapons"
        out.append({"kind": "weapon", "text": (
            f"{skill} {need}, and the {'off hand' if off else 'main hand'} holds {held} (Path of Building: {reason})")})
    elif reason:
        out.append({"kind": "disabled", "text": f"Path of Building disables {skill}: {reason}"})
    if p.get("totemLost"):
        out.append({"kind": "totem", "text": (
            f"its {p['totemLost']} can't use {skill} as it is here: {TOTEM_USES.get(p['totemLost'], 'no totem uses a triggered skill')}. "
            "Change the skill, or a support that " + ("" if p["totemLost"] == "Mortar Cannon" else "gives it a cooldown or ")
            + "has it triggered")})
    for short in p.get("costShort") or []:
        cost, have = _n(short.get("cost")), _n(short.get("available"))
        pool = _POOL.get(short.get("pool"), str(short.get("pool")))
        if cost is None:
            continue
        gap = f": add {cost - have} {pool} or lower the cost" if have is not None and cost > have else ""
        free = f"only {have} {pool} is free to pay it" if have is not None else f"there isn't enough {pool} to pay it"
        out.append({"kind": "cost", "text": f"{skill} costs {cost} {pool} per use, but {free}{gap}"})
    spirit = _n(p.get("spiritUnreserved"))
    if spirit is not None and spirit < 0:
        out.append({"kind": "spirit", "text": (
            f"its persistent skills reserve {-spirit} more spirit than the build has: drop one or add spirit")})
    mana = _n(p.get("manaUnreserved"))
    if mana is not None and mana < 0:
        out.append({"kind": "reservation", "text": f"it reserves {-mana} more mana than the build has"})
    life = _n(p.get("lifeUnreserved"))
    if life is not None and life <= 0 and _n((summary.get("stats") or {}).get("life")) not in (None, 1):
        out.append({"kind": "reservation", "text": "it reserves all of its life"})  # life 1 = Chaos Inoculation
    for r in p.get("requirements") or []:
        need, have = _n(r.get("need")), _n(r.get("have"))
        attr = _ATTRIBUTE.get(r.get("attribute"), str(r.get("attribute")))
        if need is None or have is None:
            continue
        src = f"{r['source']} needs" if r.get("source") else "its gear and gems need"
        out.append({"kind": "attributes", "text": f"{src} {need} {attr}, but the build has {have}: add {need - have}"})
    for r in p.get("levelRequirements") or []:
        if r.get("kind") == "gem":
            fix = (f"use gem level {r['maxGemLevel']} or raise the character level" if r.get("maxGemLevel")
                   else "raise the character level")
            out.append({"kind": "gem_level", "text": (
                f"{r.get('name')} at gem level {r.get('gemLevel')} needs character level {r.get('level')}, "
                f"but the build is level {level}: {fix}")})
        else:
            where = f" ({r['slot']})" if r.get("slot") else ""
            out.append({"kind": "item_level", "text": (
                f"{r.get('name')}{where} needs character level {r.get('level')}, but the build is level {level}")})
    return out


def structural(found: list[dict[str, str]]) -> list[dict[str, str]]:
    return [p for p in found if p["kind"] in STRUCTURAL]


def sentence(found: list[dict[str, str]]) -> str:
    """One line for a tool error or a verdict."""
    return "not playable as built: " + "; ".join(p["text"] for p in found)


def without_damage(stats: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in stats.items() if k not in DAMAGE_STATS}
