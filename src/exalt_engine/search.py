"""Search over the game data exported from Path of Building (see docs/DATA.md).

Every function returns a list of plain, JSON-serialisable dicts (or strings for
``suggest``). The JSON files in ``data/`` are loaded lazily, once per process.

Matching rules:
  * case-insensitive; apostrophes are ignored ("adonias ego" finds "Adonia's Ego");
  * every whitespace-separated query word must appear somewhere in the entry's
    name, tags or text (description, stat lines, mods, base type, ...);
  * results are ranked exact name match > name prefix > name contains the query >
    all query words in the name > text-only matches, then alphabetically;
  * an empty query matches everything, so filters alone work (e.g. all keystones);
  * ``limit`` is capped at 100.
"""

from __future__ import annotations

import difflib
import json
import re
from functools import cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
MAX_LIMIT = 100

_KIND_FILES = {
    "skill": "skills",
    "support": "supports",
    "passive": "passives",
    "unique": "uniques",
}
_NODE_TYPES = {"notable": "Notable", "keystone": "Keystone", "ascendancy": "Ascendancy"}


def _norm(text: str) -> str:
    """Lower-case, drop apostrophes and collapse whitespace."""
    text = text.lower().replace("'", "").replace("’", "")
    return " ".join(text.split())


def _norm_item_type(text: str) -> str:
    text = _norm(re.sub(r"[_\-]+", " ", text))
    text = text.replace("armor", "armour").replace("handed", "hand")
    return text


# Words players use for an item type, in Path of Building's terms.
_TYPE_ALIASES = {"1h": "one hand", "2h": "two hand", "1 hand": "one hand", "2 hand": "two hand",
                 "warstaff": "quarterstaff", "quarterstaves": "quarterstaff", "staves": "staff",
                 "trap tool": "trap", "traptool": "trap", "body": "body armour", "chest": "body armour",
                 "helm": "helmet", "glove": "gloves", "boot": "boots", "foci": "focus", "scepter": "sceptre"}


def _type_words(text: str) -> set[str]:
    text = _norm_item_type(text)
    for alias, meaning in _TYPE_ALIASES.items():
        text = re.sub(rf"\b{re.escape(alias)}\b", meaning, text)
    words = set(text.split())
    return {w[:-1] if w.endswith("s") and w not in {"boots", "gloves"} else w for w in words}


# Path of Building has a type for each kind of shield; all of them are found as "shield" too.
_SHIELD_TYPES = {"Buckler", "Targe", "Crest Shield", "Tower Shield"}


def _item_type_words(item_type: str) -> set[str]:
    words = _type_words(item_type)
    return words | {"shield"} if item_type in _SHIELD_TYPES else words


def _type_filter(item_type: str | None):
    """A filter for entries whose type has every word of `item_type` ("sword" finds one- and
    two-handed swords, "two handed sword" only those); None when no type was asked for."""
    if not item_type or not item_type.strip():
        return None
    wanted = _type_words(item_type)
    known = known_item_types()
    if not any(wanted <= words for words in known.values()):
        raise ValueError(f"unknown item type {item_type!r}; known types: {', '.join(sorted(known))}")
    return lambda entry: wanted <= _item_type_words(entry.get("itemType") or "")


@cache
def known_item_types() -> dict[str, set[str]]:
    """Every item type in the uniques and bases data, with its words."""
    out: dict[str, set[str]] = {}
    for file in ("uniques", "bases"):
        for entry, _n, _h in _load(file):
            kind = entry.get("itemType")
            if kind:
                out.setdefault(kind, _item_type_words(kind))
    return out


def no_uniques_note(item_type: str) -> str | None:
    """Why a type has no uniques at all (Path of Building's data lists none), or None if it has some."""
    keep = _type_filter(item_type)
    if keep is None or any(keep(entry) for entry, _n, _h in _load("uniques")):
        return None
    types = sorted({e["itemType"] for e, _n, _h in _load("bases") if keep(e)})
    return (f"Path of Building's data has no unique {' or '.join(types) or item_type} items, so none can be used. "
            f"Use a rare instead: list_weapon_bases(item_type={item_type!r}) lists the bases to build it on.")


def _haystack(entry: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("name", "description", "base", "itemType", "subType", "implicit", "type", "ascendancy", "class",
                "weaponReq"):
        value = entry.get(key)
        if isinstance(value, str):
            parts.append(value)
    if entry.get("itemType") in _SHIELD_TYPES:
        parts.append("shield")
    elif entry.get("itemType") == "Quarterstaff":
        parts.append("warstaff")  # Path of Building's older name for them
    for key in ("tags", "stats", "implicits", "mods"):
        parts.extend(entry.get(key) or ())
    for option in entry.get("options") or ():  # a choice passive's options
        parts.append(option.get("name") or "")
        parts.extend(option.get("stats") or ())
    return _norm(" \n ".join(parts))


@cache
def _load(file: str) -> tuple[tuple[dict[str, Any], str, str], ...]:
    """Entries of one data file as (entry, normalised name, normalised haystack)."""
    with open(DATA_DIR / f"{file}.json", encoding="utf-8") as fh:
        entries = json.load(fh)
    return tuple((entry, _norm(entry["name"]), _haystack(entry)) for entry in entries)


@cache
def _choice_options() -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """Each choice passive's options, by "<passive>: <option>": (the passive, the option)."""
    return {option["ask_as"]: (entry, option) for entry, _n, _h in _load("passives")
            for option in entry.get("options") or ()}


def _whole_lines(stats: Any) -> list[str]:
    """Stat lines, with a long one the game wraps in two (the second starts with a small letter) in one again."""
    lines: list[str] = []
    for line in stats or ():
        if lines and line[:1].islower():
            lines[-1] += f" {line}"
        else:
            lines.append(line)
    return lines


def explain_choice(chosen: str) -> str:
    """What an option set on a choice passive ("Defensive Styles: Bait and Switch") is: whose passive it belongs
    to, what it does in the game's own words, and apart from that what the passive gives with any option. Just
    the name for one the data doesn't have."""
    entry, option = _choice_options().get(chosen, (None, None))
    if entry is None or option is None:
        return chosen
    others = [_whole_lines(o.get("stats")) for o in entry["options"]]
    lines = _whole_lines(option.get("stats"))
    # the data repeats the passive's own lines in each of its options
    always = [line for line in lines if all(line in other for other in others)]
    own = [line for line in lines if line not in always]
    # Lessons in War's own line, which its options leave out: the pick opens a set of passives
    always += [line for line in _whole_lines(entry.get("stats")) if line.startswith("Enables ") and line not in lines]
    owner = f"{entry['ascendancy']} ascendancy" if entry.get("ascendancy") else "tree"
    article = "an" if owner[0] in "AEIOU" else "a"
    text = f"{option['name']} is one of the {len(entry['options'])} options of {entry['name']}, {article} {owner} passive."
    text += (f" What it does: {'; '.join(own)}." if own
             else " Path of Building's data doesn't say what this option gives.")
    if always:
        text += f" Whichever option is picked, the passive gives: {'; '.join(always)}."
    return text


def _clamp(limit: int) -> int:
    return max(0, min(int(limit), MAX_LIMIT))


def _rank(query: str, words: list[str], name: str, haystack: str) -> int | None:
    """Lower is better; None means no match."""
    if not words:
        return 0
    if not all(word in haystack for word in words):
        return None
    if name == query:
        return 0
    if name.startswith(query):
        return 1
    if query in name:
        return 2
    if all(word in name for word in words):
        return 3
    return 4


def _search(file: str, query: str, keep, limit: int) -> list[dict[str, Any]]:
    limit = _clamp(limit)
    if limit == 0:
        return []
    q = _norm(query or "")
    words = q.split()
    hits = []
    for index, (entry, name, haystack) in enumerate(_load(file)):
        if keep is not None and not keep(entry):
            continue
        rank = _rank(q, words, name, haystack)
        if rank is not None:
            hits.append((rank, name, index, entry))
    hits.sort(key=lambda hit: hit[:3])
    return [dict(hit[3]) for hit in hits[:limit]]


def _tag_filter(tags: list[str] | None):
    if not tags:
        return None
    wanted = {_norm(tag) for tag in tags if tag and tag.strip()}
    if not wanted:
        return None
    return lambda entry: wanted.issubset({_norm(tag) for tag in entry.get("tags") or ()})


def search_skills(query: str = "", tags: list[str] | None = None, limit: int = 20) -> list[dict]:
    """Active skill gems (and spirit/meta gems). ``tags``: the gem must have all of them."""
    return _search("skills", query, _tag_filter(tags), limit)


def search_supports(query: str = "", tags: list[str] | None = None, limit: int = 20) -> list[dict]:
    """Support gems, including lineage supports. ``tags``: the gem must have all of them."""
    return _search("supports", query, _tag_filter(tags), limit)


def support_rows() -> list[dict]:
    """Every support gem."""
    return [dict(entry) for entry, _name, _hay in _load("supports")]


def search_passives(
    query: str = "",
    node_type: str | None = None,
    ascendancy: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """Notables, keystones and ascendancy nodes.

    ``node_type``: "Notable" | "Keystone" | "Ascendancy" (case-insensitive). Without an
    ``ascendancy`` filter, "Notable" and "Keystone" mean main-tree nodes only and
    "Ascendancy" means any ascendancy node. With ``ascendancy`` (an ascendancy name such as
    "Stormweaver"), results come from that ascendancy and ``node_type`` narrows them by type.
    """
    wanted_type = None
    if node_type:
        wanted_type = _NODE_TYPES.get(_norm(node_type))
        if wanted_type is None:
            raise ValueError(f"node_type must be one of Notable, Keystone, Ascendancy (got {node_type!r})")
    wanted_asc = _norm(ascendancy) if ascendancy and ascendancy.strip() else None

    def keep(entry: dict[str, Any]) -> bool:
        asc = entry.get("ascendancy")
        if wanted_asc is not None:
            if asc is None or _norm(asc) != wanted_asc:
                return False
            return wanted_type in (None, "Ascendancy") or entry["type"] == wanted_type
        if wanted_type == "Ascendancy":
            return asc is not None
        if wanted_type is not None:
            return asc is None and entry["type"] == wanted_type
        return True

    return _search("passives", query, keep, limit)


@cache
def passive_names() -> dict[int, str]:
    """Node id -> name for the notables, keystones and ascendancy nodes in the data."""
    return {entry["id"]: entry["name"] for entry, _name, _hay in _load("passives") if "id" in entry}


def search_uniques(query: str = "", item_type: str | None = None, limit: int = 20) -> list[dict]:
    """Unique items. ``item_type`` is PoB's item type, case-insensitive: "Wand",
    "body armour", "Body Armour", "one_hand_mace", ..."""
    return _search("uniques", query, _type_filter(item_type), limit)


def search_bases(query: str = "", item_type: str | None = None, max_level: int | None = None,
                 limit: int = 30) -> list[dict]:
    """Weapon and off-hand bases (for rare items, which name a base). ``item_type`` as for uniques
    ("Two Hand Sword", "sword", "quarterstaff", "shield": every kind, "buckler"); ``max_level``: only bases
    a character of that level can wear. Without a query they come by type, then level (shields: every kind together)."""
    keep = _type_filter(item_type)
    if max_level is not None:
        inner = keep
        keep = lambda e: (inner is None or inner(e)) and e.get("reqLevel", 1) <= max_level  # noqa: E731
    if not (query or "").strip():
        found = [e for e, _n, _h in _load("bases") if keep is None or keep(e)]
        # by type, then level; the kinds of shield as one type, or a short list would only show bucklers
        found.sort(key=lambda e: ("Shield" if e["itemType"] in _SHIELD_TYPES else e["itemType"],
                                  e.get("reqLevel", 1), e["name"]))
        return [dict(e) for e in found[:_clamp(limit)]]
    return _search("bases", query, keep, limit)


def suggest(name: str, kind: str, limit: int = 5) -> list[str]:
    """Fuzzy "did you mean" for an exact name. ``kind``: skill | support | passive | unique."""
    file = _KIND_FILES.get(_norm(kind).rstrip("s"))
    if file is None:
        raise ValueError(f"kind must be one of {', '.join(_KIND_FILES)} (got {kind!r})")
    limit = _clamp(limit)
    if limit == 0:
        return []
    by_norm: dict[str, str] = {}
    for entry, norm_name, _ in _load(file):
        by_norm.setdefault(norm_name, entry["name"])
    q = _norm(name or "")
    if not q:
        return []
    out: list[str] = []
    # Names that contain the query (e.g. a partial name) come first, shortest first.
    contains = sorted((n for n in by_norm if q in n), key=lambda n: (not n.startswith(q), len(n), n))
    for candidate in contains + difflib.get_close_matches(q, list(by_norm), n=limit, cutoff=0.6):
        original = by_norm[candidate]
        if original not in out:
            out.append(original)
        if len(out) >= limit:
            break
    return out
