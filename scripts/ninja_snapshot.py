"""Make the meta snapshot (src/exalt_engine/data/ninja_snapshot.json) from poe.ninja data.

Data credit: poe.ninja. Exalt Engine is not affiliated with poe.ninja.

    # convert a raw file you already have
    python3 scripts/ninja_snapshot.py --raw raw.json --previous src/exalt_engine/data/ninja_snapshot.json --out new.json
    # download, then convert (NOT AVAILABLE YET: waiting for poe.ninja's owner to allow an address)
    python3 scripts/ninja_snapshot.py --download --previous ... --out new.json
    # only validate a finished snapshot (and swing-check it against the previous one)
    python3 scripts/ninja_snapshot.py --check new.json --previous ...

Every mode validates the result with exalt_engine.metagame and, when --previous names an
existing file, refuses implausible swings (metagame.swing_check). Exit code 1 on any problem.
Only the standard library is used (it runs with ``python3 -I``).

Assumed raw input (poe.ninja's real export will need a small adapter in ``download``)::

    {
      "league": "Rise of the Abyssal",          # current challenge league, softcore trade
      "game_patch": "0.4.2",
      "taken_at": "2026-12-14T06:00:00Z",       # optional; default: now
      "characters": [                           # one row per character on the ladder
        {"level": 94, "ascendancy": "Stormweaver", "main_skill": "Spark",
         "uniques": ["Adonia's Ego", "Atziri's Disdain"],
         "pob_code": "eNrt...",                 # optional: the character's PoB export
         "account": "someone#1234", "name": "SparkyBoi"}   # optional; never copied
      ],
      "unique_prices": [                        # trade prices, in exalted orbs
        {"name": "Adonia's Ego", "low": 3, "high": 6, "listings": 41, "currency": "exalted"}
      ]
    }

Only characters of level 90 or higher count. Rows without an ascendancy or main skill (or with
names that aren't single-line text) count as characters but join no combo. One starter is
picked for every combo at or above the meta threshold: the highest-level character in it with
a PoB code, after account and character names are stripped from the code.
"""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from exalt_engine import metagame as mg  # noqa: E402
from exalt_engine import pobcode  # noqa: E402

NOT_AVAILABLE = ("downloading from poe.ninja is not available yet: waiting for poe.ninja's owner "
                 "to allow an address. Convert a local raw file with --raw instead.")
MAX_RAW_BYTES = 512 * 1024 * 1024
SHARE_DIGITS = 6

# Attributes PoB writes that can identify a player (ImportTab: account/character hashes,
# import link, league and realm), plus any attribute named like an account or character name.
_IDENTIFYING_ATTRS = {"lastaccounthash", "lastcharacterhash", "importlink", "lastleague", "lastrealm"}
_IDENTIFYING_PARTS = ("account", "charactername", "charname", "characterhash", "playername")
# Free-text titles a player types (spec, item set, skill set and config set names).
_TITLED = {"Spec", "ItemSet", "SkillSet", "ConfigSet"}


class ConvertError(RuntimeError):
    pass


def download() -> dict:
    """Fetch the raw data from poe.ninja (see the module docstring for the shape)."""
    raise ConvertError(NOT_AVAILABLE)


# -- PoB code cleaning ------------------------------------------------------------------

def strip_names(code: str, forbidden: Iterable[str] = ()) -> str:
    """Return ``code`` without the account/character names PoB writes, re-encoded.

    Removes the <Import> account and character hashes, import link, league and realm, any
    account- or character-name attribute anywhere, the <Notes> text, imported party members
    (<Party> contents) and the free-text titles of specs and sets. Raises ConvertError when
    the code can't be read, or when one of the ``forbidden`` strings (the row's own account
    and character names) is still in the build afterwards.
    """
    try:
        xml = pobcode.decode(code)
    except pobcode.PobCodeError as exc:
        raise ConvertError(f"unreadable PoB code: {exc}") from None
    upper = xml.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ConvertError("PoB code contains a DOCTYPE")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ConvertError(f"PoB code is not valid XML: {exc}") from None
    if root.tag not in ("PathOfBuilding2", "PathOfBuilding"):
        raise ConvertError(f"not a Path of Building build (<{root.tag}>)")
    for el in root.iter():
        for attr in list(el.attrib):
            low = attr.lower()
            if low in _IDENTIFYING_ATTRS or any(part in low for part in _IDENTIFYING_PARTS):
                del el.attrib[attr]
        if el.tag in _TITLED:
            el.attrib.pop("title", None)
    for tag in ("Notes", "Party"):
        for el in root.iter(tag):
            for child in list(el):
                el.remove(child)
            el.text = None
    out = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
    for name in forbidden:
        name = (name or "").strip()
        if len(name) >= 3 and name.casefold() in out.casefold():
            raise ConvertError("a player name is still in the build after stripping")
    return pobcode.encode(out)


# -- conversion -------------------------------------------------------------------------

def _name(value: Any) -> str | None:
    """A cleaned single-line name, or None when it isn't usable."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    try:
        mg.check_name(text, "name")
    except mg.SnapshotError:
        return None
    return text


def _spelling(counter: Counter) -> str:
    """The most common spelling (ties: alphabetical)."""
    return min(counter.items(), key=lambda kv: (-kv[1], kv[0]))[0]


def _share(count: int, total: int) -> float:
    return round(count / total, SHARE_DIGITS) if total else 0.0


def _price(row: dict) -> dict | None:
    price = {"low": row.get("low"), "high": row.get("high"), "listings": row.get("listings"),
             "currency": row.get("currency", mg.CURRENCY)}
    try:
        mg.check_price(price, "price")
    except mg.SnapshotError:
        return None
    return price


def convert(raw: dict, now: datetime | None = None) -> dict:
    """Turn raw per-character rows and unique prices into a validated snapshot."""
    if not isinstance(raw, dict) or not isinstance(raw.get("characters"), list):
        raise ConvertError("raw data needs a 'characters' list")
    league = _name(raw.get("league"))
    if not league:
        raise ConvertError("raw data needs a 'league'")
    taken_at = raw.get("taken_at") or (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")

    total = 0
    combo_rows: dict[tuple[str, str], list[dict]] = defaultdict(list)
    combo_spell: dict[tuple[str, str], Counter] = defaultdict(Counter)
    skill_count: Counter = Counter()
    skill_spell: dict[str, Counter] = defaultdict(Counter)
    unique_count: Counter = Counter()
    unique_spell: dict[str, Counter] = defaultdict(Counter)
    combo_uniques: dict[tuple[str, str], Counter] = defaultdict(Counter)

    for row in raw["characters"]:
        if not isinstance(row, dict):
            continue
        level = row.get("level")
        if not isinstance(level, int) or isinstance(level, bool) or level < mg.MIN_LEVEL or level > 100:
            continue
        total += 1
        used = {}
        for u in row.get("uniques") or ():
            name = _name(u)
            if name:
                used.setdefault(mg.norm(name), name)
        for key, name in used.items():
            unique_count[key] += 1
            unique_spell[key][name] += 1
        skill, asc = _name(row.get("main_skill")), _name(row.get("ascendancy"))
        if skill:
            skill_count[mg.norm(skill)] += 1
            skill_spell[mg.norm(skill)][skill] += 1
        if skill and asc:
            pair = (mg.norm(skill), mg.norm(asc))
            combo_rows[pair].append(row)
            combo_spell[pair][(skill, asc)] += 1
            combo_uniques[pair].update(used.keys())

    if not total:
        raise ConvertError(f"no characters of level {mg.MIN_LEVEL} or higher in the raw data")

    pairs = sorted(combo_rows, key=lambda p: (-len(combo_rows[p]), p))[:mg.MAX_COMBOS]
    combos = []
    for pair in pairs:
        n = len(combo_rows[pair])
        skill, asc = _spelling(combo_spell[pair])
        within = [(key, cnt / n) for key, cnt in combo_uniques[pair].items() if cnt / n >= mg.UNUSUAL_UNIQUE_SHARE]
        within.sort(key=lambda kv: (-kv[1], kv[0]))
        combos.append({
            "skill": skill, "ascendancy": asc, "share": _share(n, total),
            "uniques": [{"name": _spelling(unique_spell[key]), "share_within_combo": round(s, SHARE_DIGITS)}
                        for key, s in within[:mg.MAX_COMBO_UNIQUES]],
        })

    skills = [{"name": _spelling(skill_spell[key]), "share": _share(cnt, total)}
              for key, cnt in sorted(skill_count.items(), key=lambda kv: (-kv[1], kv[0]))[:mg.MAX_SKILLS]]

    prices: dict[str, dict | None] = {}
    for row in raw.get("unique_prices") or ():
        if isinstance(row, dict) and (name := _name(row.get("name"))):
            prices[mg.norm(name)] = _price(row)
    uniques = [{"name": _spelling(unique_spell[key]), "share": _share(cnt, total), "price": prices.get(key)}
               for key, cnt in sorted(unique_count.items(), key=lambda kv: (-kv[1], kv[0]))[:mg.MAX_UNIQUES]]

    starters = []
    for pair, combo in zip(pairs, combos):
        if combo["share"] < mg.META_SHARE or len(starters) >= mg.MAX_STARTERS:
            continue
        rows = sorted((r for r in combo_rows[pair] if isinstance(r.get("pob_code"), str)),
                      key=lambda r: -r["level"])
        for row in rows:
            forbidden = [v for v in (row.get("account"), row.get("name"), row.get("character")) if isinstance(v, str)]
            try:
                code = strip_names(row["pob_code"], forbidden)
            except ConvertError:
                continue
            if len(code) <= mg.MAX_POB_CODE_LEN:
                starters.append({"skill": combo["skill"], "ascendancy": combo["ascendancy"], "pob_code": code})
                break

    snapshot = {
        "format": mg.FORMAT,
        "source": mg.SOURCE,
        "league": league,
        "game_patch": raw.get("game_patch"),
        "taken_at": taken_at,
        "min_level": mg.MIN_LEVEL,
        "characters": total,
        "combos": combos,
        "skills": skills,
        "uniques": uniques,
        "starters": starters,
    }
    try:
        return mg.validate_snapshot(snapshot)
    except mg.SnapshotError as exc:
        raise ConvertError(f"the converted snapshot is invalid: {exc}") from None


def check_against(new: dict, previous: Path | None) -> list[str]:
    """Swing-check ``new`` against the previous snapshot file, when there is one."""
    if previous is None or not previous.is_file():
        return []
    old = mg.load_snapshot(previous)
    if mg.norm(old["league"]) != mg.norm(new["league"]):
        print(f"note: new league ({old['league']} -> {new['league']}); swing check skipped", file=sys.stderr)
    return mg.swing_problems(old, new)


def _read_json(path: Path) -> Any:
    with path.open("rb") as fh:
        data = fh.read(MAX_RAW_BYTES + 1)
    if len(data) > MAX_RAW_BYTES:
        raise ConvertError(f"{path} is too large")
    return json.loads(data.decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--raw", type=Path, help="convert this local raw-data file")
    src.add_argument("--download", action="store_true", help="download from poe.ninja (not available yet)")
    src.add_argument("--check", type=Path, help="only validate this finished snapshot")
    ap.add_argument("--previous", type=Path, help="the current snapshot, for the swing check (may not exist)")
    ap.add_argument("--out", type=Path, help="where to write the new snapshot")
    args = ap.parse_args(argv)
    try:
        if args.check:
            snapshot = mg.load_snapshot(args.check)
        else:
            if not args.out:
                ap.error("--out is required with --raw or --download")
            raw = download() if args.download else _read_json(args.raw)
            snapshot = convert(raw)
        problems = check_against(snapshot, args.previous)
        if problems:
            raise ConvertError("implausible change since the previous snapshot: " + "; ".join(problems))
    except (ConvertError, mg.SnapshotError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.out and not args.check:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"ok: {snapshot['league']} {snapshot['game_patch']}, {snapshot['characters']:,} characters, "
          f"{len(snapshot['combos'])} combos, {len(snapshot['starters'])} starters")
    return 0


if __name__ == "__main__":
    sys.exit(main())
