# Meta snapshot (poe.ninja)

`src/exalt_engine/data/ninja_snapshot.json` tells the engine which Path of Exile 2 builds are
popular ("meta"). It is a weekly summary of [poe.ninja](https://poe.ninja)'s PoE2 build
statistics for the current challenge league (softcore trade). Data credit: poe.ninja.
Exalt Engine is not affiliated with poe.ninja.

**Not available yet.** poe.ninja refuses automated requests until its owner allows an address,
so no snapshot is shipped and the engine runs in open mode. Everything except the download is
built: the converter, the checks and the weekly workflow.

## Format (version 1)

```jsonc
{
  "format": 1,
  "source": "poe.ninja",                  // credit; must be exactly this
  "league": "Rise of the Abyssal",        // single line, at most 60 characters
  "game_patch": "0.4.2",                  // the patch the data was sampled on
  "taken_at": "2026-12-14T06:00:00Z",     // ISO 8601, UTC
  "min_level": 90,                        // only level 90+ characters are counted
  "characters": 41234,                    // level 90+ characters sampled
  "combos": [                             // (main skill, ascendancy) pairs, at most 500
    { "skill": "Spark", "ascendancy": "Stormweaver",
      "share": 0.043,                     // fraction of all level 90+ characters
      "uniques": [                        // uniques used by >= 2% of this pair's characters, at most 100
        { "name": "Adonia's Ego", "share_within_combo": 0.31 } ] }
  ],
  "skills": [ { "name": "Spark", "share": 0.061 } ],        // main-skill share, at most 500
  "uniques": [                                                // at most 1000
    { "name": "Adonia's Ego", "share": 0.012,                // fraction of characters using it
      "price": { "low": 3, "high": 6, "listings": 41, "currency": "exalted" } },   // or null
    { "name": "Kalandra's Touch", "share": 0.001, "price": null }
  ],
  "starters": [                           // one per popular combo (>= 1.5%); may be empty
    { "skill": "Spark", "ascendancy": "Stormweaver", "pob_code": "eNrt..." }
  ]
}
```

An optional `"note"` (text, at most 500 characters) is allowed; the test sample uses it to say
its numbers are made up.

### Checks (`exalt_engine.metagame.validate_snapshot`)

- Every field above is required, of the right type, and no other fields are allowed.
- Shares are numbers from 0 to 1. Names are single-line text of 1–80 characters.
- No duplicates: names compare case-insensitively, with whitespace collapsed and apostrophes ignored.
- Combo shares add up to at most 1, and so do skill shares; a skill's pairs add up to no more
  than the skill's own share. Every starter belongs to a listed combo.
- Prices are in exalted orbs, `low <= high`, `listings` a whole number.
- The file is at most 8 MiB, starter codes at most 200,000 characters.

### Swing check (`metagame.swing_check(old, new)`)

Within the same league, a new snapshot is refused when any combo at 2% or more (in either
snapshot) grew or shrank by more than 4×, or when more than half of the previous top 20 combos
are missing. A new league skips the check.

## When the engine uses it

`metagame.availability()` returns the snapshot, or no snapshot and the first reason that applies:

1. `EXALT_META_DATA=off` (also `0`, `false`, `no`): "meta data is switched off"
2. no file: "no meta snapshot"
3. fails the checks: "invalid meta snapshot: ..."
4. older than 21 days, or taken on a different major.minor game version than the engine's data:
   "snapshot is from <date>/<patch>". The engine's version comes from the passive tree version
   in `data/meta.json` (`"1_0"` is 1.0); Path of Building keeps one tree per major.minor version,
   so point releases are not compared.
5. fewer than 5,000 characters: "too few characters in the snapshot"

`EXALT_META_SNAPSHOT=<absolute path>` reads another file instead (tests, manual runs).
Without usable data, the "off-meta" and "refine-meta" modes fall back to "open".

## Making a snapshot

```bash
python3 scripts/ninja_snapshot.py --raw raw.json --previous src/exalt_engine/data/ninja_snapshot.json --out new.json
python3 scripts/ninja_snapshot.py --check new.json --previous src/exalt_engine/data/ninja_snapshot.json
```

The raw input it expects (an assumption until the real export is available) is described at the
top of `scripts/ninja_snapshot.py`: per-character rows (level, ascendancy, main skill, uniques,
optionally a PoB code) and unique price rows. Starter PoB codes are cleaned before they are
stored: account and character hashes, the import link, league and realm, the Notes text,
imported party members and spec/set titles are removed, and a code that still contains the
character's own account or character name is skipped.

The weekly workflow `.github/workflows/ninja-snapshot.yml` runs only when the repository variable
`NINJA_SNAPSHOT` is `on`: download, convert, validate, swing-check, then a pull request with the
new file for a human to merge. Off (or unset) means no updates; releases ship without a snapshot
as long as none is committed.
