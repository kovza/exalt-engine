"""Meta data: which builds are popular, from a weekly snapshot of poe.ninja's PoE2 statistics.

The engine uses the snapshot to label builds "meta" or "off-meta" (the server assigns the
labels, never the AI), to hand the AI lists of under-used skills and cheap, rarely used
uniques for off-meta runs, to break near-ties by price, and to find a popular starting build
for "refine-meta" runs. Data credit: poe.ninja (https://poe.ninja). Exalt Engine is not
affiliated with poe.ninja.

Snapshot file (JSON, see also docs/META_SNAPSHOT.md)::

    {
      "format": 1,
      "source": "poe.ninja",                 # credit; must be exactly this
      "league": "Rise of the Abyssal",       # current challenge league, softcore trade
      "game_patch": "0.4.2",                 # the game patch the data was sampled on
      "taken_at": "2026-12-14T06:00:00Z",    # ISO 8601, UTC
      "min_level": 90,                       # only characters of this level or higher are counted
      "characters": 41234,                   # how many level 90+ characters were sampled
      "combos": [                            # (main skill, ascendancy) pairs
        {"skill": "Spark", "ascendancy": "Stormweaver", "share": 0.043,   # of all sampled characters
         "uniques": [{"name": "Adonia's Ego", "share_within_combo": 0.31}]}
      ],                                     # combo uniques: those used by >= 2% of the pair's characters
      "skills": [{"name": "Spark", "share": 0.061}],          # share of characters with this main skill
      "uniques": [{"name": "Adonia's Ego", "share": 0.012,    # share of characters using it
                   "price": {"low": 3, "high": 6, "listings": 41, "currency": "exalted"}}],  # or null
      "starters": [{"skill": "Spark", "ascendancy": "Stormweaver", "pob_code": "eNrt..."}]   # may be []
    }

Shares are fractions (0..1). Names are single-line and at most MAX_NAME_LEN characters; names
compare case-insensitively with whitespace collapsed and apostrophes ignored. Starter PoB codes
carry no account or character names (scripts/ninja_snapshot.py strips them).

The shipped snapshot lives at ``data/ninja_snapshot.json``; without it the engine runs in open
mode. ``EXALT_META_SNAPSHOT=<absolute path>`` points at another file; ``EXALT_META_DATA=off``
(or 0/false/no) switches meta data off.

Only the standard library is used, so scripts can run this module with ``python3 -I``.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

DATA_DIR = Path(__file__).resolve().parent / "data"
SNAPSHOT_FILE = DATA_DIR / "ninja_snapshot.json"

FORMAT = 1
SOURCE = "poe.ninja"
MIN_LEVEL = 90
CURRENCY = "exalted"

# Labels
META_SHARE = 0.015             # a (skill, ascendancy) pair at or above this share of characters is meta
UNUSUAL_UNIQUE_SHARE = 0.02    # ...unless the build uses a unique fewer than this share of the pair's characters use

# Availability
MAX_AGE_DAYS = 21
MIN_CHARACTERS = 5000

# Swing check (old snapshot -> new snapshot, same league)
SWING_MIN_SHARE = 0.02         # combos at or above this share in either snapshot are checked...
SWING_MAX_FACTOR = 4.0         # ...and may not grow or shrink by more than this factor
SWING_TOP_N = 20               # of the old top-N combos...
SWING_MAX_VANISHED = 0.5       # ...at most this fraction may be missing from the new snapshot

# Prices and ideas
MIN_LISTINGS = 10              # fewer listings than this: no price band
TIE_WITHIN = 0.05              # cost tie-break applies when scores are within 5%
RARE_UNIQUE_SHARE = 0.02       # idea list: uniques used by fewer than this share of characters...
CHEAP_UNIQUE_MAX = 10.0        # ...that cost under this many exalted (band midpoint)
IDEA_CAP = 40

# Price bands in exalted orbs: (upper bound, label, midpoint used for comparisons)
PRICE_BANDS: tuple[tuple[float, str, float], ...] = (
    (1.0, "under 1 exalted", 0.5),
    (10.0, "1–10 exalted", 5.5),
    (100.0, "10–100 exalted", 55.0),
    (1000.0, "100–1,000 exalted", 550.0),
    (math.inf, "1,000+ exalted", 2000.0),
)

# Size caps
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_NAME_LEN = 80
MAX_LEAGUE_LEN = 60
MAX_COMBOS = 500
MAX_COMBO_UNIQUES = 100
MAX_SKILLS = 500
MAX_UNIQUES = 1000
MAX_STARTERS = 200
MAX_POB_CODE_LEN = 200_000
MAX_CHARACTERS = 50_000_000
SHARE_SUM_TOLERANCE = 0.01     # rounding slack when shares must add up to at most 1

# "improve" starts from the user's own build (a PoB code or a described build), so it needs no meta data.
MODES = ("off-meta", "open", "refine-meta", "improve")
DEFAULT_MODE = "open"

# Gem tags of skills that PoB cannot score as a build's main damage skill.
_NOT_SCORABLE_TAGS = frozenset({
    "persistent", "buff", "aura", "herald", "meta", "minion", "companion", "curse", "mark",
    "travel", "warcry",
})
_SCORABLE_TAGS = frozenset({"attack", "spell"})

_OFF_WORDS = {"off", "0", "false", "no"}
_PATCH_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})(?:\.(\d{1,3}))?[a-z]?$")
_POB_CODE_RE = re.compile(r"^[A-Za-z0-9_\-+/=]+$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f  ]")


class SnapshotError(ValueError):
    """The snapshot file is missing, unreadable or fails validation."""


# -- names ------------------------------------------------------------------------------

def norm(name: Any) -> str:
    """Comparison key for a name: case-insensitive, whitespace collapsed, apostrophes ignored."""
    text = str(name or "").casefold().replace("'", "").replace("’", "")
    return " ".join(text.split())


def _pair(skill: Any, ascendancy: Any) -> tuple[str, str]:
    return norm(skill), norm(ascendancy)


# -- validation -------------------------------------------------------------------------

def _require(cond: bool, why: str) -> None:
    if not cond:
        raise SnapshotError(why)


def check_name(value: Any, where: str, limit: int = MAX_NAME_LEN) -> str:
    _require(isinstance(value, str), f"{where}: must be text")
    _require(not _CONTROL_RE.search(value), f"{where}: must be a single line without control characters")
    _require(0 < len(value.strip()) <= limit, f"{where}: must be 1-{limit} characters")
    return value


def _check_share(value: Any, where: str) -> float:
    _require(isinstance(value, (int, float)) and not isinstance(value, bool), f"{where}: must be a number")
    _require(math.isfinite(value) and 0.0 <= value <= 1.0, f"{where}: must be a fraction between 0 and 1")
    return float(value)


def _check_keys(obj: Any, required: set[str], where: str, optional: set[str] = frozenset()) -> None:
    _require(isinstance(obj, dict), f"{where}: must be an object")
    missing = required - obj.keys()
    _require(not missing, f"{where}: missing {', '.join(sorted(missing))}")
    extra = obj.keys() - required - optional
    _require(not extra, f"{where}: unknown field(s) {', '.join(sorted(extra))}")


def _check_list(value: Any, where: str, cap: int) -> list:
    _require(isinstance(value, list), f"{where}: must be a list")
    _require(len(value) <= cap, f"{where}: more than {cap} entries")
    return value


def parse_time(value: Any) -> datetime:
    """An ISO 8601 timestamp with a UTC offset of zero ("...Z" or "+00:00")."""
    _require(isinstance(value, str) and len(value) <= 40, "taken_at: must be an ISO 8601 UTC timestamp")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        raise SnapshotError("taken_at: must be an ISO 8601 UTC timestamp") from None
    _require(when.tzinfo is not None and when.utcoffset() == timedelta(0), "taken_at: must be in UTC")
    return when


def check_price(price: Any, where: str) -> None:
    if price is None:
        return
    _check_keys(price, {"low", "high", "listings", "currency"}, where)
    for key in ("low", "high"):
        v = price[key]
        _require(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= 1e7,
                 f"{where}.{key}: must be a number from 0 to 10,000,000")
    _require(price["low"] <= price["high"], f"{where}: low must not exceed high")
    n = price["listings"]
    _require(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 10_000_000,
             f"{where}.listings: must be a whole number")
    _require(price["currency"] == CURRENCY, f"{where}.currency: must be '{CURRENCY}'")


def validate_snapshot(data: Any) -> dict:
    """Check a snapshot's schema and sanity; return it unchanged or raise SnapshotError."""
    top = {"format", "source", "league", "game_patch", "taken_at", "min_level", "characters",
           "combos", "skills", "uniques", "starters"}
    _check_keys(data, top, "snapshot", optional={"note"})
    _require(data["format"] == FORMAT and not isinstance(data["format"], bool),
             f"format: expected {FORMAT}, got {data['format']!r}")
    _require(data["source"] == SOURCE, f"source: must be '{SOURCE}'")
    check_name(data["league"], "league", MAX_LEAGUE_LEN)
    _require(isinstance(data["game_patch"], str) and bool(_PATCH_RE.match(data["game_patch"])),
             "game_patch: must look like 0.4.2")
    taken = parse_time(data["taken_at"])
    _require(taken <= datetime.now(timezone.utc) + timedelta(days=1), "taken_at: is in the future")
    _require(data["min_level"] == MIN_LEVEL and not isinstance(data["min_level"], bool),
             f"min_level: must be {MIN_LEVEL}")
    chars = data["characters"]
    _require(isinstance(chars, int) and not isinstance(chars, bool) and 0 <= chars <= MAX_CHARACTERS,
             "characters: must be a whole number")
    if "note" in data:
        _require(isinstance(data["note"], str) and len(data["note"]) <= 500, "note: must be text up to 500 characters")

    # combos
    pairs: dict[tuple[str, str], float] = {}
    total = 0.0
    for i, c in enumerate(_check_list(data["combos"], "combos", MAX_COMBOS)):
        where = f"combos[{i}]"
        _check_keys(c, {"skill", "ascendancy", "share", "uniques"}, where)
        check_name(c["skill"], f"{where}.skill")
        check_name(c["ascendancy"], f"{where}.ascendancy")
        share = _check_share(c["share"], f"{where}.share")
        key = _pair(c["skill"], c["ascendancy"])
        _require(key not in pairs, f"{where}: duplicate combo {c['skill']} / {c['ascendancy']}")
        pairs[key] = share
        total += share
        seen: set[str] = set()
        for j, u in enumerate(_check_list(c["uniques"], f"{where}.uniques", MAX_COMBO_UNIQUES)):
            uw = f"{where}.uniques[{j}]"
            _check_keys(u, {"name", "share_within_combo"}, uw)
            check_name(u["name"], f"{uw}.name")
            _check_share(u["share_within_combo"], f"{uw}.share_within_combo")
            _require(norm(u["name"]) not in seen, f"{uw}: duplicate unique {u['name']}")
            seen.add(norm(u["name"]))
    _require(total <= 1.0 + SHARE_SUM_TOLERANCE, f"combos: shares add up to {total:.3f}, more than 1")

    # skills
    skills: dict[str, float] = {}
    total = 0.0
    for i, s in enumerate(_check_list(data["skills"], "skills", MAX_SKILLS)):
        where = f"skills[{i}]"
        _check_keys(s, {"name", "share"}, where)
        check_name(s["name"], f"{where}.name")
        share = _check_share(s["share"], f"{where}.share")
        _require(norm(s["name"]) not in skills, f"{where}: duplicate skill {s['name']}")
        skills[norm(s["name"])] = share
        total += share
    _require(total <= 1.0 + SHARE_SUM_TOLERANCE, f"skills: shares add up to {total:.3f}, more than 1")
    # A pair can't be more popular than its skill.
    by_skill: dict[str, float] = {}
    for (skill, _asc), share in pairs.items():
        by_skill[skill] = by_skill.get(skill, 0.0) + share
    for skill, share in by_skill.items():
        if skill in skills:
            _require(share <= skills[skill] + SHARE_SUM_TOLERANCE,
                     f"combos: '{skill}' pairs add up to more than the skill's own share")

    # uniques
    uniques: set[str] = set()
    for i, u in enumerate(_check_list(data["uniques"], "uniques", MAX_UNIQUES)):
        where = f"uniques[{i}]"
        _check_keys(u, {"name", "share", "price"}, where)
        check_name(u["name"], f"{where}.name")
        _check_share(u["share"], f"{where}.share")
        check_price(u["price"], f"{where}.price")
        _require(norm(u["name"]) not in uniques, f"{where}: duplicate unique {u['name']}")
        uniques.add(norm(u["name"]))

    # starters
    starters: set[tuple[str, str]] = set()
    for i, s in enumerate(_check_list(data["starters"], "starters", MAX_STARTERS)):
        where = f"starters[{i}]"
        _check_keys(s, {"skill", "ascendancy", "pob_code"}, where)
        check_name(s["skill"], f"{where}.skill")
        check_name(s["ascendancy"], f"{where}.ascendancy")
        code = s["pob_code"]
        _require(isinstance(code, str) and 0 < len(code) <= MAX_POB_CODE_LEN and bool(_POB_CODE_RE.match(code)),
                 f"{where}.pob_code: must be a PoB code of at most {MAX_POB_CODE_LEN} characters")
        key = _pair(s["skill"], s["ascendancy"])
        _require(key not in starters, f"{where}: duplicate starter {s['skill']} / {s['ascendancy']}")
        _require(key in pairs, f"{where}: {s['skill']} / {s['ascendancy']} is not one of the combos")
        starters.add(key)
    return data


def load_snapshot(path: Path | str) -> dict:
    """Read and validate a snapshot file (SnapshotError on any problem)."""
    path = Path(path)
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        raise SnapshotError("no meta snapshot") from None
    except OSError as exc:
        raise SnapshotError(f"cannot read the meta snapshot ({exc.strerror or exc})") from None
    _require(len(raw) <= MAX_FILE_BYTES, f"the meta snapshot is larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotError(f"the meta snapshot is not valid JSON ({exc})") from None
    return validate_snapshot(data)


# -- swing check ------------------------------------------------------------------------

def swing_problems(old: Mapping, new: Mapping) -> list[str]:
    """Why ``new`` moved implausibly far from ``old`` (empty: fine).

    Only compares snapshots of the same league; a new league starts from scratch.
    """
    if norm(old.get("league")) != norm(new.get("league")):
        return []
    before = {_pair(c["skill"], c["ascendancy"]): (c, c["share"]) for c in old.get("combos", [])}
    after = {_pair(c["skill"], c["ascendancy"]): (c, c["share"]) for c in new.get("combos", [])}
    problems: list[str] = []
    for key in sorted(before.keys() | after.keys()):
        a = before.get(key, (None, 0.0))[1]
        b = after.get(key, (None, 0.0))[1]
        if max(a, b) < SWING_MIN_SHARE:
            continue
        lo, hi = min(a, b), max(a, b)
        if lo == 0 or hi / lo > SWING_MAX_FACTOR:
            entry = (after.get(key) or before.get(key))[0]
            problems.append(f"{entry['skill']} / {entry['ascendancy']} moved from {a:.1%} to {b:.1%} "
                            f"(more than {SWING_MAX_FACTOR:g}x)")
    top = sorted(before, key=lambda k: before[k][1], reverse=True)[:SWING_TOP_N]
    gone = [k for k in top if k not in after]
    if top and len(gone) > SWING_MAX_VANISHED * len(top):
        problems.append(f"{len(gone)} of the previous top {len(top)} combos are missing from the new snapshot")
    return problems


def swing_check(old: Mapping, new: Mapping) -> None:
    """Raise SnapshotError when ``new`` moved implausibly far from ``old``."""
    problems = swing_problems(old, new)
    if problems:
        raise SnapshotError("implausible change since the previous snapshot: " + "; ".join(problems))


# -- availability -----------------------------------------------------------------------

@dataclass(frozen=True)
class Availability:
    """The snapshot to use (or None) and, when there is none, a plain reason.

    status: "ok", "off", "missing", "invalid", "stale" or "thin".
    """

    snapshot: dict | None
    reason: str | None
    status: str

    @property
    def usable(self) -> bool:
        return self.snapshot is not None


_UNSET: Any = object()


def engine_patch() -> str | None:
    """The game version (major.minor) the engine's data is for, from the passive tree version
    in data/meta.json ("1_0" -> "1.0"). Path of Building versions its tree per major.minor
    game version, so point releases (0.4.1 -> 0.4.2) are not visible here."""
    try:
        meta = json.loads((DATA_DIR / "meta.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    m = re.fullmatch(r"(\d+)_(\d+)", str(meta.get("treeVersion", "")))
    return f"{int(m.group(1))}.{int(m.group(2))}" if m else None


def _major_minor(patch: str) -> str | None:
    m = _PATCH_RE.match(patch or "")
    return f"{int(m.group(1))}.{int(m.group(2))}" if m else None


def switched_off(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("EXALT_META_DATA") or "").strip().lower() in _OFF_WORDS


def snapshot_path(env: Mapping[str, str] | None = None) -> Path:
    """EXALT_META_SNAPSHOT when set (must be absolute), else the shipped file."""
    env = os.environ if env is None else env
    override = (env.get("EXALT_META_SNAPSHOT") or "").strip()
    if not override:
        return SNAPSHOT_FILE
    path = Path(override).expanduser()
    if not path.is_absolute():
        raise SnapshotError("EXALT_META_SNAPSHOT must be an absolute path")
    return path


def availability(env: Mapping[str, str] | None = None, now: datetime | None = None,
                 patch: str | None = _UNSET) -> Availability:
    """Load the snapshot if meta data can be used; otherwise say why not.

    Checked in this order: switched off, no snapshot, invalid, stale (older than MAX_AGE_DAYS,
    or for a different major.minor game version than the engine's data), thin (fewer than
    MIN_CHARACTERS characters). ``patch`` overrides the engine's game version (None: age only).
    """
    if switched_off(env):
        return Availability(None, "meta data is switched off", "off")
    try:
        path = snapshot_path(env)
    except SnapshotError as exc:
        return Availability(None, str(exc), "invalid")
    if not path.is_file():
        return Availability(None, "no meta snapshot", "missing")
    try:
        snap = load_snapshot(path)
    except SnapshotError as exc:
        if str(exc) == "no meta snapshot":  # removed between the check and the read
            return Availability(None, "no meta snapshot", "missing")
        return Availability(None, f"invalid meta snapshot: {exc}", "invalid")
    now = now or datetime.now(timezone.utc)
    taken = parse_time(snap["taken_at"])
    when = f"snapshot is from {taken.date().isoformat()}/{snap['game_patch']}"
    if now - taken > timedelta(days=MAX_AGE_DAYS):
        return Availability(None, f"{when} (older than {MAX_AGE_DAYS} days)", "stale")
    current = engine_patch() if patch is _UNSET else patch
    if current and _major_minor(current) != _major_minor(snap["game_patch"]):
        return Availability(None, f"{when} (the engine's game data is for {current})", "stale")
    if snap["characters"] < MIN_CHARACTERS:
        return Availability(None, f"too few characters in the snapshot ({snap['characters']:,}, "
                                  f"need {MIN_CHARACTERS:,})", "thin")
    return Availability(snap, None, "ok")


# -- modes ------------------------------------------------------------------------------

def normal_mode(requested: str | None) -> str:
    mode = (requested or DEFAULT_MODE).strip().lower()
    if mode not in MODES:
        raise ValueError(f"unknown mode '{requested}'; choose from {', '.join(MODES)}")
    return mode


def resolve_mode(requested: str | None, avail: Availability) -> tuple[str, str | None]:
    """The mode a run uses, and a note when it differs from the one asked for.

    Without usable meta data, "off-meta" and "refine-meta" fall back to "open" ("improve" needs none).
    """
    mode = normal_mode(requested)
    if mode in ("open", "improve") or avail.usable:
        return mode, None
    return "open", fallback_note(mode, fallback_why(avail))


# Why a run that asked for off-meta or refine-meta ran as open, in words a player understands.
_FALLBACK_WHY = {
    "off": "meta data is switched off (EXALT_META_DATA)",
    "missing": "no meta data (the poe.ninja snapshot) is installed",
    "stale": "the meta data is out of date or for another game version",
    "thin": "the meta data can't be trusted yet",
}
_ASKED = {"off-meta": "an off-meta build", "refine-meta": "an improved popular build"}
_SO = {"off-meta": "it wasn't steered away from popular builds",
       "refine-meta": "there was no popular build to start from"}


def fallback_why(avail: Availability) -> str:
    why = _FALLBACK_WHY.get(avail.status, "the meta data can't be used")
    if avail.status in ("off", "missing") or not avail.reason:
        return why
    detail = str(avail.reason).replace(" (", ", ").replace("(", "").replace(")", "")  # one level of brackets
    return f"{why} ({detail})"


def fallback_note(requested: str, why: str) -> str:
    """The note for a run that asked for `requested` but ran as open, because of `why`."""
    return f"You asked for {_ASKED[requested]}, but this ran as an open build: {why}, so {_SO[requested]}."


# -- labels -----------------------------------------------------------------------------

def _combo(snapshot: Mapping, skill: str, ascendancy: str) -> dict | None:
    key = _pair(skill, ascendancy)
    return next((c for c in snapshot["combos"] if _pair(c["skill"], c["ascendancy"]) == key), None)


def label(skill: str, ascendancy: str, uniques_used: Iterable[str], snapshot: Mapping) -> dict:
    """Label a build "meta" or "off-meta" from its main skill, ascendancy and uniques.

    Meta: the (skill, ascendancy) pair has at least META_SHARE of characters, and every unique
    the build uses is used by at least UNUSUAL_UNIQUE_SHARE of that pair's characters.
    Returns {"label", "share" (of the pair), "reason"}.
    """
    combo = _combo(snapshot, skill, ascendancy)
    share = combo["share"] if combo else 0.0
    pair = f"{combo['skill']} {combo['ascendancy']}" if combo else " ".join(f"{skill} {ascendancy}".split())
    if share < META_SHARE:
        return {"label": "off-meta", "share": share,
                "reason": f"{share:.1%} of level {MIN_LEVEL}+ characters play {pair} "
                          f"(meta from {META_SHARE:.1%})"}
    within = {norm(u["name"]): u["share_within_combo"] for u in combo["uniques"]}
    for name in uniques_used or ():
        if not norm(name):
            continue
        used = within.get(norm(name), 0.0)
        if used < UNUSUAL_UNIQUE_SHARE:
            return {"label": "off-meta", "share": share,
                    "reason": f"{pair} is popular ({share:.1%}), but fewer than {UNUSUAL_UNIQUE_SHARE:.0%} "
                              f"of its players use {name}"}
    return {"label": "meta", "share": share,
            "reason": f"{share:.1%} of level {MIN_LEVEL}+ characters play {pair}"}


# -- idea lists -------------------------------------------------------------------------

def _load_data(name: str) -> list[dict]:
    try:
        return json.loads((DATA_DIR / f"{name}.json").read_text("utf-8"))
    except (OSError, ValueError):
        return []


def scorable(skill: Mapping) -> bool:
    """A skill gem PoB can score as a main damage skill: tagged attack or spell, and not a
    buff, aura, herald, persistent, meta (trigger/totem wrapper), minion, companion, curse,
    mark, travel or warcry skill."""
    tags = set(skill.get("tags") or ())
    return bool(tags & _SCORABLE_TAGS) and not tags & _NOT_SCORABLE_TAGS


def idea_lists(snapshot: Mapping, seed: int | None = None, cap: int = IDEA_CAP,
               skills_data: list[dict] | None = None, uniques_data: list[dict] | None = None) -> dict:
    """Names for off-meta inspiration, without any popularity numbers.

    skills: scorable skills whose main-skill share is below META_SHARE (absent counts as 0).
    uniques: uniques the engine knows, used by fewer than RARE_UNIQUE_SHARE of characters, with
    a price band under CHEAP_UNIQUE_MAX exalted. Both shuffled (``seed`` for tests), capped.
    """
    skills_data = _load_data("skills") if skills_data is None else skills_data
    uniques_data = _load_data("uniques") if uniques_data is None else uniques_data
    popular = {norm(s["name"]): s["share"] for s in snapshot["skills"]}
    skills = sorted({s["name"] for s in skills_data
                     if scorable(s) and popular.get(norm(s["name"]), 0.0) < META_SHARE})
    known = {norm(u["name"]) for u in uniques_data}
    uniques = sorted({u["name"] for u in snapshot["uniques"]
                      if norm(u["name"]) in known and u["share"] < RARE_UNIQUE_SHARE
                      and (mid := band_midpoint(u["price"])) is not None and mid < CHEAP_UNIQUE_MAX})
    rng = random.Random(seed)
    rng.shuffle(skills)
    rng.shuffle(uniques)
    return {"skills": skills[:cap], "uniques": uniques[:cap]}


# -- prices -----------------------------------------------------------------------------

def _band(price: Mapping | None) -> tuple[str, float] | None:
    if not price or price.get("listings", 0) < MIN_LISTINGS or price.get("currency") != CURRENCY:
        return None
    value = (price["low"] + price["high"]) / 2
    for upper, text, mid in PRICE_BANDS:
        if value < upper:
            return text, mid
    return None  # unreachable: the last band is open-ended


def price_band(price: Mapping | None) -> str | None:
    """A rough price such as "1–10 exalted" (from the middle of low..high), or None when there
    is no price or fewer than MIN_LISTINGS listings."""
    band = _band(price)
    return band[0] if band else None


def band_midpoint(price: Mapping | None) -> float | None:
    band = _band(price)
    return band[1] if band else None


def cost_tiebreak(a: Mapping, b: Mapping, snapshot: Mapping) -> dict | None:
    """When two builds score within TIE_WITHIN of each other, say which one's uniques are cheaper.

    ``a`` and ``b``: {"score": float, "uniques": [names]} (a name listed twice counts twice).
    Costs are summed band midpoints, so they are rough. Returns None when the scores are further
    apart, any unique has no price band, or both cost the same band total.
    """
    sa, sb = float(a.get("score") or 0), float(b.get("score") or 0)
    top = max(sa, sb)
    if top <= 0 or abs(sa - sb) > TIE_WITHIN * top:
        return None
    prices = {norm(u["name"]): u["price"] for u in snapshot["uniques"]}
    costs = []
    for build in (a, b):
        total = 0.0
        for name in build.get("uniques") or ():
            mid = band_midpoint(prices.get(norm(name)))
            if mid is None:
                return None
            total += mid
        costs.append(total)
    if costs[0] == costs[1]:
        return None
    cheaper = "a" if costs[0] < costs[1] else "b"
    return {"cheaper": cheaper, "cost": {"a": costs[0], "b": costs[1]}, "currency": CURRENCY,
            "note": f"the scores are within {TIE_WITHIN:.0%}; build {cheaper}'s uniques cost less "
                    f"(rough trade price bands; covers uniques only, not rares or gems)"}


# -- refine-meta ------------------------------------------------------------------------

def starter_for(skill: str, ascendancy: str, snapshot: Mapping,
                ascendancies: Iterable[str] | None = None, skip: Iterable[str] = ()) -> dict | None:
    """The most popular starting build that fits the request: its skill when one is asked for, its
    ascendancy when one is asked for, and (given `ascendancies`, the class's) the class. A starter
    that doesn't fit is never offered, because a run refuses builds outside its request; nor is one whose
    code is in `skip`. Adds
    "match": "exact" (skill and ascendancy asked for), "skill", "ascendancy" or "class"."""
    starters = snapshot.get("starters") or []
    share = {_pair(c["skill"], c["ascendancy"]): c["share"] for c in snapshot.get("combos") or []}
    want_skill, want_asc = _pair(skill, ascendancy)
    allowed = {norm(a) for a in ascendancies} if ascendancies is not None else None
    passed = set(skip)
    hits = [s for s in starters
            if s["pob_code"] not in passed
            and (not want_skill or norm(s["skill"]) == want_skill)
            and (not want_asc or norm(s["ascendancy"]) == want_asc)
            and (allowed is None or norm(s["ascendancy"]) in allowed)]
    if not hits:
        return None
    pick = max(hits, key=lambda s: share.get(_pair(s["skill"], s["ascendancy"]), 0.0))
    match = ("exact" if want_skill and want_asc else "skill" if want_skill
             else "ascendancy" if want_asc else "class")
    return {"skill": pick["skill"], "ascendancy": pick["ascendancy"], "pob_code": pick["pob_code"], "match": match}
