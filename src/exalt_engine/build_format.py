"""The structured candidate build an AI submits to Exalt Engine.

Kept deliberately small: class, ascendancy, a main skill with supports, a few
extra skills, the keystones/notables to path to, a few uniques or rare items
with stat targets, optional PoB config, and a short "why this breaks the game".
"""

from __future__ import annotations

import re
from typing import Any, Literal, Union, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# One line of item text, no control characters (they would let a mod inject extra item lines).
_LINE = re.compile(r"^[^\x00-\x1f\x7f]*$")
_CONFIG_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
# Gem names as PoB's socket-group parser accepts them (letters, spaces, ' : -).
_GEM_NAME = re.compile(r"^[A-Za-z][A-Za-z ':\-]{0,79}$")
# PoB's paste parser looks for these anywhere in the text, so reject them anywhere in a name.
_GEM_DIRECTIVE = re.compile(r"(slot|label|weapon set|skillid)\s*:", re.I)
# Item text that is a property, not a mod; letting it through would fake quality, sockets, etc.
_ITEM_PROPERTY = re.compile(
    r"^(rarity|quality|sockets|rune|levelreq|item level|implicits|requires|variant|selected variant|corrupted|"
    r"prefix|suffix|crafted|unique id|radius|limited to|league|catalyst|catalystquality|talisman tier|evasion|armour|energy shield|"
    r"ward|spirit)\s*:|^corrupted$|^mirrored$|^unidentified$|"
    # other ways to write a quality Path of Building reads, its line tags, and mods that only work through quality
    r"^[^:]*\bquality\]?\s*\([^)]*\)\s*:|^.*[{}]|^.*\bper \d+% quality|^quality does not increase",
    re.I,
)

# Room for every node of a full tree (an imported build lists them all), not just the targets.
MAX_PASSIVES = 160
# An imported build's weapon-set passives, per set (Path of Building gives 24 points a set; a node's path
# counts too)
MAX_SET_PASSIVES = 60

# Tree jewels an imported build keeps, and the lines of one (rares have 4, 5 when corrupted, and one more from corruption)
MAX_TREE_JEWELS = 24
MAX_JEWEL_LINES = 12
MAX_MOD_CHARS = 200  # one line of an item
MAX_ITEMS = 16
MAX_UNIQUE_ROLLS = 16  # lines of one unique that roll
BELT_LEGACIES = 4  # how many Legacies a Mageblood has
MAX_UNIQUE_PICKS = 8  # lines a unique can have a choice of (data/uniques.json: picks), more than any has

# Import-only fields: the weapon set an imported build is used in, and what its two sets use (Path of Building's
# "Full DPS" adds the skills of both). The server keeps them on imports, and on an Improve run's variations of one, and drops
# them from builds written by hand.
IMPORT_ONLY_FIELDS = ("weapon_set", "set1_passives", "set2_passives", "path_jewels", "tree_jewels", "catalysts", "unique_rolls")
IMPORT_ONLY_SKILL_FIELDS = ("full_dps", "weapon_sets", "totem")
# The kinds of catalyst (lua/catalyst.lua), and the most quality each item that takes one can have: tree jewels, and rings and amulets
# (20, 25 of a base's own, 20 of an essence and 10 of an infuser; lua/catalyst.lua works out what a piece can have).
CatalystKind = Literal["Flesh", "Neural", "Carapace", "Uul-Netol's", "Xoph's", "Tul's", "Esh's", "Chayula's", "Reaver", "Sibilant",
                       "Skittering", "Adaptive", "Necrotic"]
CATALYST_KINDS = get_args(CatalystKind)
CATALYST_SLOTS = ("Amulet", "Ring 1", "Ring 2")
CATALYST_QUALITY = 20
SHOWN_LINES = 20
MAX_CATALYST_QUALITY = 1000  # (what a code may say; no piece counts with more than 75)
# The most quality a corrupted gem reaches (Gem.corrupted)
CORRUPTED_GEM_QUALITY = 23
# The totem gems that use another skill, and how a skill is said to be used by each.
TOTEM_GEMS = {"Ancestral Warrior Totem": "used by", "Spell Totem": "cast by", "Mortar Cannon": "fired by"}

# The unique tree jewels an import keeps: they only change which passives can be taken without a path (no other
# stat), and are "Limited to: 1" each. The classes whose start Split Personality comes with.
PATH_JEWELS = ("From Nothing", "Split Personality")
SPLIT_PERSONALITY_CLASSES = ("Mercenary", "Ranger", "Shadow", "Sorceress", "Templar", "Warrior")
# Starts the importer's warning about such a jewel it can't keep; a tuning run repeats it when the tree is over
# its points
PATH_JEWEL_LOST = "a tree jewel this build needs for some of its passives isn't kept"

# What gems reach in play (beyond that only "+levels" mods); tuning runs refuse more
GEM_LEVEL_IN_PLAY = 20
GEM_QUALITY_IN_PLAY = 20

# Slots whose item takes runes (lua/runes.lua; the optimizer fills them by one rule).
RUNE_SLOTS = ("Weapon 1", "Weapon 2", "Helmet", "Body Armour", "Gloves", "Boots")
MAX_RUNES_PER_ITEM = 6

ITEM_SLOTS = (
    "Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap", "Helmet", "Body Armour", "Gloves",
    "Boots", "Amulet", "Ring 1", "Ring 2", "Belt", "Flask 1", "Flask 2", "Charm 1", "Charm 2", "Charm 3",
)


def _single_line(value: str, what: str) -> str:
    value = value.strip()
    if not _LINE.match(value):
        raise ValueError(f"{what} must be a single line of text")
    return value


def _gem_name(value: str) -> str:
    value = " ".join(_single_line(value, "gem name").split())
    if not _GEM_NAME.match(value) or _GEM_DIRECTIVE.search(value):
        raise ValueError(f"'{value}' is not a valid gem name (letters, spaces, ' : - only)")
    return value


CORRUPTED_TEXT = ("Set by the importer only: the gem is corrupted, and this is the level corruption gave (1), took (-1) or left as "
                  "it was (0). `level` is the level without it.")


class Gem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80, description="Exact gem name, e.g. 'Spark' or 'Controlled Destruction'.")
    level: int = Field(20, ge=1, le=40)
    quality: int = Field(0, ge=0, le=30)
    corrupted: int | None = Field(None, ge=-2, le=2, description=CORRUPTED_TEXT)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _gem_name(v)

    @model_validator(mode="after")
    def _in_play(self) -> "Gem":
        return _check_corrupted(self)


GemRef = Union[str, Gem]


def _check_corrupted(gem: Any) -> Any:
    """What a corrupted gem can be: its level before the corruption within what gems reach, and 23% quality at most."""
    if gem.corrupted is not None and (gem.level > GEM_LEVEL_IN_PLAY or gem.quality > CORRUPTED_GEM_QUALITY):
        raise ValueError(f"a corrupted gem is at most level {GEM_LEVEL_IN_PLAY} (before the level corruption gives) and "
                         f"{CORRUPTED_GEM_QUALITY}% quality")
    return gem


def _as_gem(ref: GemRef, default_level: int) -> Gem:
    return ref if isinstance(ref, Gem) else Gem(name=ref, level=default_level)


ACTIVE_DEFAULT_LEVEL = 20
SUPPORT_DEFAULT_LEVEL = 1  # PoE2 support gems have a single level (tiers are separate gems)


class Totem(BaseModel):
    """The totem gem that uses the main skill (lua/totem.lua)."""

    model_config = ConfigDict(extra="forbid")
    name: Literal["Ancestral Warrior Totem", "Spell Totem", "Mortar Cannon"]
    level: int = Field(20, ge=1, le=40)
    quality: int = Field(0, ge=0, le=30)
    corrupted: int | None = Field(None, ge=-2, le=2, description=CORRUPTED_TEXT)

    @model_validator(mode="after")
    def _in_play(self) -> "Totem":
        return _check_corrupted(self)


class MainSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80, description="Active skill gem name.")
    level: int = Field(20, ge=1, le=40)
    quality: int = Field(0, ge=0, le=30)
    corrupted: int | None = Field(None, ge=-2, le=2, description=CORRUPTED_TEXT)
    supports: list[GemRef] = Field(default_factory=list, max_length=8, description="Support gem names (or {name, level}); supports default to level 1.")
    full_dps: bool | None = Field(None, description="Set by the importer only (Path of Building's 'Include in Full DPS').")
    totem: Totem | None = Field(None, description="Set by the importer only: the totem gem that uses this skill in the player's place.")

    @model_validator(mode="after")
    def _in_play(self) -> "MainSkill":
        return _check_corrupted(self)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _gem_name(v)

    @field_validator("supports")
    @classmethod
    def _supports(cls, v: list) -> list:
        return [_gem_name(x) if isinstance(x, str) else x for x in v]


class SkillGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gems: list[GemRef] = Field(min_length=1, max_length=9, description="Active gem first, then its supports.")
    full_dps: bool | None = Field(None, description="Set by the importer only (Path of Building's 'Include in Full DPS').")
    weapon_sets: list[Literal[1, 2]] | None = Field(
        None, min_length=1, max_length=2,
        description="Set by the importer only: the weapon sets the group is used in (1 is the set the build is "
        "scored with, which is the game's set 2 when the build's `weapon_set` is 2); none means both.")

    @field_validator("weapon_sets")
    @classmethod
    def _sets(cls, v: list[int] | None) -> list[int] | None:
        return None if v is None or set(v) == {1, 2} else sorted(set(v))

    @field_validator("gems")
    @classmethod
    def _gems(cls, v: list) -> list:
        return [_gem_name(x) if isinstance(x, str) else x for x in v]


class ItemSpec(BaseModel):
    """Either a unique by name, or a rare item: base type plus the stat lines you want on it."""

    model_config = ConfigDict(extra="forbid")
    unique: str | None = Field(None, max_length=80, description="Unique item name, e.g. \"Adonia's Ego\".")
    base: str | None = Field(None, max_length=80, description="Base type for a rare item, e.g. 'Sapphire Ring'.")
    name: str | None = Field(None, max_length=60, description="Display name for a rare item.")
    implicits: list[str] = Field(default_factory=list, max_length=4)
    mods: list[str] = Field(default_factory=list, max_length=12, description="Stat lines in PoB/game wording, e.g. '+80 to maximum Energy Shield'.")
    slot: str | None = Field(None, description="Optional slot: " + ", ".join(ITEM_SLOTS))

    @field_validator("unique", "base", "name")
    @classmethod
    def _line(cls, v: str | None) -> str | None:
        return None if v is None else _single_line(v, "item field")

    @field_validator("implicits", "mods")
    @classmethod
    def _lines(cls, v: list[str]) -> list[str]:
        out = []
        for x in v:
            if not x.strip():
                continue
            line = _single_line(x, "mod")
            if len(line) > 200:
                raise ValueError("mod lines are limited to 200 characters")
            if _ITEM_PROPERTY.match(line):
                raise ValueError(f"'{line}' is an item property, not a mod; list only stat lines")
            out.append(line)
        return out

    @field_validator("slot")
    @classmethod
    def _slot(cls, v: str | None) -> str | None:
        if v is None:
            return None
        for slot in ITEM_SLOTS:
            if slot.lower() == v.strip().lower():
                return slot
        raise ValueError(f"unknown slot '{v}'. Use one of: {', '.join(ITEM_SLOTS)}")

    @model_validator(mode="after")
    def _one_kind(self) -> "ItemSpec":
        if bool(self.unique) == bool(self.base):
            raise ValueError("give exactly one of 'unique' or 'base'")
        return self

    def to_driver(self) -> dict:
        if self.unique:
            return {"unique": self.unique, "slot": self.slot}
        lines = ["Rarity: RARE", self.name or "Exalt Engine Target", self.base or ""]
        lines.append(f"Implicits: {len(self.implicits)}")
        lines += self.implicits
        lines += self.mods
        return {"raw": "\n".join(lines), "slot": self.slot, "label": self.name or self.base}


class PathJewel(BaseModel):
    """A unique tree jewel that lets passives be taken without a path to them, in its socket on the tree."""

    model_config = ConfigDict(extra="forbid")
    jewel: Literal["From Nothing", "Split Personality"]
    of: str = Field(min_length=1, max_length=60, description="From Nothing's keystone, or the class whose "
                    "starting point Split Personality opens.")
    socket: int = Field(ge=0, description="Node id of the jewel socket it is in (one of `passives`).")

    @field_validator("of")
    @classmethod
    def _of(cls, v: str) -> str:
        return _single_line(v, "path jewel")

    @model_validator(mode="after")
    def _known_class(self) -> "PathJewel":
        if self.jewel == "Split Personality" and self.of not in SPLIT_PERSONALITY_CLASSES:
            raise ValueError(f"Split Personality is for one of {', '.join(SPLIT_PERSONALITY_CLASSES)}, not '{self.of}'")
        return self  # (From Nothing's keystone is checked by the driver, against Path of Building's own list)


class _CatalystBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: CatalystKind
    shown: list[str] | None = Field(None, max_length=SHOWN_LINES, description="The item's lines that show the raised value "
                                    "already, so it isn't raised again.")

    @field_validator("shown")
    @classmethod
    def _shown(cls, v: list[str] | None) -> list[str] | None:
        lines = [_single_line(x, "item line") for x in v or []]
        if any(len(x) > MAX_MOD_CHARS for x in lines):
            raise ValueError(f"item lines are limited to {MAX_MOD_CHARS} characters")
        return lines or None


class JewelCatalyst(_CatalystBase):
    """A tree jewel's own catalyst."""

    quality: int = Field(ge=1, le=CATALYST_QUALITY)


class Catalyst(_CatalystBase):
    """The catalyst of an imported build's ring or amulet, by slot: a ring or amulet a version of it has there gets the same
    kind (lua/catalyst.lua)."""

    slot: Literal["Amulet", "Ring 1", "Ring 2"]
    quality: int = Field(ge=1, le=MAX_CATALYST_QUALITY)
    infused: bool | None = Field(None, description="Set when the piece's quality is over its usual limit (a Vaal Catalysing Infuser).")


class TreeJewel(BaseModel):
    """A tree jewel of an imported build, as rolled, in its socket. Path of Building's data decides which of its lines
    count (lua/jewels.lua)."""

    model_config = ConfigDict(extra="forbid")
    socket: int = Field(ge=0, description="Node id of the jewel socket it is in.")
    rarity: Literal["UNIQUE", "RARE", "MAGIC"]
    base: str = Field(min_length=1, max_length=60)
    name: str | None = Field(None, max_length=60, description="A unique's name.")
    lines: list[str] = Field(min_length=1, max_length=MAX_JEWEL_LINES)
    corrupted: bool = False
    twice_corrupted: bool | None = Field(None, description="Set when it was corrupted twice (it can have two lines from it).")
    catalyst: JewelCatalyst | None = None

    @field_validator("base", "name")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return None if v is None else _single_line(v, "jewel text")

    @field_validator("lines")
    @classmethod
    def _lines(cls, v: list[str]) -> list[str]:
        lines = [_single_line(x, "jewel line") for x in v]
        if bad := next((x for x in lines if len(x) > MAX_MOD_CHARS or _ITEM_PROPERTY.match(x)), None):
            raise ValueError(f"'{bad[:60]}' isn't a line a jewel can have")
        return lines

    @model_validator(mode="after")
    def _named(self) -> "TreeJewel":
        if (self.rarity == "UNIQUE") != bool(self.name):
            raise ValueError("a unique jewel needs its name, and another has none")
        if self.name in PATH_JEWELS:
            raise ValueError(f"{self.name} goes in path_jewels")
        return self


class UniqueRoll(BaseModel):
    """How one line of a unique rolled."""

    model_config = ConfigDict(extra="forbid")
    line: str = Field(min_length=1, max_length=MAX_MOD_CHARS, description="The line with its range, as Path of Building's data has it.")
    roll: float = Field(ge=0, le=1, allow_inf_nan=False, description="Where in the range it rolled: 0 its first number, 1 its second.")

    @field_validator("line")
    @classmethod
    def _text(cls, v: str) -> str:
        return _single_line(v, "item line")


class UniqueRolls(BaseModel):
    """How a unique of an imported build rolled. Only the numbers count: the line picks which of the unique's own lines
    (Path of Building's data) gets one."""

    model_config = ConfigDict(extra="forbid")
    unique: str = Field(min_length=1, max_length=80)
    slot: str | None = Field(None, max_length=40, description="The slot it was in.")
    rolls: list[UniqueRoll] = Field(default_factory=list, max_length=MAX_UNIQUE_ROLLS)
    legacies: list[str] | None = Field(None, min_length=BELT_LEGACIES, max_length=BELT_LEGACIES, description="A Mageblood's four "
                                       "Legacies, by name; the same one can be there more than once.")

    picks: list[str] | None = Field(None, min_length=1, max_length=MAX_UNIQUE_PICKS, description="Which of the lines a unique can have "
                                    "this one has, by Path of Building's names for them, in the order of its data.")

    @field_validator("picks")
    @classmethod
    def _pick_names(cls, v: list[str] | None) -> list[str] | None:
        if v and any(not 1 <= len(x) <= 80 for x in v):
            raise ValueError("a unique's choice is named in 1 to 80 characters")
        return v and [_single_line(x, "unique's choice") for x in v]

    @field_validator("legacies")
    @classmethod
    def _names(cls, v: list[str] | None) -> list[str] | None:
        if v and any(not re.fullmatch(r"Legacy of [A-Za-z' -]{1,40}", x) for x in v):
            raise ValueError("a Legacy is named like 'Legacy of Silver'")
        return v

    @model_validator(mode="after")
    def _something(self) -> "UniqueRolls":
        if self.legacies and _unique_key(self.unique) != "mageblood":
            raise ValueError("only a Mageblood has Legacies")
        if not self.rolls and not self.legacies and not self.picks:
            raise ValueError("a unique's rolls need at least one")
        return self

    @field_validator("unique", "slot")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return None if v is None else _single_line(v, "unique's rolls")


def _unique_key(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def rolls_by_item(items: list["ItemSpec"], owned: list[UniqueRolls]) -> list[UniqueRolls | None]:
    """The rolls each item gets: those of the same unique, each used once, the one from the same slot first."""
    out: list[UniqueRolls | None] = [None] * len(items)
    left = list(owned)
    for same_slot in (True, False):
        for i, item in enumerate(items):
            if item.unique and out[i] is None:
                found = next((r for r in left if _unique_key(r.unique) == _unique_key(item.unique)
                              and (r.slot == item.slot or not same_slot)), None)
                if found is not None:
                    left.remove(found)
                    out[i] = found
    return out


class CandidateBuild(BaseModel):
    """A build idea to test. Names must match PoB/game names exactly (use the search tools)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str = Field("Unnamed build", max_length=100)
    class_name: str = Field(alias="class", max_length=40, description="Base class, e.g. 'Sorceress', 'Warrior', 'Huntress'.")
    ascendancy: str | None = Field(None, max_length=40, description="e.g. 'Stormweaver', 'Titan', 'Amazon'.")
    level: int = Field(90, ge=1, le=100)
    main_skill: MainSkill
    other_skills: list[SkillGroup] = Field(default_factory=list, max_length=8, description="Auras, buffs, secondary skills.")
    passives: list[Union[str, int]] = Field(
        default_factory=list,
        max_length=MAX_PASSIVES,
        description="Keystones/notables (names or node ids). Shortest paths are filled in automatically. "
        "A build imported from Path of Building lists every allocated node id.",
    )
    ascendancy_nodes: list[Union[str, int]] = Field(default_factory=list, max_length=12, description="Ascendancy notables to take (up to 8 points).")
    attribute_preference: Literal["strength", "dexterity", "intelligence"] | None = Field(
        None, description="Which attribute the +attribute travel nodes should grant."
    )
    attribute_split: dict[Literal["strength", "dexterity", "intelligence"], int] | None = Field(
        None,
        description="Optional: how many +attribute travel nodes give another attribute, e.g. {\"strength\": 4} to meet "
        "gear requirements; the rest give attribute_preference. The optimizer sets it.",
    )
    items: list[ItemSpec] = Field(default_factory=list, max_length=16)
    config: dict[str, Union[bool, int, float, str]] = Field(
        default_factory=dict, description="Optional PoB Configuration tab inputs by internal key (advanced)."
    )
    runes: dict[str, list[str]] | None = Field(
        None,
        description="Runes in each item's sockets, by slot (e.g. {\"Weapon 1\": [\"Perfect Iron Rune\"]}). The optimizer "
        "fills every socket by one rule for every build (common runes at the best tier), whatever is given here; "
        "an imported build lists its own runes and soul cores.",
    )
    why: str = Field("", max_length=2000, description="Short note: why this build breaks the game.")
    weapon_set: Literal[2] | None = Field(
        None,
        description="Set by the importer only: 2 when the build is used in weapon set 2 (its set-2 weapons are the "
        "main weapon slots' here). Rigwald's Ferocity gives other bonuses in each set.")
    set1_passives: list[Union[int, str]] = Field(
        default_factory=list, max_length=MAX_SET_PASSIVES,
        description="Set by the importer only: which of `passives` belong to the weapon set the build is scored with "
        "(the game's set 2 when `weapon_set` is 2; they don't count in the other set), as `passives` lists them.")
    set2_passives: list[Union[int, str]] = Field(
        default_factory=list, max_length=MAX_SET_PASSIVES,
        description="Set by the importer only: the other weapon set's own passives (they count only there; it's the "
        "game's set 1 when `weapon_set` is 2); node ids, or '<passive>: <option>' for a choice passive.")
    path_jewels: list[PathJewel] = Field(
        default_factory=list, max_length=len(PATH_JEWELS),
        description="Set by the importer only: the build's From Nothing and Split Personality jewels, which let it "
        "take passives without a path to them. Each still costs a point, and the jewel's socket must stay in "
        "`passives`.")

    tree_jewels: list[TreeJewel] = Field(
        default_factory=list, max_length=MAX_TREE_JEWELS,
        description="Set by the importer only: the build's other tree jewels, as rolled. One counts only while its socket is "
        "taken in `passives`, or an item or another jewel grants the socket.")
    catalysts: list[Catalyst] = Field(
        default_factory=list, max_length=len(CATALYST_SLOTS),
        description="Set by the importer only: the catalysts on the build's amulet and rings, by slot.")
    unique_rolls: list[UniqueRolls] = Field(
        default_factory=list, max_length=MAX_ITEMS,
        description="Set by the importer only: how the build's own uniques rolled. A unique without them has average rolls.")

    @field_validator("catalysts")
    @classmethod
    def _one_catalyst_a_slot(cls, v: list[Catalyst]) -> list[Catalyst]:
        if len({c.slot for c in v}) < len(v):
            raise ValueError("each slot has one catalyst")
        return v

    @model_validator(mode="after")
    def _one_jewel_each(self) -> "CandidateBuild":
        sockets = [j.socket for j in (*self.path_jewels, *self.tree_jewels)]
        if len(set(sockets)) < len(sockets):
            raise ValueError("each tree jewel needs a socket of its own")
        return self

    @field_validator("path_jewels")
    @classmethod
    def _one_of_each(cls, v: list[PathJewel]) -> list[PathJewel]:
        if len({j.jewel for j in v}) < len(v):
            raise ValueError("a character can use only one of each path jewel")
        if len({j.socket for j in v}) < len(v):
            raise ValueError("each path jewel needs a socket of its own")
        return v

    @field_validator("attribute_split")
    @classmethod
    def _split_counts(cls, v: dict[str, int] | None) -> dict[str, int] | None:
        if v is None:
            return None
        if any(n < 0 or n > 300 for n in v.values()):
            raise ValueError("attribute_split counts are numbers of passives, 0 to 300")
        return {k: n for k, n in v.items() if n > 0} or None

    @field_validator("runes")
    @classmethod
    def _runes(cls, v: dict[str, list[str]] | None) -> dict[str, list[str]] | None:
        if v is None:
            return None
        out: dict[str, list[str]] = {}
        for slot, names in v.items():
            match = next((s for s in RUNE_SLOTS if s.lower() == str(slot).strip().lower()), None)
            if match is None:
                raise ValueError(f"runes go in weapons and armour only: '{slot}' isn't one of {', '.join(RUNE_SLOTS)}")
            if len(names) > MAX_RUNES_PER_ITEM:
                raise ValueError(f"at most {MAX_RUNES_PER_ITEM} runes in {match}")
            clean = [_single_line(n, "rune name") for n in names if n.strip()]
            if any(len(n) > 80 for n in clean):
                raise ValueError("rune names are limited to 80 characters")
            if clean:
                out[match] = clean
        return out or None

    @field_validator("passives", "ascendancy_nodes")
    @classmethod
    def _refs(cls, v: list) -> list:
        return [x if isinstance(x, int) else _single_line(str(x), "passive name") for x in v]

    @field_validator("config")
    @classmethod
    def _config(cls, v: dict) -> dict:
        for key, value in v.items():
            if not _CONFIG_KEY.match(key):
                raise ValueError(f"bad config key '{key}'")
            if isinstance(value, str) and (len(value) > 100 or not _LINE.match(value)):
                raise ValueError(f"bad config value for '{key}'")
        return v

    def _items_out(self) -> list[dict]:
        return [{**item.to_driver(), **({"rolls": [r.model_dump() for r in own.rolls]} if own and own.rolls else {}),
                 **({"legacies": own.legacies} if own and own.legacies else {}),
                 **({"picks": own.picks} if own and own.picks else {})}
                for item, own in zip(self.items, rolls_by_item(self.items, self.unique_rolls))]

    def to_driver(self) -> dict:
        """Normalised payload for lua/driver.lua's 'score' op."""
        main = self.main_skill
        groups = [
            {
                "main": True,
                "gems": ([_gem_out(Gem(**main.totem.model_dump()))] if main.totem else [])
                + [_gem_out(main)]
                + [_gem_out(_as_gem(s, SUPPORT_DEFAULT_LEVEL)) for s in main.supports],
            }
        ]
        for group in self.other_skills:
            gems = [
                _gem_out(_as_gem(g, ACTIVE_DEFAULT_LEVEL if i == 0 else SUPPORT_DEFAULT_LEVEL))
                for i, g in enumerate(group.gems)
            ]
            groups.append({"main": False, "gems": gems, **_skill_sets(group)})
        groups[0].update(_skill_sets(main))
        if main.totem:
            groups[0]["held"] = True  # the skill comes after the gem of the totem that uses it
        return {
            "class": self.class_name,
            "ascendancy": self.ascendancy,
            "level": self.level,
            "skills": groups,
            "passives": list(self.ascendancy_nodes) + list(self.passives),
            "attribute_preference": self.attribute_preference,
            "attribute_split": dict(self.attribute_split) if self.attribute_split else None,
            "items": self._items_out(),
            "config": self.config,
            **({"runes": {k: list(v) for k, v in self.runes.items()}} if self.runes else {}),
            **({"weapon_set": self.weapon_set} if self.weapon_set else {}),
            **({"set1_passives": list(self.set1_passives)} if self.set1_passives else {}),
            **({"set2_passives": list(self.set2_passives)} if self.set2_passives else {}),
            **({"path_jewels": [j.model_dump() for j in self.path_jewels]} if self.path_jewels else {}),
            **({"tree_jewels": [j.model_dump(exclude_none=True) for j in self.tree_jewels]} if self.tree_jewels else {}),
            **({"catalysts": [c.model_dump(exclude_none=True) for c in self.catalysts]} if self.catalysts else {}),
        }

    def two_sets(self) -> bool:
        """Whether Path of Building's Full DPS would add skills of both weapon sets: an included skill
        used only in set 2 (the main skill is set 1's)."""
        return any(g.full_dps and g.weapon_sets == [2] for g in self.other_skills)

    def without_import_only(self, only_sets: bool = False) -> "CandidateBuild":
        """The build without the fields only the importer sets (a build written by hand never has them). only_sets:
        only the weapon-set data goes (an imported build's tree still needs its jewels, its totem its skill, and its other
        jewels, catalysts, corrupted gems and uniques' rolls are its own)."""
        data = self.model_dump(by_alias=True, mode="json", exclude_none=True)
        for key in IMPORT_ONLY_FIELDS:
            if not (only_sets and key in ("path_jewels", "tree_jewels", "catalysts", "unique_rolls", "weapon_set")):
                data.pop(key, None)
        for group in [data["main_skill"], *data.get("other_skills", [])]:
            for key in IMPORT_ONLY_SKILL_FIELDS:
                if not (only_sets and key == "totem"):
                    group.pop(key, None)
        if not only_sets:
            for gem in _gems_of(data):
                uncorrupt(gem)
        return CandidateBuild.model_validate(data)


def _gem_out(gem: Gem | MainSkill) -> dict:
    """A gem for the driver ("corrupted" only when it is)."""
    out = {"name": gem.name, "level": gem.level, "quality": gem.quality}
    return out if gem.corrupted is None else {**out, "corrupted": gem.corrupted}


def _gems_of(build: dict) -> list[dict]:
    """Every gem of a dumped build that is more than a name."""
    main = build["main_skill"]
    gems = [main, main.get("totem"), *main.get("supports", [])]
    for group in build.get("other_skills", []):
        gems += group.get("gems", [])
    return [g for g in gems if isinstance(g, dict)]


def uncorrupt(gem: dict) -> None:
    """A dumped gem as it is without its corruption: no level from it, and quality no higher than 20%."""
    if gem.pop("corrupted", None) is not None:
        gem["quality"] = min(gem.get("quality", 0), GEM_QUALITY_IN_PLAY)


def _skill_sets(group: MainSkill | SkillGroup) -> dict:
    """A skill group's weapon sets and Full DPS flag for the driver (only when the importer set them)."""
    out: dict = {}
    if group.full_dps is not None:
        out["full_dps"] = group.full_dps
    sets = getattr(group, "weapon_sets", None)
    if sets:
        out["weapon_sets"] = list(sets)
    return out
