"""Turn a Path of Building (PoE2) share code or build XML into a CandidateBuild.

The reverse of what lua/driver.lua does with a CandidateBuild: read PoB's saved XML (see PoB's
Modules/Build.lua, Classes/PassiveSpec.lua, SkillsTab.lua, ItemsTab.lua and Item.lua for the
writers) and keep what the build format can express. Anything dropped or approximated becomes a
one-line warning. Pure Python, no Path of Building process needed.

Never copied: the account/character import data and the Notes text.
"""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from functools import cache, cached_property
from pathlib import Path
from typing import Any

from . import pobcode
from .build_format import (CATALYST_KINDS, CATALYST_QUALITY, CATALYST_SLOTS, CORRUPTED_GEM_QUALITY, GEM_LEVEL_IN_PLAY,
                           GEM_QUALITY_IN_PLAY, ITEM_SLOTS, MAX_CATALYST_QUALITY, MAX_JEWEL_LINES, MAX_PASSIVES,
                           MAX_RUNES_PER_ITEM, MAX_SET_PASSIVES, MAX_TREE_JEWELS, PATH_JEWEL_LOST, PATH_JEWELS, RUNE_SLOTS, SHOWN_LINES,
                           BELT_LEGACIES, MAX_UNIQUE_ROLLS, SPLIT_PERSONALITY_CLASSES, TOTEM_GEMS, CandidateBuild, _gem_name)
from .goal import ENEMY_STAT_KEYS

DATA_DIR = Path(__file__).resolve().parent / "data"

# A code is compressed base64, so a legitimate one is far smaller than the XML cap.
MAX_CODE_CHARS = pobcode.MAX_XML_BYTES
MAX_XML_BYTES = pobcode.MAX_XML_BYTES

IMPORTED_WHY = "Imported from a Path of Building code"

# Limits of the build format (build_format.py).
# Passive nodes the engine's Path of Building doesn't know that an import leaves out; more means the code is
# from a tree too new to score at all (Path of Building 0.27.0's tree adds free quest-reward nodes).
MAX_UNKNOWN_NODES = 30
# The custom modifiers' title lua/quest_rewards.lua gives the rewards it adds to a loaded code (M.BLOCK there).
QUEST_REWARDS_BLOCK = "Campaign quest rewards (Exalt Engine)"
MAX_SUPPORTS = 8
MAX_OTHER_GROUPS = 8
MAX_GROUP_GEMS = 9
MAX_ASCENDANCY_NODES = 12
MAX_ITEMS = 16
MAX_IMPLICITS = 4
MAX_MODS = 12
MAX_MOD_CHARS = 200

_DTD = re.compile(r"<!\s*(DOCTYPE|ENTITY|ELEMENT|ATTLIST)", re.I)
_CONFIG_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Same checks ItemSpec applies to a mod line (kept in sync with build_format._ITEM_PROPERTY).
_ITEM_PROPERTY = re.compile(
    r"^(rarity|quality|sockets|rune|levelreq|item level|implicits|requires|variant|selected variant|corrupted|"
    r"prefix|suffix|crafted|unique id|radius|limited to|league|catalyst|catalystquality|talisman tier|evasion|armour|energy shield|"
    r"ward|spirit)\s*:|^corrupted$|^mirrored$|^unidentified$|"
    # other ways to write a quality Path of Building reads, its line tags, and mods that only work through quality
    r"^[^:]*\bquality\]?\s*\([^)]*\)\s*:|^.*[{}]|^.*\bper \d+% quality|^quality does not increase",
    re.I,
)
# Item types whose quality counts: every rare one has 20% (lua/quality.lua: the bases with weapon or armour numbers).
_QUALITY_TYPES = frozenset({
    "Boots", "Body Armour", "Helmet", "Gloves", "Focus", "Targe", "Buckler", "Tower Shield", "Crest Shield",
    "Bow", "Crossbow", "Quarterstaff", "Spear", "Flail", "Talisman", "Dagger", "Claw", "Trap", "Fishing Rod",
    "One Hand Sword", "Two Hand Sword", "One Hand Axe", "Two Hand Axe", "One Hand Mace", "Two Hand Mace",
})
_QUALITY_DOES_NOTHING = frozenset({"Wand", "Staff", "Sceptre"})
# PoB's line flags ({crafted}, " (crafted)", ...), Item.lua lineFlags.
_LINE_FLAGS = frozenset(
    {"crafted", "custom", "disabled", "enchant", "fractured", "implicit", "desecrated", "mutated", "rune",
     "unscalable", "prefix", "suffix"}
)
_TAG = re.compile(r"\{(\w*):?([^}]*)\}")
_FLAG_SUFFIX = re.compile(r" \(([a-z]+)\)")
_ADVANCED_VALUE = re.compile(r"(-?\d+(?:\.\d+)?)\((-?\d+(?:\.\d+)?)(?:-(-?\d+(?:\.\d+)?))?\)")
_RANGE = re.compile(r"([+-]?)\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")
_ANTONYM = {"increased": "reduced", "reduced": "increased", "more": "less", "less": "more"}
_NEGATIVE_WORD = re.compile(r"-(\d+(?:\.\d+)?%) (increased|reduced|more|less)\b")
# Lines that are markers after the mods, not mods (Item.lua BuildRaw).
_TRAILERS = frozenset({"Corrupted", "Mirrored", "Sanctified", "Twice Corrupted", "Unidentified"})
_SPEC_LINE = re.compile(r"^([A-Za-z][A-Za-z ()]*?):\s*(.*)$")


class PobImportError(ValueError):
    """The code or XML is not a Path of Building PoE2 build this importer can read."""


@dataclass
class ImportResult:
    """The imported build (CandidateBuild JSON), what was dropped or approximated, and a summary."""

    build: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def candidate(self) -> CandidateBuild:
        return CandidateBuild.model_validate(self.build)

    def to_dict(self) -> dict[str, Any]:
        return {"build": self.build, "warnings": list(self.warnings), "summary": dict(self.summary)}


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


KnownNodes = Collection[int] | Callable[[], Collection[int] | None] | None


def import_pob_code(code: str, known_nodes: KnownNodes = None) -> ImportResult:
    """Import a PoB share code (the base64 text PoB's "Generate" button makes).

    known_nodes: every passive node id the engine's Path of Building has (PobEngine.tree_node_ids), or a
    function that gives them, called only once the code turns out to have passives. Nodes not in it (a code
    from a newer Path of Building) are left out with a warning; None, or an empty list, keeps every node."""
    if not isinstance(code, str):
        raise PobImportError("a PoB code must be text")
    if len(code) > MAX_CODE_CHARS:
        raise PobImportError("PoB code is too large")
    stripped = code.strip()
    if stripped.startswith("<"):
        return import_pob_xml(stripped, known_nodes)
    if re.match(r"^https?://", stripped, re.I):
        raise PobImportError("that is a link; paste the PoB code itself (PoB: Import/Export Build > Generate)")
    try:
        xml = pobcode.decode(stripped)
    except pobcode.PobCodeError as exc:
        raise PobImportError(f"not a Path of Building code: {exc}") from exc
    return import_pob_xml(xml, known_nodes)


def import_pob_xml(xml: str, known_nodes: KnownNodes = None) -> ImportResult:
    """Import PoB's build XML (<PathOfBuilding2>...). known_nodes: see import_pob_code."""
    root = _parse_xml(xml)
    return _Importer(root, known_nodes).run()


def _parse_xml(xml: str) -> ET.Element:
    if not isinstance(xml, str):
        raise PobImportError("build XML must be text")
    if len(xml) > MAX_XML_BYTES or len(xml.encode("utf-8", errors="replace")) > MAX_XML_BYTES:
        raise PobImportError("build XML is too large")
    # No DTDs at all: they are how entity-expansion ("billion laughs") and external-entity attacks work.
    if _DTD.search(xml):
        raise PobImportError("build XML must not contain DOCTYPE or ENTITY declarations")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise PobImportError(f"not valid XML: {exc}") from exc
    if root.tag == "PathOfBuilding":
        raise PobImportError("this is a Path of Exile 1 build; Exalt Engine reads Path of Exile 2 builds only")
    if root.tag != "PathOfBuilding2":
        raise PobImportError(f"not a Path of Building PoE2 build (root element <{root.tag}>)")
    return root


# ---------------------------------------------------------------------------
# Game data (the same JSON the search tools use) and PoB's item bases
# ---------------------------------------------------------------------------


def _load_json(name: str) -> Any:
    with open(DATA_DIR / f"{name}.json", encoding="utf-8") as fh:
        return json.load(fh)


def _loose(text: str) -> str:
    """Compare names ignoring case, apostrophes and repeated spaces (like driver.lua looseName)."""
    return " ".join(text.lower().replace("'", "").replace("’", "").split())


@cache
def _passives() -> dict[int, dict]:
    return {int(p["id"]): p for p in _load_json("passives") if "id" in p}


def _is_mastery(node: int) -> bool:
    """A Weapon Mastery: Master at Arms' free passive of one weapon set (lua/weapon_mastery.lua)."""
    return (_passives().get(node) or {}).get("name", "").startswith("Weapon Mastery: ")


@cache
def _gem_names() -> dict[str, tuple[str, bool]]:
    """skillId -> (gem name, is support)."""
    out: dict[str, tuple[str, bool]] = {}
    for entry in _load_json("skills"):
        if entry.get("skillId"):
            out[entry["skillId"]] = (entry["name"], False)
    for entry in _load_json("supports"):
        if entry.get("skillId"):
            out[entry["skillId"]] = (entry["name"], True)
    return out


@cache
def _active_skills() -> dict[str, int]:
    """gem name -> the active skills it gives, for a gem with more than one (Ancestral Cry)."""
    return {e["name"]: e["activeSkills"] for e in _load_json("skills") if e.get("activeSkills")}


@cache
def _uniques() -> dict[str, dict]:
    return {_loose(u["name"]): u for u in _load_json("uniques")}


@cache
def _meta() -> dict:
    try:
        return _load_json("meta")
    except (OSError, ValueError):
        return {}


@cache
def _classes() -> dict[str, list[str]]:
    return {c["class"]: list(c.get("ascendancies") or []) for c in _load_json("classes")}


@cache
def _item_bases() -> dict[str, str]:
    """Base name -> item type, read from PoB's Data/Bases (empty if PoB isn't installed)."""
    try:
        from .pob import _default_pob_dir

        bases_dir = Path(_default_pob_dir()) / "src" / "Data" / "Bases"
        files = sorted(bases_dir.glob("*.lua"))
    except Exception:  # noqa: BLE001 - optional data; the importer falls back to guessing
        return {}
    out: dict[str, str] = {}
    entry = re.compile(r'^\tname = "((?:[^"\\]|\\.)*)",\s*\n\ttype = "([^"]*)"', re.M)
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, kind in entry.findall(text):
            out.setdefault(name.replace('\\"', '"'), kind)
    try:  # names from before 1.0, which Path of Building still reads as the base's new one
        renamed = (bases_dir.parent / "RenamedBases_1_0.lua").read_text(encoding="utf-8", errors="replace")
    except OSError:
        renamed = ""
    for old, new in re.findall(r'^\t\["([^"]+)"\] = "([^"]+)",', renamed, re.M):
        if new in out:
            out.setdefault(old, out[new])
    for unique in _load_json("uniques"):
        if unique.get("base"):
            out.setdefault(unique["base"], unique.get("itemType") or "")
    return out


def item_type(base: str | None, unique: str | None) -> str | None:
    """The type of a base or a unique ("Ring"), or None when it isn't known."""
    if unique:
        base = (_uniques().get(_loose(unique)) or {}).get("base")
    return _item_bases().get(base or "")


# What a base adds to the most quality its catalyst can have, and the essence mod that does (lua/catalyst.lua checks again)
_BASE_CATALYST_QUALITY = {"Breach Ring": 20, "Refined Breach Ring": 25}
_ESSENCE_QUALITY = re.compile(r"^\+?(20)% to Maximum Quality$")


# ---------------------------------------------------------------------------
# Item text
# ---------------------------------------------------------------------------


@dataclass
class _ModLine:
    text: str  # resolved, tags stripped
    flags: set[str]
    range: float | None
    implicit: bool
    scale: float = 1.0  # what corruption multiplied its rolled values by
    raw: str = ""  # as the code has it, tags stripped: "(80-120)" when it has a range tag


@dataclass
class _Item:
    rarity: str
    name: str
    base: str | None
    props: dict[str, list[str]]
    lines: list[_ModLine]
    markers: set[str]
    variants: list[str]
    selected_variant: int | None
    has_versions: bool
    legacies: list[str] | None = field(default=None, kw_only=True)  # a Mageblood's own four (_belt_legacies)
    picks: list[str] | None = field(default=None, kw_only=True)  # which of the lines it can have it has (_own_picks)


def _first(props: dict[str, list[str]], key: str) -> str | None:
    values = props.get(key)
    return values[0] if values else None


def _num(text: str) -> float:
    return float(text)


def _fmt(value: float, decimals: int) -> str:
    """Round half away from zero (PoB roundSymmetric) and print like Lua tostring."""
    power = 10**decimals
    rounded = math.floor(abs(value) * power + 0.5) / power
    rounded = -rounded if value < 0 else rounded
    if decimals == 0 or rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.{decimals}f}".rstrip("0").rstrip(".")


def _decimals(*numbers: str) -> int:
    return min(2, max((len(n.split(".")[1]) if "." in n else 0) for n in numbers))


def _apply_range(line: str, rng: float) -> str:
    """'+(100-150) to maximum Mana' at range 0.5 -> '+125 to maximum Mana' (itemLib.applyRange, simplified)."""

    def one(match: re.Match) -> str:
        sign, lo, hi = match.groups()
        value = _num(lo) + rng * (_num(hi) - _num(lo))
        if sign == "-":
            value = -value
        text = _fmt(value, _decimals(lo, hi))
        if sign == "+" and not text.startswith("-") and text != "0":
            return "+" + text
        return text

    line = _RANGE.sub(one, line)
    return _NEGATIVE_WORD.sub(lambda m: f"{m.group(1)} {_ANTONYM[m.group(2)]}", line)


def _is_zero_line(line: str) -> bool:
    """PoB hides mods that resolve to 0 (itemLib.isZeroValueLine)."""
    if re.match(r"^\+?0%? ", line):
        return True
    if re.search(r" \+?0%? ", line) and not re.search(r"0 to [1-9]", line) and not re.search(r"0% to \d+%", line):
        return True
    return bool(re.search(r" 0-0 | 0 to 0 ", line))


def _id_list(spec: str) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        if m := re.fullmatch(r"\s*([0-9]{1,4})(?:-([0-9]{1,4}))?\s*", part):  # (a real item has under 100)
            out.update(range(int(m[1]), int(m[2] or m[1]) + 1))
    return out


# Tree jewels that let passives be taken without a path to them
_FROM_NOTHING = re.compile(r"passives in radius of (.+?) can be allocated without being connected to your tree", re.I)
_SPLIT_PERSONALITY = re.compile(r"can allocate passive skills from the (\w+)'s starting point", re.I)
# Lines that take a socket on the tree without a passive point
_GRANTS_SOCKETS = re.compile(r"allocates \d+ sinister jewel sockets?$", re.I)
_ALLOCATES = re.compile(r"allocates (\D+)$", re.I)
_NO_PATH_NEEDED = re.compile(r"can be allocated without being connected to your tree", re.I)


def _parse_item(text: str, attrib_variant: str | None) -> _Item | None:
    raw_lines = [ln.strip() for ln in (text or "").splitlines()]
    lines = [ln for ln in raw_lines if ln]
    if not lines:
        return None
    i = 0
    if lines[i].startswith("Item Class:"):
        i += 1
    rarity = "RARE"
    if i < len(lines) and lines[i].startswith("Rarity:"):
        rarity = lines[i].split(":", 1)[1].strip().upper() or "RARE"
        i += 1
    if i < len(lines) and lines[i] == "--------":
        i += 1
    if i >= len(lines):
        return None
    name = lines[i]
    i += 1
    base = None
    if rarity not in ("NORMAL", "MAGIC") and i < len(lines):
        base = _TAG.sub("", lines[i]).strip()
        i += 1

    variants: list[str] = []
    selected: int | None = None
    has_versions = False
    for ln in lines:
        if ln.startswith("Variant:"):
            variants.append(ln.split(":", 1)[1].strip())
        elif ln.startswith("Selected Variant:"):
            try:
                selected = int(ln.split(":", 1)[1].strip())
            except ValueError:
                pass  # not a number: treated as not given
        elif ln.startswith(("Version:", "Selected Version:", "Selected Variant Group:")):
            has_versions = True
    if attrib_variant and attrib_variant.isdigit():
        selected = int(attrib_variant)
    if variants:
        selected = max(1, min(len(variants), selected or len(variants)))

    props: dict[str, list[str]] = {}
    mods: list[_ModLine] = []
    saved_layout = any(_TAG.sub("", ln).startswith("Implicits:") for ln in lines[i:])
    markers: set[str] = set()
    implicit_count: int | None = None
    mod_index = 0
    in_mods = False
    for ln in lines[i:]:
        if ln == "--------":
            continue
        if ln in _TRAILERS:
            markers.add(ln)
            continue
        if not in_mods:
            plain = _TAG.sub("", ln)
            spec = _SPEC_LINE.match(plain)
            if plain.startswith("Implicits:"):
                try:
                    implicit_count = int(plain.split(":", 1)[1].strip())
                except ValueError:
                    implicit_count = 0
                in_mods = True
                continue
            if spec and not ln.startswith("{"):
                props.setdefault(spec.group(1).strip(), []).append(spec.group(2).strip())
                continue
            if saved_layout:
                # Before "Implicits:" PoB writes only properties, "Requires Class ..." and variant base lines.
                continue
            # Not PoB's saved layout (no "Implicits:" line): treat what follows as explicit mods.
            in_mods = True
        mod = _parse_mod_line(ln, selected if variants else None)
        index = mod_index
        mod_index += 1
        if mod is None:
            continue
        mod.implicit = implicit_count is not None and index < implicit_count or "implicit" in mod.flags
        if mod.range is None and _RANGE.search(mod.text):
            mod.range = 0.5
        mod.raw = mod.text
        if mod.range is not None:
            mod.text = _apply_range(mod.text, mod.range)
        mods.append(mod)
    return _Item(
        rarity=rarity,
        name=name,
        base=base,
        props=props,
        lines=mods,
        markers=markers,
        variants=variants,
        selected_variant=selected if variants else None,
        has_versions=has_versions,
    )


_ALT_VARIANTS = ("Selected Alt Variant", *(f"Selected Alt Variant {n}" for n in ("Two", "Three", "Four", "Five")))


def _last(props: dict[str, list[str]], key: str) -> int:
    return _int((props.get(key) or ["0"])[-1], 0)


def _selections(props: dict[str, list[str]], el: ET.Element) -> list[int]:
    """The numbers of the variants an item has, 0 for one it doesn't say: from its text, else from the item itself, as Path of
    Building reads them (ItemsTab.lua Load; in the text the last line counts)."""
    keys = [("Selected Variant", "variant"), *((key, f"variantAlt{i if i > 1 else ''}") for i, key in enumerate(_ALT_VARIANTS, start=1))]
    return [_last(props, key) or _int(el.get(attribute), 0) for key, attribute in keys]


def _chosen_lines(text: str, el: ET.Element) -> str:
    """An item's text with only the lines its chosen version, variants and base have. Path of Building's own copy of a unique
    lists every one it can have (Item.lua CheckModLineVariant)."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    props: dict[str, list[str]] = {}
    for ln in lines:
        key, colon, value = ln.partition(":")
        if colon and not ln.startswith("{"):
            props.setdefault(key.strip(), []).append(value.strip())
    versions, variants = len(props.get("Version", [])), len(props.get("Variant", []))
    bases = len(props.get("Base Variant", []))
    if not versions and not variants and not bases:
        return text
    base = _last(props, "Selected Base Variant") or 1
    version = _last(props, "Selected Version") or versions
    main, *others = _selections(props, el)
    picked = {main or variants, *(n for n in others if n)}
    groups = dict(v.split("=", 1) for v in props.get("Selected Variant Group", []) if "=" in v)

    def active(line: str) -> bool:
        tags = dict(_TAG.findall(line)) if line.startswith("{") else {}
        own = _id_list(tags["variant"]) if "variant" in tags else None
        if bases and "base" in tags and base not in _id_list(tags["base"]):
            return False
        if "version" in tags and version not in _id_list(tags["version"]):
            return False
        if "group" in tags:
            return own is not None and any(_int(groups.get(str(g)), 0) in own for g in _id_list(tags["group"]))
        return own is None or bool(own & picked)

    drop = ("Variant:", "Version:", "Selected V", "Selected Alt V", "Has Alt V")
    kept = [re.sub(r"\{(?:variant|version|group|base):[^}]*\}", "", ln) for ln in lines if not ln.startswith(drop) and active(ln)]
    return "\n".join(kept)


def _belt_legacies(text: str, el: ET.Element, lines: list[_ModLine], choices: list[str]) -> list[str] | None:
    """A Mageblood's four Legacies, or None when they can't be told. Path of Building's own copy lists every one it can have and
    has the four as numbers (a line shows one chosen twice only once); another code has them as lines."""
    props: dict[str, list[str]] = {}
    for ln in (text or "").splitlines():
        key, colon, value = ln.strip().partition(":")
        if colon:
            props.setdefault(key, []).append(value.strip())
    if variants := props.get("Variant"):
        found = [variants[n - 1] for n in _selections(props, el)[:BELT_LEGACIES] if 1 <= n <= len(variants)]
        if len(set(found)) < len(found) and (props.get("Allow Duplicate Variants") or [""])[-1] != "true":
            return None  # Path of Building counts one chosen twice only once there: three Legacies, which no belt has
    else:
        found = [m.raw for m in lines if m.raw.startswith("Legacy of ") and not m.flags & _NOT_ITS_ROLLS]
    return found if len(found) == BELT_LEGACIES and all(x in choices for x in found) else None


def _corrupted_values(line: _ModLine) -> str:
    """A line's text with its rolled values multiplied as its corruption did."""
    if line.scale == 1 or line.range is None:
        return line.text
    return re.sub(r"\d+(?:\.\d+)?", lambda m: _fmt(float(m[0]) * line.scale, _decimals(m[0])), line.text)


def _number(value: str, default: float | None) -> float | None:
    """A tag's number, or the default when it isn't one (or no tag's: they are all near 0 to 1)."""
    try:
        number = float(value)
    except ValueError:
        return default
    return number if abs(number) <= 100 else default  # (false for nan too)


def _parse_mod_line(line: str, selected_variant: int | None) -> _ModLine | None:
    """Strip PoB's {tags}; None if the line belongs to a variant that isn't selected."""
    flags: set[str] = set()
    rng: float | None = None
    scale = 1.0
    keep = True

    def tag(match: re.Match) -> str:
        nonlocal rng, scale, keep
        key, value = match.group(1), match.group(2)
        if key == "variant" and selected_variant is not None:
            if selected_variant not in _id_list(value):
                keep = False
        elif key == "range":
            rng = _number(value, rng)
        elif key == "corruptedRange":
            scale = _number(value, scale)
        elif key in _LINE_FLAGS:
            flags.add(key)
        elif key == "tags" and value:
            flags.add("tags")
        return ""

    text = _TAG.sub(tag, line)
    if not keep:
        return None

    def suffix(match: re.Match) -> str:
        if match.group(1) in _LINE_FLAGS:
            flags.add(match.group(1))
            return ""
        return match.group(0)

    text = _FLAG_SUFFIX.sub(suffix, text)
    # "Bonded: ..." is display text for a rune's bonus, not a modifier (PoB skips it too).
    if text.startswith("Bonded:"):
        return None
    # Advanced copy format: "25(20-30)% increased ..." -> "25% increased ..."
    text = _ADVANCED_VALUE.sub(lambda m: m.group(1), text).strip()
    if not text:
        return None
    return _ModLine(text=text, flags=flags, range=rng, implicit=False, scale=scale)


# Lines of a unique that aren't its own rolls
_NOT_ITS_ROLLS = {"enchant", "rune", "disabled", "crafted", "custom", "fractured", "desecrated", "mutated"}
_WRAPPED = 3  # lines of a code one line of a unique can take
_APART = 5  # how far from its start the rest of a wrapped line can be
_MAX_LINES = 64  # lines of a unique looked through for its rolls


def _singular(text: str) -> str:
    """Words without a plural's "s": the game writes "2 Charm Slots" for "(1-2) Charm Slot"."""
    return re.sub(r"\b([A-Za-z]{3,})s\b", r"\1", text)


def _words(line: str) -> str:
    """A line's words, whatever its numbers."""
    return _singular(re.sub(r"[+-]?\d+(?:\.\d+)?", "#", re.sub(r"[+-]?\(-?[\d.]+--?[\d.]+\)", "#", " ".join(line.split()))))


@cache
def _written_out(line: str) -> tuple[re.Pattern[str], tuple[tuple[float, float], ...]]:
    """What a unique's line looks like with plain numbers in place of its ranges, and those ranges (as the number shown:
    "-(5-10)" shows -5 to -10)."""
    line, pattern, ranges, end = _singular(line), "", [], 0
    for m in _RANGE.finditer(line):
        sign, lo, hi = m.group(1), _num(m.group(2)), _num(m.group(3))
        pattern += re.escape(line[end:m.start()]) + r"([+-]?\d+(?:\.\d+)?)"
        ranges.append((-lo, -hi) if sign == "-" else (lo, hi))
        end = m.end()
    return re.compile(pattern + re.escape(line[end:])), tuple(ranges)


def _number_in(line: str, text: str, singular: str | None = None) -> tuple[str, ...] | None:
    """The numbers `text` has in place of the ranges of `line`, or None when it's another line. A range that goes below zero says
    it the other way round there: "(-15-15)% reduced" shows -9 as "9% increased"."""
    pattern, ranges = _written_out(line)
    if found := pattern.fullmatch(singular if singular is not None else _singular(text)):
        return found.groups()
    if len(ranges) == 1 and min(ranges[0]) < 0 < max(ranges[0]):
        for a, b in (("increased", "reduced"), ("reduced", "increased"), ("faster", "slower"), ("slower", "faster")):
            if b in line and a in text and (found := pattern.fullmatch(_singular(text.replace(a, b, 1)))):
                return (_fmt(-_num(found[1]), _decimals(found[1])),)
    return None


def _spans(lines: list[_ModLine]) -> list[tuple[list[int], list[_ModLine]]]:
    """Every place a line of a unique can be: one to a few lines in a row. Path of Building's own copy can have the two halves of a
    wrapped one the other way round ("enemy affected by Abyssal Wasting" first) or apart (two starts, then their ends): the
    nearest first."""
    out = [(list(range(i, i + n)), lines[i:i + n]) for i in range(len(lines)) for n in range(1, min(_WRAPPED, len(lines) - i) + 1)]
    low = [m.raw.lstrip()[:1].islower() for m in lines]
    apart = [(abs(i - k), i, k) for i in range(len(lines)) if low[i]
             for k in range(max(0, i - _APART), min(len(lines), i + _APART + 1)) if not low[k] and k != i - 1]
    return out + [([i, k], [lines[k], lines[i]]) for _, i, k in sorted(apart)]


def _rolls_of(line: str, lines: list[_ModLine], plain: bool, raised: bool = False) -> list[tuple[float, float, list[int]]]:
    """Where `line` of a unique (with its ranges) can be on the item whose `lines` these are: how far outside its range the
    number is (0: inside; 1: a whole range away), the roll, 0 to 1, and which of the lines it takes (a long one can be on more
    than one). With a range tag the number is the tag's; `plain`: written out, it's worked out from the numbers. Path of Building
    has one roll for the line, so with two ranges each counts by its width: the sum of the numbers stays, and with it the
    average hit of "Adds 1 to 10". `raised`: the item has a catalyst, so a number written out without the line's tags
    can be raised already: not used, and neither is one whose rows are apart: another line can have the same
    half."""
    out = []
    for at, part in _spans(lines):
        text = " ".join(" ".join(m.raw for m in part).split())
        widths = [1.0]
        if text == line:
            if plain or part[0].range is None or not math.isfinite(part[0].range):
                continue
            rolls = [part[0].range]
        elif plain and at == list(range(at[0], at[0] + len(at))) and not (raised and "tags" not in part[0].flags) and (found := _number_in(line, " ".join(" ".join(m.text for m in part).split()))):
            ranges = _written_out(line)[1]
            rolls = [(_num(x) - lo) / (hi - lo) if hi != lo else 0.5 for x, (lo, hi) in zip(found, ranges)]
            widths = [abs(hi - lo) for lo, hi in ranges] if any(hi != lo for lo, hi in ranges) else [1.0] * len(ranges)
        else:
            continue
        kept = [min(1.0, max(0.0, r)) for r in rolls]
        outside = max(abs(a - b) for a, b in zip(kept, rolls))
        if outside > 1e-6 and text != line and any(m.range is not None and m.raw != m.text for m in part):
            continue  # rolled in another range, and past the end of this one: the average
        out.append((outside if outside > 1e-6 else 0.0, round(sum(r * w for r, w in zip(kept, widths)) / sum(widths), 6), at))
    return out


def _texts(lines: list[_ModLine]) -> list[tuple[list[int], str, str, str]]:
    """Every place a line can be on an item (_spans): its text there, without plurals, and its words. Worked out once an item: a
    unique can have a hundred lines to look for."""
    texts = ((at, " ".join(" ".join(m.raw for m in part).split())) for at, part in _spans(lines))
    return [(at, text, _singular(text), _words(text)) for at, text in texts]


@cache
def _known(line: str) -> tuple[str, str]:
    """A line of the data without plurals, and its words."""
    return _singular(line), _words(line)


def _where(line: str, texts: list[tuple[list[int], str, str, str]]) -> list[tuple[float, list[int]]]:
    """Where `line` of a unique can be on the item with these `texts` (_texts), and how far off it is: 0 the same text or a number in
    its range, else how far outside (1: a whole range away), 2 with other numbers in the text's ranges."""
    out = []
    alone, words = _known(line)
    for at, text, singular, its_words in texts:
        off = None
        if singular == alone:
            off = 0.0
        elif found := _number_in(line, text, singular):
            off = max((max(lo - x, x - hi, 0.0) / ((hi - lo) or 1.0) for x, (lo, hi) in
                       ((_num(v), sorted(r)) for v, r in zip(found, _written_out(line)[1]))), default=0.0)
        elif its_words == words and _RANGE.search(line) and _RANGE.search(text):
            off = 2.0
        if off is not None:
            out.append((off, at))
    return sorted(out, key=lambda x: x[0])


def _own_text(lines: list[_ModLine]) -> list[_ModLine]:
    """The lines worth looking through for a unique's own: not one far longer than any it can have, or with a number no line has."""
    return [m for m in lines if len(m.raw) <= MAX_MOD_CHARS and not re.search(r"\d{12}", m.raw)][:_MAX_LINES]


def _kind(name: str) -> str:
    """What a choice is, whatever its version: "Life (Pre 0.4.0)" is Life; "" for one that is only a version ("Current")."""
    return "" if re.match(r"Current$|Pre |\d", name) else re.sub(r" \(Pre [^)]*\)$", "", name)


def _width(lines: list[str]) -> float:
    return sum(abs(hi - lo) for x in lines for lo, hi in _written_out(x)[1])


def _said_picks(text: str, el: ET.Element) -> set[str]:
    """The choices Path of Building's own copy of a unique says it has, by name. Only to choose between lines that fit equally: it can
    put a line of another choice with one of these (it reads two rows as one)."""
    props: dict[str, list[str]] = {}
    for ln in (text or "").splitlines():
        key, colon, value = ln.strip().partition(":")
        if colon:
            props.setdefault(key, []).append(value.strip())
    names = props.get("Variant", [])
    return {names[n - 1] for n in _selections(props, el) if n and 1 <= n <= len(names)} if names else set()


def _own_picks(lines: list[_ModLine], choices: list[dict], said: Collection[str] = ()) -> tuple[list[str], int] | None:
    """Which of the lines a unique can have (data/uniques.json: picks) the item with these `lines` has, by name in the order of the
    data ("None" for one that isn't there), and how many it should have more. None when it has none of them. `said`: those
    the code names (_said_picks), before others that fit as well."""
    lines = _own_text([m for m in lines if not m.flags & (_NOT_ITS_ROLLS - {"desecrated"})])
    texts = _texts(lines)
    places = {x: _where(x, texts) for choice in choices for option in choice["from"] for x in option["lines"]}
    options = [(c, i, option["name"],  # (codes can leave out the skill an item grants)
                [x for x in option["lines"] if not x.startswith("Grants Skill:")] or option["lines"])
               for c, choice in enumerate(choices) for i, option in enumerate(choice["from"]) if option["lines"]]
    homes = Counter(name for _, _, name, _ in options)
    out: list[list[str]] = [[] for _ in choices]
    taken: set[int] = set()
    # of its lines, and of its versions (Morior Invictus: three lines and one version; The Vertex: one of either)
    room = [(n, 1) if n == 1 or not any(not _kind(x["name"]) for x in choice["from"]) else (n - 1, 1)
            for choice in choices for n in [choice["count"]]]
    while True:  # the best fit for lines not taken yet, until none fits
        best = None
        for c, i, name, need in options:
            if len(out[c]) >= room[c][not _kind(name)] + sum(bool(_kind(x)) != bool(_kind(name)) for x in out[c]) or any(
                    _kind(name) == _kind(x) for names in out for x in names):
                continue
            used, off = set(taken), 0.0
            for line in need:
                at = next(((o, w) for o, w in places[line] if not used.intersection(w)), None)
                if at is None:
                    break
                used.update(at[1])
                off = max(off, at[0])
            else:
                # one with a single place to go first (The Unborn Lich: a line can be its third or its fourth)
                key = (off, name not in said, homes[name], -len(need), _width(need), -i, c)
                if best is None or key < best[0]:
                    best = key, c, name, used
        if best is None:
            break
        out[best[1]].append(best[2])
        taken = best[3]
    empty = [any(not x["lines"] for x in choice["from"]) for choice in choices]
    if not any(empty) and not any(out):
        return None
    missing = sum(choice["count"] - len(names) for choice, names, may in zip(choices, out, empty) if not may)
    for choice, names in zip(choices, out):
        names += [next((x["name"] for x in choice["from"] if not x["lines"]), "None")] * (choice["count"] - len(names))
    return [x for names in out for x in names], missing


def _picked_lines(choices: list[dict], names: list[str]) -> list[dict]:
    """The options with these names (_own_picks), in order."""
    left, out = list(names), []
    for choice in choices:
        by_name = {x["name"]: x for x in choice["from"]}
        out += [by_name.get(left.pop(0), {"lines": []}) for _ in range(choice["count"])]
    return out


def _resolve_magic_base(name: str) -> str | None:
    """The base type inside a magic/normal item's name ('Hale Sapphire Ring of the Whale')."""
    bases = _item_bases()
    if name in bases:
        return name
    best = None
    for base in bases:
        if base in name and (best is None or len(base) > len(best)):
            best = base
    return best


# ---------------------------------------------------------------------------
# The importer
# ---------------------------------------------------------------------------


def _int(value: str | None, default: int) -> int:
    try:
        return int(float(value)) if value not in (None, "", "nil") else default
    except (TypeError, ValueError, OverflowError):
        return default


def _ids(text: str | None) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", text or "")]


def _pick(parent: ET.Element | None, tag: str, active: str | None) -> ET.Element | None:
    """The child <tag id=active>, else the first one."""
    if parent is None:
        return None
    children = parent.findall(tag)
    for child in children:
        if active is not None and child.get("id") == active:
            return child
    return children[0] if children else None


def _older_tree(version: str | None, current: str | None) -> bool:
    """Whether tree version `version` ("0_3") comes before `current` ("1_0")."""
    nums = [tuple(int(x) for x in v.split("_")) if v and re.fullmatch(r"\d+(_\d+)*", v) else None
            for v in (version, current)]
    return bool(nums[0] and nums[1] and nums[0] < nums[1])


class _Importer:
    def __init__(self, root: ET.Element, known_nodes: KnownNodes = None) -> None:
        self.root = root
        self._known_nodes = known_nodes
        self.warnings: list[str] = []
        self.dropped_items: list[str] = []
        self.runes: dict[str, list[str]] = {}  # the build's own runes and soul cores, by slot
        self.catalysts: list[dict[str, Any]] = []  # its amulet's and rings' catalysts (CandidateBuild.catalysts)
        self.unique_rolls: dict[str, dict[str, Any]] = {}  # how its uniques rolled, by slot (CandidateBuild.unique_rolls)
        self._main_elsewhere = False  # the main skill is used only in the build's other weapon set

    @cached_property
    def known_nodes(self) -> frozenset[int] | None:
        """The engine's node ids, asked for the first time they're needed. An empty set would drop every node:
        no list means no check."""
        given = self._known_nodes() if callable(self._known_nodes) else self._known_nodes
        return frozenset(given) if given else None

    def warn(self, message: str, first: bool = False) -> None:
        message = " ".join(message.split())
        if message not in self.warnings:
            self.warnings.insert(0 if first else len(self.warnings), message)

    # -- top level -----------------------------------------------------------

    def run(self) -> ImportResult:
        build_el = self.root.find("Build")
        if build_el is None:
            raise PobImportError("build XML has no <Build> element")
        class_name = (build_el.get("className") or "").strip()
        if not class_name or class_name == "None":
            raise PobImportError("build has no class")
        ascendancy = (build_el.get("ascendClassName") or "").strip()
        if ascendancy in ("", "None", "nil"):
            ascendancy = None
        classes = _classes()
        if classes and class_name not in classes:
            self.warn(f"class '{class_name}' is not in Exalt Engine's game data")
        elif ascendancy and classes and ascendancy not in classes.get(class_name, []):
            self.warn(f"ascendancy '{ascendancy}' is not in Exalt Engine's game data for {class_name}")
        level = max(1, min(100, _int(build_el.get("level"), 90)))
        for tag, what in (("Spectre", "spectres"), ("BeastCompanion", "beast companions")):
            if build_el.find(tag) is not None:
                self.warn(f"{what} chosen in PoB are not kept")

        item_set, weapon_set = self._item_set()
        items = self._items(item_set)
        main_skill, other_skills = self._skills(_int(build_el.get("mainSocketGroup"), 1), weapon_set)
        # Two weapon sets count only when Path of Building's Full DPS adds a skill used only in the other set:
        # then each skill keeps its sets, and each set its own passives. Otherwise as one set, as before.
        # (not when the main skill itself is used only in the other set: it's scored in this one, so the sets'
        # skills wouldn't be where Path of Building puts them)
        two_sets = (not self._main_elsewhere
                    and any(g.get("full_dps") and g.get("weapon_sets") == [2] for g in other_skills))
        if not two_sets:
            for group in [main_skill, *other_skills]:
                group.pop("full_dps", None)
                group.pop("weapon_sets", None)
        passives, asc_nodes, (attribute, attribute_split), tree_info = self._tree(ascendancy, weapon_set, two_sets, items)
        config = self._config()

        name = " ".join(x for x in (main_skill["name"], ascendancy or class_name) if x)[:100]
        data: dict[str, Any] = {
            "name": name,
            "class": class_name,
            "ascendancy": ascendancy,
            "level": level,
            "main_skill": main_skill,
            "other_skills": other_skills,
            "passives": passives,
            "ascendancy_nodes": asc_nodes,
            "attribute_preference": attribute,
            "attribute_split": attribute_split,
            "items": items,
            "config": config,
            "runes": self.runes or None,
            "why": IMPORTED_WHY,
            "weapon_set": 2 if weapon_set == 2 else None,
            "set1_passives": tree_info["set1"],
            "set2_passives": tree_info["set2"],
            "path_jewels": tree_info["path_jewels"],
            "tree_jewels": tree_info["tree_jewels"],
            "catalysts": self.catalysts,
            "unique_rolls": list(self.unique_rolls.values())[:MAX_ITEMS],
        }
        try:
            candidate = CandidateBuild.model_validate(data)
        except ValueError as exc:  # pydantic ValidationError is a ValueError
            raise PobImportError(f"the imported build does not fit the build format: {exc}") from exc
        build = candidate.model_dump(mode="json", by_alias=True, exclude_none=True)
        for item in build["items"]:  # a unique is just its name; drop the empty rare fields
            for key in ("implicits", "mods"):
                if not item.get(key):
                    item.pop(key, None)

        summary = {
            "class": class_name,
            "ascendancy": ascendancy,
            "level": level,
            "main_skill": main_skill["name"],
            "supports": [s if isinstance(s, str) else s["name"] for s in main_skill.get("supports", [])],
            "other_skill_groups": len(other_skills),
            "passive_nodes": len(passives),
            "ascendancy_nodes": len(asc_nodes),
            "keystones": tree_info["keystones"],
            "notables": tree_info["notables"],
            "tree_version": tree_info["tree_version"],
            "items": len(items),
            "runes": sum(len(v) for v in self.runes.values()),
            "config_keys": len(config),
            "warnings": len(self.warnings),
        }
        return ImportResult(build=build, warnings=list(self.warnings), summary=summary)

    # -- tree ------------------------------------------------------------------

    def _tree(self, ascendancy: str | None, weapon_set: int, two_sets: bool = False,
              items: Collection[dict] = ()) -> tuple[list[int | str], list[int | str], tuple[str | None, dict[str, int] | None], dict]:
        tree_el = self.root.find("Tree")
        specs = tree_el.findall("Spec") if tree_el is not None else []
        info: dict[str, Any] = {"keystones": [], "notables": 0, "tree_version": None, "set1": [], "set2": [],
                                "path_jewels": [], "tree_jewels": []}
        if not specs:
            self.warn("the build has no passive tree")
            return [], [], (None, None), info
        active = _int(tree_el.get("activeSpec"), 1)
        spec = specs[active - 1] if 1 <= active <= len(specs) else specs[0]
        if len(specs) > 1:
            self.warn(f"the build has {len(specs)} passive trees; imported the active one ('{spec.get('title') or active}')")
        tree_version = spec.get("treeVersion")
        info["tree_version"] = tree_version
        current = _meta().get("treeVersion")
        if tree_version and current and tree_version != current:
            self.warn(f"tree version {tree_version} differs from the engine's {current}; node ids may have moved")
        older_tree = _older_tree(tree_version, current)
        not_in_tree: list[int] = []

        def known_only(ids: list[int]) -> list[int]:
            # nodes this Path of Building doesn't have can't be allocated: leave them out, once each
            if not ids or self.known_nodes is None:
                return ids
            not_in_tree.extend(n for n in ids if n not in self.known_nodes and n not in not_in_tree)
            return [n for n in ids if n in self.known_nodes]

        all_nodes = _ids(spec.get("nodes"))
        nodes = known_only(all_nodes)
        if not all_nodes and spec.find("URL") is not None:
            self.warn("the passive tree is only stored as a URL (old PoB format) and is not imported")
        if spec.get("masteryEffects"):
            self.warn("mastery choices are not kept")
        secondary = spec.get("secondaryAscendClassId")
        if secondary not in (None, "", "nil", "0"):
            self.warn("a second (bloodline) ascendancy is not kept")

        # Weapon-set passives: keep the active set's as ordinary passives, drop the other sets'. A build whose
        # Full DPS uses both sets keeps both: the active set's (our set 1) and the other one's (our set 2).
        own_set: list[int] = []
        other_set: set[int] = set()
        second: list[int] = []
        partner = 2 if weapon_set == 1 else 1
        for child in spec:
            m = re.match(r"^WeaponSet(\d)$", child.tag)
            if not m:
                continue
            ids = known_only(_ids(child.get("nodes")))
            if int(m.group(1)) == weapon_set:
                own_set += [n for n in ids if n not in own_set]
            else:
                other_set.update(ids)
                if two_sets and int(m.group(1)) == partner:
                    second += [n for n in ids if n not in second]
        if len(not_in_tree) > MAX_UNKNOWN_NODES:
            raise PobImportError(
                f"{len(not_in_tree)} of this build's passive nodes aren't in Exalt Engine's Path of Building: "
                + ("its passive tree is too old to read" if older_tree else
                   "the code was made with a newer Path of Building, and Exalt Engine needs an update to read it"))
        if not_in_tree:
            many = len(not_in_tree) > 1
            # first in the list: it is about the whole build, and Improve shows only the first warnings
            # an older tree than the engine's lost these nodes since; otherwise the code is from a newer PoB
            # (the tree version can't tell: Path of Building 0.26.0 and 0.27.0 both call theirs 1_0)
            why = ("they were taken out of the passive tree since this build's tree version" if older_tree else
                   "the code comes from a newer Path of Building, whose quest-reward nodes can give spirit, life or "
                   "resistances")
            self.warn(f"{len(not_in_tree)} passive {'nodes' if many else 'node'} {'aren' if many else 'isn'}'t in "
                      f"Exalt Engine's Path of Building, so {'they are' if many else 'it is'} not kept: {why}. The "
                      f"build scores without {'them' if many else 'it'}, so its starting numbers may be a little low",
                      first=True)
        # campaign quest rewards aren't part of the build format: every build is scored with the usual ones
        # (lua/quest_rewards.lua), so an imported build and a new one are compared alike
        quest = {q["id"]: q for q in _meta().get("questNodes") or []}
        own_quest = [quest[n] for n in dict.fromkeys([*nodes, *own_set, *sorted(other_set)]) if n in quest]
        nodes = [n for n in nodes if n not in quest]
        own_set = [n for n in own_set if n not in quest]
        second = [n for n in second if n not in quest]
        other_set -= quest.keys()
        if own_quest:
            extra = [q["name"] for q in own_quest if not q["usual"]]
            if extra or len(own_quest) < sum(q["usual"] for q in quest.values()):
                self.warn("this build is scored with the usual campaign quest rewards (Spirit, life, mana and "
                          "resistances), not its own choice of them"
                          + (f"; not kept: {', '.join(extra)}" if extra else ""))
        paid = sum(not _is_mastery(n) for n in own_set)
        if paid and two_sets:
            self.warn(f"{paid} weapon-set {weapon_set} passives are kept for this set's skills")
        elif paid:
            self.warn(f"{paid} weapon-set {weapon_set} passives are kept as ordinary passives (they cost main-tree points)")
        nodes = [n for n in nodes if n not in other_set]
        if second:
            known = _passives()
            second = [n for n in second if _is_mastery(n) or not (known.get(n) or {}).get("ascendancy")][:MAX_SET_PASSIVES]
        dropped = len(other_set) - len(second)
        if second:
            self.warn(f"{len(second)} weapon-set {partner} passives are kept for its own skills (Full DPS)")
        if dropped:
            self.warn(f"{dropped} passives of the other weapon set are not kept")

        overrides = spec.find("Overrides")
        attribute, split = None, None
        choices: dict[int, str] = {}  # choice passive id -> its option, asked for as "<passive>: <option>"
        attribute_ids: dict[str, set[int]] = {"strength": set(), "dexterity": set(), "intelligence": set()}
        if overrides is not None:
            unknown = []
            for v in overrides.findall("VariantOverride"):
                node_id, effect_id = _int(v.get("nodeId"), 0), _int(v.get("effectId"), 0)
                entry = _passives().get(node_id) or {}
                option = next((o for o in entry.get("options") or [] if o.get("effect_id") == effect_id), None)
                if option and (node_id in nodes or node_id in second):
                    choices[node_id] = option["ask_as"]
                elif node_id in nodes or node_id in second:
                    unknown.append(str(node_id))
            if unknown:
                self.warn(f"choice passives ({', '.join(unknown)}) have options this tree doesn't know: they get "
                          "Path of Building's first option")
            for attr_el in overrides.findall("AttributeOverride"):
                for key, attr in (("strNodes", "strength"), ("dexNodes", "dexterity"), ("intNodes", "intelligence")):
                    attribute_ids[attr].update(_ids(attr_el.get(key)))
                if attr_el.find("other") is not None:
                    self.warn("special attribute node choices are not kept")

        if two_sets:
            # each set's passives as `passives` asks for them (a choice passive with its option)
            info["set1"] = [choices.get(n, n) for n in own_set if n in nodes][:MAX_SET_PASSIVES]
            info["set2"] = [choices.get(n, n) for n in second]
            set2_attrs = {a for a, ids in attribute_ids.items() if ids & set(second)}
        data = _passives()
        asc_nodes: list[int | str] = []
        passives: list[int | str] = []
        for node in nodes:
            entry = data.get(node)
            ref: int | str = choices.get(node, node)  # a choice passive is asked for with its option
            if entry and entry.get("ascendancy"):
                if ascendancy and entry["ascendancy"] != ascendancy:
                    self.warn(f"ascendancy node '{entry['name']}' ({entry['ascendancy']}) is not kept")
                    continue
                if len(asc_nodes) < MAX_ASCENDANCY_NODES:
                    asc_nodes.append(ref)
                    continue
            passives.append(ref)
            if entry and entry.get("type") == "Keystone":
                info["keystones"].append(entry["name"])
            elif entry and entry.get("type") == "Notable":
                info["notables"] += 1
        # Keystones and notables first, so the list reads as the build's choices.
        rank = {"Keystone": 0, "Notable": 1}
        passives.sort(key=lambda n: (rank.get((data.get(n) or {}).get("type"), 2), 0, n, "") if isinstance(n, int)
                      else (0, 1, 0, n))  # a choice passive's option first: it's a choice
        if len(passives) > MAX_PASSIVES:
            self.warn(f"{len(passives) - MAX_PASSIVES} passive nodes over the format's limit of {MAX_PASSIVES} are not kept")
            passives = passives[:MAX_PASSIVES]
        # what the kept attribute passives give: the most common attribute, and how many give each of the
        # others (every one gives +5, so which gives what doesn't change the numbers)
        kept = set(passives) | set(asc_nodes)
        chosen = {a: len(ids & kept) for a, ids in attribute_ids.items() if ids & kept}
        if chosen:
            attribute = max(chosen, key=lambda k: chosen[k])
            split = {k: v for k, v in chosen.items() if k != attribute} or None
        if two_sets and set2_attrs - {attribute or "strength"}:
            self.warn(f"weapon set {partner}'s attribute passives all give {attribute or 'strength'} here (in Path of "
                      "Building some give another), so its Full DPS can differ a little")

        self._jewels(spec, kept, items, info)
        return passives, asc_nodes, (attribute, split), info

    def _jewels(self, spec: ET.Element, taken: set, items: Collection[dict], info: dict[str, Any]) -> None:
        """The build's tree jewels: the two that open passives (path_jewels), and the others as rolled (tree_jewels). One
        whose socket the tree doesn't take is kept only when something kept grants sockets: which, the engine works out."""
        holder = spec.find("Sockets")
        found: list[tuple[int, str]] = []
        for socket in holder.findall("Socket") if holder is not None else []:
            item_id = socket.get("itemId")
            if item_id and item_id != "0":
                found.append((_int(socket.get("nodeId"), 0), item_id))
        lost: dict[str, list[str]] = {}
        jewels: list[tuple[int, dict]] = []
        used: set[int] = set()
        for node, item_id in found:
            if node in used:
                continue
            if node in taken and self._path_jewel(item_id, node, info["path_jewels"]):
                used.add(node)
                continue
            jewel, why = self._tree_jewel(item_id, node)
            if jewel is None:
                lost.setdefault(why, []).append(self._item_label(item_id))
                continue
            used.add(node)
            jewels.append((node, jewel))
        grants = any(_GRANTS_SOCKETS.match(line) for node, j in jewels if node in taken for line in j["lines"])
        passives = {_loose(p["name"]) for p in _passives().values()}
        for item in items:
            for line in [*item.get("implicits", []), *item.get("mods", [])]:
                granted = _ALLOCATES.match(line)
                grants = grants or bool(granted and _loose(granted[1]) not in passives)
        for node, jewel in jewels:
            name = f"'{jewel.get('name') or jewel['base']}'"
            if node not in taken and not grants:
                lost.setdefault("their sockets aren't taken in the tree, or what grants them isn't kept", []).append(name)
            elif len(info["tree_jewels"]) >= MAX_TREE_JEWELS:
                lost.setdefault(f"more than {MAX_TREE_JEWELS} jewels", []).append(name)
            else:
                info["tree_jewels"].append(jewel)
        if info["tree_jewels"]:
            names = ", ".join(j.get("name") or f"a {j['rarity'].lower()} {j['base']}" for j in info["tree_jewels"])
            self.warn(f"tree jewels are kept as they rolled: {names}")
        for why, names in lost.items():
            self.warn(f"tree jewels are not kept ({why}): {', '.join(names)}")

    def _tree_jewel(self, item_id: str, node: int) -> tuple[dict | None, str]:
        """One jewel for tree_jewels, or None and why it can't be."""
        el = next((x for x in self.root.findall("Items/Item") if x.get("id") == item_id), None)
        item = _parse_item(_chosen_lines(el.text or "", el), None) if el is not None else None
        if item is None:
            return None, "they have no text"
        out: dict[str, Any] = {"socket": node, "rarity": "UNIQUE" if item.rarity == "RELIC" else item.rarity}
        if out["rarity"] == "UNIQUE":
            known = _uniques().get(_loose(item.name))
            if not known or known.get("itemType") != "Jewel":
                return None, "Exalt Engine's data has no such unique"
            out.update(name=known["name"], base=item.base or known.get("base"))
        elif out["rarity"] == "RARE":
            out["base"] = item.base
        else:
            out["base"] = _resolve_magic_base(item.name)
        lines = [_corrupted_values(m) for m in item.lines if "disabled" not in m.flags]
        if _NO_PATH_NEEDED.search(" ".join(lines)) or _SPLIT_PERSONALITY.search(" ".join(lines)):
            return None, "they let passives be taken without a path to them"  # (_path_jewel says what that means)
        out["lines"] = [x for x in lines if not _is_zero_line(x) and len(x) <= MAX_MOD_CHARS
                        and not _CONTROL.search(x) and not _ITEM_PROPERTY.match(x)][:MAX_JEWEL_LINES]
        if out["rarity"] not in ("UNIQUE", "RARE", "MAGIC") or not out["base"] or not out["lines"] or "Unidentified" in item.markers:
            return None, "they have no mods to keep"
        bases = _item_bases()  # (a rare's base is a stranger's text until it is one of these)
        if (bases and bases.get(out["base"]) != "Jewel") or _CONTROL.search(out["base"]) or len(out["base"]) > 60:
            return None, "their base isn't known"
        out["corrupted"] = bool(item.markers & {"Corrupted", "Twice Corrupted"})
        if "Twice Corrupted" in item.markers:
            out["twice_corrupted"] = True
        if found := self._catalyst(item, "a tree jewel", out["lines"]):
            kind, quality, shown = found
            if quality > CATALYST_QUALITY:
                self.warn(f"a tree jewel's catalyst quality of {quality}% counts as {CATALYST_QUALITY}%, the most a jewel can have")
            out["catalyst"] = {"kind": kind, "quality": min(quality, CATALYST_QUALITY), **({"shown": shown} if shown else {})}
        return out, ""

    def _catalyst(self, item: _Item, label: str, kept: Collection[str]) -> tuple[str, int, list[str]] | None:
        """An item's catalyst: its kind, its quality, and which of its `kept` lines show the raised value already (the code
        has no tags on them, so Path of Building doesn't raise them)."""
        if "Catalyst" not in item.props:
            return None
        kind = _first(item.props, "Catalyst")
        quality = _int(_first(item.props, "CatalystQuality"), CATALYST_QUALITY)
        if kind not in CATALYST_KINDS:
            self.warn(f"{label}: its catalyst isn't one Exalt Engine knows, so it is not kept")
            return None
        if quality <= 0:
            return None
        # (one entry a line, so an implicit and an explicit with the same text have one each)
        plain = [next((x for x in (_corrupted_values(m), m.text) if x in kept), None) for m in item.lines
                 if not m.flags & {"tags", "disabled", "rune"}]
        shown = [x for x in plain if x and not _ALLOCATES.match(x) and not _ESSENCE_QUALITY.match(x)]
        return kind, quality, shown[:SHOWN_LINES]

    def _slot_catalyst(self, item: _Item, spec: dict, slot: str) -> None:
        """Keep the catalyst of a ring or amulet (CandidateBuild.catalysts)."""
        if slot not in CATALYST_SLOTS:
            return
        self.catalysts = [c for c in self.catalysts if c["slot"] != slot]  # (a code with a slot twice: the last piece is worn)
        found = self._catalyst(item, f"item '{item.name}'", [*spec.get("implicits", []), *spec.get("mods", [])])
        if found is None:
            return
        kind, quality, shown = found
        usual = CATALYST_QUALITY + _BASE_CATALYST_QUALITY.get(item.base or "", 0)
        if "base" in spec and any(_ESSENCE_QUALITY.match(x) for x in spec["mods"]):
            usual += 20
        self.catalysts.append({"slot": slot, "kind": kind, "quality": min(quality, MAX_CATALYST_QUALITY),
                               **({"infused": True} if quality > usual else {}), **({"shown": shown} if shown and "base" in spec else {})})

    def _path_jewel(self, item_id: str, node: int, found: list[dict]) -> bool:
        """Keep a tree jewel that lets passives be taken without a path (added to `found`). One that can't be
        kept is said first: the passives it opens each get a path here, so the tree costs more points."""
        el = next((x for x in self.root.findall("Items/Item") if x.get("id") == item_id), None)
        item = _parse_item(el.text or "", el.get("variant")) if el is not None else None
        if item is None:
            return False
        # the game's own text wraps the effect over two lines; Path of Building's has it on one
        text = " ".join(" ".join(m.text for m in item.lines if "disabled" not in m.flags).split())
        name = next((j for j in PATH_JEWELS if _loose(j) == _loose(item.name)), None)
        of = None
        if name == "From Nothing":
            hits = _FROM_NOTHING.findall(text)
            keystones = {_loose(p["name"]): p["name"] for p in _passives().values() if p.get("type") == "Keystone"}
            of = keystones.get(_loose(hits[0])) if len(hits) == 1 else None
        elif name:
            hits = _SPLIT_PERSONALITY.findall(text)
            of = next((c for c in SPLIT_PERSONALITY_CLASSES if len(hits) == 1 and c.lower() == hits[0].lower()), None)
        if of and not any(j["jewel"] == name for j in found):
            found.append({"jewel": name, "of": of, "socket": node})
            self.warn(f"its {name} jewel ({of}) is kept, only for the passives it opens")
            return True
        if name or _NO_PATH_NEEDED.search(text):
            self.warn(f"{PATH_JEWEL_LOST}: {item.name[:60]} lets passives be taken without a path to them, but it "
                      "can't be kept, so here each of them needs a path and the tree can cost more points than the "
                      "build's own", first=True)
        return False

    # -- items -------------------------------------------------------------------

    def _items_el(self) -> ET.Element | None:
        return self.root.find("Items")

    def _item_label(self, item_id: str) -> str:
        items_el = self._items_el()
        if items_el is not None:
            for el in items_el.findall("Item"):
                if el.get("id") == item_id:
                    parsed = _parse_item(el.text or "", el.get("variant"))
                    if parsed:
                        return f"'{parsed.name}'"
        return f"item {item_id}"

    def _item_set(self) -> tuple[list[tuple[str, ET.Element | None]], int]:
        """[(slot name, slot element)] of the active item set, and its weapon set.

        The weapon set is read as Path of Building reads it (ItemsTab.lua loadWeaponSet): weaponSet, or older
        files' useSecondWeaponSet="true" for set 2. Exalt Engine scores the main weapon slots, so with set 2 in
        use its weapons ("Weapon 1 Swap", "Weapon 2 Swap") take the main slots, before their runes are read,
        and set 1's become the swap gear (kept, not counted). Set 3 isn't supported: nothing moves."""
        items_el = self._items_el()
        if items_el is None:
            return [], 1
        item_set = _pick(items_el, "ItemSet", items_el.get("activeItemSet"))
        holder = item_set if item_set is not None else items_el  # very old builds keep Slots under Items
        raw = (holder.get("weaponSet") or "").strip()
        if raw:  # a set PoB doesn't have (0, 4, 2.7, text) is set 1
            weapon_set = int(raw) if raw in ("1", "2", "3") else 1
        else:
            weapon_set = 2 if holder.get("useSecondWeaponSet") == "true" else 1
        slots = [(el.get("name") or "", el) for el in holder.findall("Slot")]
        if weapon_set == 2:
            swap = {"weapon 1": "Weapon 1 Swap", "weapon 2": "Weapon 2 Swap",
                    "weapon 1 swap": "Weapon 1", "weapon 2 swap": "Weapon 2"}
            armed = any(name.lower() in ("weapon 1 swap", "weapon 2 swap") and el.get("itemId") not in (None, "", "0")
                        for name, el in slots)
            slots = [(swap.get(name.lower(), name), el) for name, el in slots]
            if armed:
                self.warn("This build uses weapon set 2: its set-2 weapons are scored in the main weapon slots, and "
                          "its set-1 weapons are kept as swap gear (not counted).")
            else:
                self.warn("This build uses weapon set 2, which has no weapons, so it's scored unarmed, as Path of "
                          "Building scores it; its set-1 weapons are kept as swap gear (not counted).")
        elif weapon_set == 3:
            # its set-1 weapons are scored, so its set-1 passives go with them (_tree is given set 1)
            self.warn("This build uses weapon set 3, which Exalt Engine doesn't support: its set-1 weapons and "
                      "weapon-set passives are scored, and its set-3 weapons and passives are not kept.")
            weapon_set = 1
        return slots, weapon_set

    def _items(self, slots: list[tuple[str, ET.Element | None]]) -> list[dict]:
        items_el = self._items_el()
        by_id = {el.get("id"): el for el in items_el.findall("Item")} if items_el is not None else {}
        out: list[dict] = []
        active_flasks = []
        picks: dict[str, tuple[list[str], int] | None] = {}  # by item: a code can name one in any number of slots
        for slot_name, slot_el in slots:
            item_id = slot_el.get("itemId") if slot_el is not None else None
            if not item_id or item_id == "0":
                continue
            el = by_id.get(item_id)
            if el is None:
                continue
            parsed = _parse_item(el.text or "", el.get("variant"))
            if parsed is None:
                self.warn(f"item {item_id} in {slot_name} has no text and is not kept")
                continue
            label = parsed.name
            slot = next((s for s in ITEM_SLOTS if s.lower() == slot_name.lower()), None)
            if slot is None:
                self.warn(f"'{label}' in {slot_name} is not kept (the build format has no such slot)")
                continue
            if slot_el is not None and slot_el.get("active") == "true" and slot.startswith(("Flask", "Charm")):
                active_flasks.append(label)
            if len(out) >= MAX_ITEMS:
                self.warn(f"'{label}' is not kept (more than {MAX_ITEMS} items)")
                continue
            chosen = _parse_item(_chosen_lines(el.text or "", el), None) or parsed
            if choices := _uniques().get(_loose(parsed.name), {}).get("legacies") if parsed.rarity in ("UNIQUE", "RELIC") else None:
                parsed.legacies = chosen.legacies = _belt_legacies(el.text or "", el, chosen.lines, choices)
            if choices := _uniques().get(_loose(parsed.name), {}).get("picks") if (  # (_item_spec doesn't keep one that isn't identified)
                    parsed.rarity in ("UNIQUE", "RELIC") and "Unidentified" not in parsed.markers) else None:
                if item_id not in picks:
                    picks[item_id] = _own_picks(chosen.lines, choices, _said_picks(el.text or "", el))
                known = picks[item_id]
                parsed.picks = chosen.picks = known and known[0]
                if known is None:
                    default = [x for c in choices for x in c["default"] if x not in ("Current", "None")]
                    self.warn(f"unique '{label}': which of its lines it has can't be told, so it has Path of Building's default ones "
                              f"({', '.join(default)})")
                elif known[1]:
                    self.warn(f"unique '{label}': {known[1]} of the lines it can have can't be found on it; nothing is counted in {'its' if known[1] == 1 else 'their'} place")
            spec = self._item_spec(parsed, slot)
            if spec is None:
                continue
            out.append(spec)
            self._slot_catalyst(parsed, spec, slot)
            if "unique" in spec:
                self._take_rolls(chosen, spec["unique"], slot)
        if active_flasks:
            self.warn(f"flasks/charms switched on in PoB are not applied: {', '.join(active_flasks)}")
        return out

    def _take_runes(self, item: _Item, slot: str) -> None:
        """The item's socketed runes and soul cores, kept by slot (CandidateBuild.runes): they count in the build
        as imported, and the optimizer fills every socket by its own rule (lua/runes.lua) instead."""
        names = [v.strip() for v in item.props.get("Rune", []) if v.strip() and v.strip() != "None"]
        if not names:
            given = sum(1 for m in item.lines if "rune" in m.flags)
            if given:
                # what runes give, without the runes' names: nothing to put back in the sockets
                self.warn(f"item '{item.name}': {given} line{'s' if given != 1 else ''} its runes give "
                          f"{'are' if given != 1 else 'is'} not kept, as the code doesn't name the runes")
            return
        if slot not in RUNE_SLOTS:
            self.warn(f"item '{item.name}': its runes in {slot} are not kept (only the main weapons and armour take "
                      "runes)")
            return
        if len(names) > MAX_RUNES_PER_ITEM:
            self.warn(f"item '{item.name}': runes past the first {MAX_RUNES_PER_ITEM} are not kept")
            names = names[:MAX_RUNES_PER_ITEM]
        self.runes[slot] = [n[:80] for n in names]
        self.warn("its runes and soul cores count in the build as imported; optimizing it fills every socket by the "
                  "rule every build follows (common runes at the best tier), for a fair comparison")

    def _item_spec(self, item: _Item, slot: str) -> dict | None:
        label = item.name
        if "Unidentified" in item.markers:
            self.warn(f"unidentified item '{label}' in {slot} is not kept")
            return None
        self._take_runes(item, slot)
        if item.rarity in ("UNIQUE", "RELIC"):
            known = _uniques().get(_loose(item.name))
            if known:
                self._unique_notes(item, known["name"], slot)
                return {"unique": known["name"], "slot": slot}
            self.warn(f"unique '{label}' is not in Exalt Engine's data; kept as a rare with the same mods")

        if item.rarity in ("NORMAL", "MAGIC"):
            base = _resolve_magic_base(item.name)
            if base is None:
                guess = re.sub(r" of .*$", "", item.name).strip()
                base = guess
                self.warn(f"item '{label}' in {slot}: base type guessed as '{guess}'")
            name = None
        else:
            base = item.base
            name = item.name
        if not base:
            self.warn(f"item '{label}' in {slot} has no base type and is not kept")
            return None
        bases = _item_bases()
        if bases and base not in bases:
            self.warn(f"item '{label}' in {slot}: base '{base}' is not a known PoB base")

        implicits: list[str] = []
        mods: list[str] = []
        moved = {"rune": 0, "crafted": 0}
        dropped: list[str] = []
        for mod in item.lines:
            text = mod.text
            if "rune" in mod.flags:
                continue  # what a socketed rune gives: the rune itself is kept (self.runes)
            if "disabled" in mod.flags:
                dropped.append(text)
                continue
            if _is_zero_line(text):
                continue
            if len(text) > MAX_MOD_CHARS or _CONTROL.search(text) or _ITEM_PROPERTY.match(text):
                dropped.append(text[:60])
                continue
            if "enchant" in mod.flags:
                moved["rune"] += 1
            if "crafted" in mod.flags:
                moved["crafted"] += 1
            (implicits if mod.implicit else mods).append(text)
        if len(implicits) > MAX_IMPLICITS:
            extra = implicits[MAX_IMPLICITS:]
            implicits = implicits[:MAX_IMPLICITS]
            mods = extra + mods
            self.warn(f"item '{label}': {len(extra)} implicit lines over the limit of {MAX_IMPLICITS} kept as explicit mods")
        if len(mods) > MAX_MODS:
            self.warn(f"item '{label}': {len(mods) - MAX_MODS} mod lines over the limit of {MAX_MODS} are not kept")
            mods = mods[:MAX_MODS]
        if dropped:
            self.warn(f"item '{label}': lines not kept: {'; '.join(dropped)}")
        notes = []
        if moved["rune"]:
            notes.append(f"{moved['rune']} enchant lines kept as implicit mods")
        if moved["crafted"]:
            notes.append(f"{moved['crafted']} crafted lines kept as ordinary mods")
        if notes:
            self.warn(f"item '{label}': " + ", ".join(notes))
        self._property_notes(item, label, bases.get(base))

        spec: dict[str, Any] = {"base": base[:80], "implicits": implicits, "mods": mods, "slot": slot}
        if name and name != base:
            spec["name"] = name[:60]
        return spec

    def _property_notes(self, item: _Item, label: str, kind: str | None) -> None:
        quality = _int(_first(item.props, "Quality"), 0)
        if kind in _QUALITY_TYPES:  # lua/quality.lua
            if quality != 20:
                self.warn(f"item '{label}': quality {quality}% becomes 20%, as every rare weapon and armour piece has here")
        elif quality and kind and kind not in _QUALITY_DOES_NOTHING:
            self.warn(f"item '{label}': quality {quality}% is not kept")
        if "Catalyst" in item.props and kind not in ("Ring", "Amulet"):
            self.warn(f"item '{label}': its catalyst is not kept, so the mods it raises are lower")
        if item.has_versions:
            self.warn(f"item '{label}': versioned or grouped variants are read as written, without choosing a version")

    def _unique_notes(self, item: _Item, name: str, slot: str) -> None:
        if item.variants and item.selected_variant and item.selected_variant != len(item.variants) and not item.legacies and not item.picks:
            chosen = item.variants[item.selected_variant - 1]
            self.warn(f"unique '{name}': the code uses variant '{chosen}'; the import uses PoB's default variant")
        # (its runes are kept by name: self.runes)
        extra = sorted({f for m in item.lines for f in m.flags if not (item.picks and f == "desecrated")} & {"enchant", "crafted", "fractured", "desecrated", "mutated", "custom"})
        corrupted = bool(item.markers & {"Corrupted", "Twice Corrupted"}) or any(m.scale != 1 for m in item.lines)
        if extra or corrupted:
            what = ([f"its {', '.join(extra)} lines"] if extra else []) + (["what corruption gave it"] if corrupted else [])
            self.warn(f"unique '{name}': not kept: {' and '.join(what)} (a unique is imported by name)")
        quality = _int(_first(item.props, "Quality"), 20)
        if quality != 20:
            self.warn(f"unique '{name}': quality {quality}% becomes 20% (PoB's default for uniques)")

    def _take_rolls(self, item: _Item, name: str, slot: str) -> None:
        """Keep how a unique rolled (CandidateBuild.unique_rolls), for the lines the import gives it: those of Exalt Engine's
        data, and for a Mageblood its own Legacies. A line with a range tag is matched by its exact text; one with plain numbers by its words. What isn't found
        stays at the average."""
        known = _uniques()[_loose(name)]
        self.unique_rolls.pop(slot, None)  # (a code with a slot twice: the last piece is worn)
        its_lines = [*known.get("implicits", []), *known.get("mods", [])]
        if item.legacies:  # its own instead of the default four
            its_lines = [x for x in its_lines if x not in known["legacies"]] + item.legacies
        raised: set[str] = set()  # lines the unique itself makes stronger: their numbers written out aren't the rolls
        if item.picks:
            for option in _picked_lines(known["picks"], [x for c in known["picks"] for x in c["default"]]):
                for x in option["lines"]:
                    its_lines.remove(x)
            for option in _picked_lines(known["picks"], item.picks):
                its_lines += option["lines"]
                raised.update(option["lines"] if option.get("desecrated") else [])
        rolling = [x for x in its_lines if _RANGE.search(x) and len(x) <= MAX_MOD_CHARS]
        lines = _own_text([m for m in item.lines if not m.flags & (_NOT_ITS_ROLLS - ({"desecrated"} if raised else set()))])
        taken: set[int] = set()
        for fixed in its_lines:  # one that doesn't roll can have the same words
            if not _RANGE.search(fixed):
                taken.update([k for k, m in enumerate(lines) if k not in taken and m.raw == fixed][:1])
        found: dict[int, float] = {}
        moved = []
        for plain in (False, True):
            # those inside their range first, then the nearest to it
            can = [(outside, i, used, roll) for i, line in enumerate(rolling) if i not in found and not (plain and line in raised)
                   for outside, roll, used in _rolls_of(line, lines, plain, "Catalyst" in item.props)]
            for outside, i, used, roll in sorted(can):
                if i not in found and not taken.intersection(used):
                    found[i] = roll
                    taken.update(used)
                    if outside:
                        moved.append(rolling[i])
        said = lambda xs: "; ".join(f"'{x[:80]}'" for x in xs[:4]) + (f" and {len(xs) - 4} more" if len(xs) > 4 else "")  # noqa: E731
        if moved:
            self.warn(f"unique '{name}': a roll outside its range counts as the nearest end of it: {said(moved)}")
        words = {_words(x) for x in its_lines}
        there = set()  # the import's lines the code has too, whatever their numbers
        for at, part in _spans(lines):
            if (text := _words(" ".join(m.raw for m in part))) in words:
                there.add(text)
                taken.update(at)
        missing = [x for x in its_lines if not _RANGE.search(x) and _words(x) not in there
                   and not x.startswith("Grants Skill:")]  # (codes can leave out what the base grants)
        if missing := missing + [x for i, x in enumerate(rolling) if i not in found]:
            self.warn(f"unique '{name}': the import's version of it has these lines, which the code's doesn't have like this (another "
                      f"version of the unique, or another range), so they count as that version has them, at average rolls where "
                      f"they roll: {said(missing)}")
        if extra := [m.text for k, m in enumerate(lines) if k not in taken and not _is_zero_line(m.text)]:
            self.warn(f"unique '{name}': these lines of the code's aren't in the import's version of it and are left out: {said(extra)}")
        if found or item.legacies or item.picks:
            self.unique_rolls[slot] = {"unique": name, "slot": slot, "legacies": item.legacies, "picks": item.picks, "rolls": [
                {"line": rolling[i], "roll": found[i]} for i in sorted(found)][:MAX_UNIQUE_ROLLS]}

    # -- skills ------------------------------------------------------------------

    def _gem(self, el: ET.Element) -> dict | None:
        skill_id = el.get("skillId") or ""
        gem_id = el.get("gemId") or ""
        name, support = _gem_names().get(skill_id, (None, None))
        if name is None:
            name = (el.get("nameSpec") or "").strip()
            support = skill_id.startswith("Support") or "SupportGem" in gem_id or name.endswith(" Support")
        if not name:
            return None
        try:
            name = _gem_name(name)
        except ValueError:
            self.warn(f"gem '{name[:80]}' has a name the build format cannot hold and is not kept")
            return None
        level = max(1, _int(el.get("level"), 1 if support else 20))
        quality = max(0, _int(el.get("quality"), 0))
        corrupted = None
        if el.get("corrupted") == "true":  # (corruptLevel can be there, as 0 or "nil", on a gem that isn't)
            corrupted = max(-2, min(2, _int(el.get("corruptLevel"), 0)))
            if corrupted == 0 and level == GEM_LEVEL_IN_PLAY + 1:  # an older code's level 21, the same gem
                level, corrupted = GEM_LEVEL_IN_PLAY, 1
        most = GEM_QUALITY_IN_PLAY if corrupted is None else CORRUPTED_GEM_QUALITY
        if level > GEM_LEVEL_IN_PLAY or quality > most:
            self.warn(f"{name} level {level} quality {quality}% is set to at most level {GEM_LEVEL_IN_PLAY} quality {most}%")
        return {
            **({"corrupted": corrupted} if corrupted is not None else {}),
            "name": name,
            "level": min(level, GEM_LEVEL_IN_PLAY),
            "quality": min(quality, most),
            "support": bool(support),
            "el": el,
        }

    @staticmethod
    def _group_sets(el: ET.Element, weapon_set: int) -> list[int] | None:
        """The weapon sets a skill group is used in, renumbered so the build's active set is 1 and its partner
        2 (SkillsTab.lua reads set1/set2/set3 the same way: missing means used); [] for set 3 only."""
        def used(n: int) -> bool:
            value = el.get(f"set{n}")
            if n == 3 and value is None:
                return el.get("set1") != "false" and el.get("set2") != "false"
            return value != "false"
        active = 1 if weapon_set == 3 else weapon_set  # set 3 is scored as set 1
        partner = 2 if active == 1 else 1
        sets = [ours for ours, theirs in ((1, active), (2, partner)) if used(theirs)]
        return None if sets == [1, 2] else sets

    def _skills(self, main_index: int, weapon_set: int = 1) -> tuple[dict, list[dict]]:
        skills_el = self.root.find("Skills")
        if skills_el is None:
            raise PobImportError("the build has no skills")
        skill_set = _pick(skills_el, "SkillSet", skills_el.get("activeSkillSet"))
        holder = skill_set if skill_set is not None else skills_el
        groups = [g for g in holder.findall("Skill") if g.get("removed") != "true"]
        if not groups:
            raise PobImportError("the build has no skill groups")

        parsed = []
        disabled_gems: list[str] = []
        for g in groups:
            gems = []
            for gem_el in g.findall("Gem"):
                gem = self._gem(gem_el)
                if gem is None:
                    continue
                if gem_el.get("enabled") == "false":
                    disabled_gems.append(gem["name"])
                    continue
                gems.append(gem)
            parsed.append({"el": g, "gems": gems, "source": g.get("source") or "", "enabled": g.get("enabled") != "false"})
        if disabled_gems:
            self.warn(f"disabled gems are not kept: {', '.join(disabled_gems)}")

        main = parsed[main_index - 1] if 1 <= main_index <= len(parsed) else None
        if main is None or not any(not gem["support"] for gem in main["gems"]):
            main = next((p for p in parsed if p["enabled"] and any(not gem["support"] for gem in p["gems"])), None)
            if main is None:
                raise PobImportError("the build has no active skill gem to use as the main skill")
            self.warn("the main skill group in the code has no active gem; used the first group that has one")
        actives = [gem for gem in main["gems"] if not gem["support"]]
        supports = [gem for gem in main["gems"] if gem["support"]]
        pick = _int(main["el"].get("mainActiveSkill"), 1)
        active = actives[pick - 1] if 1 <= pick <= len(actives) else actives[0]
        totem = None
        if not main["source"] and any(gem["name"] in TOTEM_GEMS for gem in actives):
            # "main active skill" counts skills, not gems: a gem before it can have several
            skills = [gem for gem in actives for _ in range(_active_skills().get(gem["name"], 1))]
            active = skills[pick - 1] if 1 <= pick <= len(skills) else active
            if active["name"] not in TOTEM_GEMS:
                totem = next(gem for gem in actives if gem["name"] in TOTEM_GEMS)
        if main["source"]:
            self.warn(f"main skill '{active['name']}' is granted by {main['source'].split(':')[0].lower()} in PoB; it is imported as a gem of its own")
        if not main["enabled"]:
            self.warn("the main skill group was disabled in PoB")
        settings = [k for k in ("skillPart", "skillStageCount", "skillMineCount", "skillMinion") if active["el"].get(k)]
        if active["el"].get("statSetIndex") not in (None, "", "1", "nil"):
            settings.append("statSetIndex")
        if settings:
            self.warn(f"main skill settings ({', '.join(settings)}) are not kept; PoB uses its defaults")
        if len(supports) > MAX_SUPPORTS:
            self.warn(f"main skill: {len(supports) - MAX_SUPPORTS} supports over the limit of {MAX_SUPPORTS} are not kept")
            supports = supports[:MAX_SUPPORTS]
        main_skill: dict[str, Any] = {
            "name": active["name"],
            "level": active["level"],
            "quality": active["quality"],
            "corrupted": active.get("corrupted"),
            "supports": [self._gem_ref(s, support=True) for s in supports],
            "full_dps": main["el"].get("includeInFullDPS") == "true",
            **({"totem": {k: totem[k] for k in ("name", "level", "quality", "corrupted") if k in totem}} if totem else {}),
        }
        self._main_elsewhere = self._group_sets(main["el"], weapon_set) == [2]
        if self._main_elsewhere:
            self.warn("the main skill is used only in the build's other weapon set; it's scored with this set's weapons")

        other: list[dict] = []
        extra_actives = [gem for gem in actives if gem is not active and gem is not totem]
        if extra_actives:
            other.append({"gems": [self._gem_ref(g, support=False) for g in extra_actives]})
            self.warn("other active gems in the main skill group are imported as a separate group without its supports")
        skipped_disabled, lost_supports, orphans, set3 = [], [], 0, []
        for group in parsed:
            if group is main:
                continue
            if group["source"]:
                # Made by PoB itself (an item's or a passive's granted skill, the weapon's default
                # attack, ...): it comes back with that item or node, so only added supports are lost.
                lost_supports += [gem["name"] for gem in group["gems"] if gem["support"]]
                continue
            if not group["gems"]:
                continue
            if not group["enabled"]:
                skipped_disabled.append(group["gems"][0]["name"])
                continue
            g_actives = [gem for gem in group["gems"] if not gem["support"]]
            g_supports = [gem for gem in group["gems"] if gem["support"]]
            if not g_actives:
                orphans += 1
                continue
            gems = [self._gem_ref(g, support=False) for g in g_actives] + [self._gem_ref(g, support=True) for g in g_supports]
            if len(gems) > MAX_GROUP_GEMS:
                self.warn(f"skill group '{g_actives[0]['name']}': {len(gems) - MAX_GROUP_GEMS} gems over the limit of {MAX_GROUP_GEMS} are not kept")
                gems = gems[:MAX_GROUP_GEMS]
            sets = self._group_sets(group["el"], weapon_set)
            if sets == []:
                set3.append(g_actives[0]["name"])
                continue
            other.append({"gems": gems, "full_dps": group["el"].get("includeInFullDPS") == "true",
                          **({"weapon_sets": sets} if sets else {})})
        if set3:
            self.warn(f"skill groups used only in weapon set 3 are not kept: {', '.join(set3)}")
        if skipped_disabled:
            self.warn(f"disabled skill groups are not kept: {', '.join(skipped_disabled)}")
        if lost_supports:
            self.warn(f"supports on item- or tree-granted skills are not kept: {', '.join(lost_supports)}")
        if orphans:
            self.warn(f"{orphans} skill groups with only support gems are not kept")
        if len(other) > MAX_OTHER_GROUPS:
            names = ", ".join(g["gems"][0] if isinstance(g["gems"][0], str) else g["gems"][0]["name"] for g in other[MAX_OTHER_GROUPS:])
            self.warn(f"skill groups over the limit of {MAX_OTHER_GROUPS} are not kept: {names}")
            other = other[:MAX_OTHER_GROUPS]
        return main_skill, other

    @staticmethod
    def _gem_ref(gem: dict, support: bool) -> str | dict:
        default_level = 1 if support else 20
        if gem["level"] == default_level and gem["quality"] == 0 and "corrupted" not in gem:
            return gem["name"]
        return {k: gem[k] for k in ("name", "level", "quality", "corrupted") if k in gem}

    # -- config ------------------------------------------------------------------

    def _config(self) -> dict[str, Any]:
        config_el = self.root.find("Config")
        if config_el is None:
            return {}
        config_set = _pick(config_el, "ConfigSet", config_el.get("activeConfigSet"))
        holder = config_set if config_set is not None else config_el
        out: dict[str, Any] = {}
        enemy, bad = [], []
        for inp in holder.findall("Input"):
            key = inp.get("name") or ""
            if "boolean" in inp.attrib:
                value: Any = inp.get("boolean") == "true"
            elif "number" in inp.attrib:
                try:
                    number = float(inp.get("number") or "")
                except ValueError:
                    bad.append(key)
                    continue
                if not math.isfinite(number):
                    bad.append(key)
                    continue
                value = int(number) if number.is_integer() else number
            elif "string" in inp.attrib:
                value = inp.get("string") or ""
                if len(value) > 100 or _CONTROL.search(value):
                    bad.append(key)
                    continue
            else:
                continue
            if not _CONFIG_KEY.match(key):
                bad.append(key[:40])
                continue
            if key in ENEMY_STAT_KEYS:
                enemy.append(key)
                continue
            out[key] = value
        if enemy:
            self.warn(f"enemy settings are not kept (the goal fixes the enemy): {', '.join(sorted(enemy))}")
        if bad:
            self.warn(f"config entries the build format cannot hold are not kept: {', '.join(bad)}")
        # Custom modifier text: blocks in current PoB, a single CustomMods element in older builds.
        blocks = holder.findall("CustomModifierBlock") + holder.findall("CustomMods")
        # (the quest rewards the engine gave an older code are no loss: every build is given them)
        if any((b.text or "").strip() and b.get("enabled") != "false" and b.get("title") != QUEST_REWARDS_BLOCK
               for b in blocks):
            self.warn("custom modifiers from PoB's configuration are not kept")
        return out
