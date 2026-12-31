# Data files and contracts

All data is generated from the pinned Path of Building checkout in `vendor/` by
Lua scripts that run inside headless PoB (`scripts/pob-lua.sh <script.lua> ...`).
Generated files are committed so the MCP server and the viewer work without a rebuild.
Regenerate everything with `scripts/export_data.sh` after bumping `POB_COMMIT`.

Game data (names, stat text, tree layout) is (c) Grinding Gear Games; see NOTICE.md.

## Running Lua inside headless PoB

```
scripts/pob-lua.sh /abs/or/relative/script.lua [args...]
```

* `local boot = require("pob_boot")` loads PoB. Afterwards PoB globals exist:
  `build`, `main`, `data`, `newBuild()`, `loadBuildFromXML(xml)`; `main.uniqueDB.list`
  is fully loaded (keys are `"Name, Base Type"`, values are PoB `Item` objects).
* `print` goes to stderr; write machine output with `boot.emit(table)` (one JSON line on stdout)
  or to a file using `boot.json.encode`.
* `boot.args` holds the script's arguments (PoB clobbers the global `arg`).
* The working directory is `<PoB>/src`, so pass absolute output paths.

## viewer/data/tree.json  (written by `src/exalt_engine/lua/export_tree.lua`)

```jsonc
{
  "treeVersion": "1_0",
  "bounds": { "minX": -24085.7, "minY": -24497.6, "maxX": 24441.8, "maxY": 24694.8 },
  "classes": [
    { "id": 7, "name": "Sorceress", "startNode": 54447,
      "ascendancies": [ { "id": 1, "name": "Stormweaver", "startNode": 12345 } ] }
  ],
  "nodes": {
    "61985": {
      "n": "Heavy Snows",          // display name
      "t": "Notable",              // Normal | Notable | Keystone | Socket | ClassStart | AscendClassStart
      "x": 423.1, "y": -16416.1,   // PoB world coordinates (y grows downward)
      "s": ["Targets can be affected by two of your Chills at the same time"],
      "a": "Stormweaver",          // ascendancy name, only on ascendancy nodes
      "attr": true,                // only on attribute (+Str/Dex/Int choice) nodes
      "q": true                    // only on campaign quest rewards (Path of Building 0.27.0 on): free, not points
    }
  },
  "edges": [
    [100, 200],                    // straight connection between node ids
    [300, 400, 10.5, -20.1, 162]   // arc: both nodes on the same orbit; centre (cx, cy), radius r
  ]
}
```

Ascendancy nodes sit in their own area of the coordinate space. Several classes share
a start node (e.g. Witch and Sorceress).

## src/exalt_engine/data/*.json  (written by `src/exalt_engine/lua/export_data.lua`)

`meta.json`: `{ "pobCommit": "...", "pobVersion": "0.26.0", "treeVersion": "1_0", "generated": "<ISO date>", "counts": {...} }`
From Path of Building 0.27.0 it also has `questNodes`, the campaign quest rewards' passives: `[{ "id": 46213, "name": "Gembloom
Skull", "usual": true }, ...]`. Every build gets the `usual` ones (`lua/quest_rewards.lua`), so the importer leaves them all out.
(`pobVersion` is Path of Building's own version number, from its `manifest.xml`.)

`skills.json` / `supports.json`: list of gems
```jsonc
{ "name": "Spark", "gemId": "Metadata/Items/Gems/SkillGemSpark", "skillId": "SparkPlayer",
  "tags": ["spell", "lightning", "projectile"], "color": "int",     // str | dex | int | none
  "reqLevel": 1, "description": "...", "stats": ["..."],         // stats: readable lines at natural max level
  "weaponReq": "One Hand Mace, Two Hand Mace",                   // optional: weapon types the skill needs
  "activeSkills": 2 }                                             // optional, skills.json: active skills the gem gives, when more than one
```

Gems granted only by items, the passive tree or ascendancies, and legacy gems, are left out.

`passives.json`: notables, keystones and ascendancy nodes (small passives omitted)
```jsonc
{ "id": 61985, "name": "Heavy Snows", "type": "Notable", "ascendancy": "Stormweaver", "class": "Sorceress", "stats": ["..."] }
```

`classes.json`: base classes with their ascendancies, sorted by name (feeds prompt suggestions)
```jsonc
{ "class": "Warrior", "ascendancies": ["Smith of Kitava", "Titan", "Warbringer"] }
```

`uniques.json`: one entry per unique
```jsonc
{ "name": "Adonia's Ego", "base": "Siphoning Wand", "itemType": "Wand", "reqLevel": 65,
  "implicits": ["Grants Skill: Level (1-20) Power Siphon"], "mods": ["+(100-150) to maximum Mana", "..."] }
```
One that can have different lines also has `picks`: how many it has of each choice, Path of Building's default,
and the lines each option gives (`desecrated`: lines the item itself raises)
```jsonc
"picks": [{ "count": 1, "default": ["Lightning"],
  "from": [{ "name": "Lightning", "lines": ["+(30-40)% to Lightning Resistance", "Cannot be Shocked", "..."] }, "..."] }]
```

`bases.json`: weapon and off-hand bases a rare can be built on (droppable, and the one PoB means by the name),
by type then level
```jsonc
{ "name": "Bastard Sword", "itemType": "Two Hand Sword", "hands": 2, "reqLevel": 5, "reqStr": 9, "reqDex": 8,
  "damage": { "physical": [12, 22] }, "critChance": 5, "attacksPerSecond": 1.25,
  "subType": "Evasion",           // optional: shields' Armour, Evasion, ...
  "implicit": "Grants Skill: Parry", "block": 20 }   // optional
```

## Search API (`src/exalt_engine/search.py`)

The MCP server imports these; each returns a list of plain dicts (JSON-serialisable):

```python
search_skills(query: str = "", tags: list[str] | None = None, limit: int = 20) -> list[dict]
search_supports(query: str = "", tags: list[str] | None = None, limit: int = 20) -> list[dict]
search_passives(query: str = "", node_type: str | None = None, ascendancy: str | None = None, limit: int = 20) -> list[dict]
search_uniques(query: str = "", item_type: str | None = None, limit: int = 20) -> list[dict]
search_bases(query: str = "", item_type: str | None = None, max_level: int | None = None, limit: int = 30) -> list[dict]
no_uniques_note(item_type: str) -> str | None   # why a type has no uniques at all, else None
suggest(name: str, kind: str, limit: int = 5) -> list[str]   # kind: skill|support|passive|unique; fuzzy "did you mean"
```

`node_type`: without `ascendancy`, "Notable"/"Keystone" return main-tree nodes and "Ascendancy" returns
any ascendancy node; with `ascendancy`, `node_type` narrows within that ascendancy.

`query` matches case-insensitively against names and text (every word must match somewhere).
`limit` is capped at 100.

## PoB codes

A PoB code is the build XML (root `<PathOfBuilding2>`), zlib-compressed and then
base64-encoded with the URL-safe alphabet (`-`, `_`). Padding may be missing.
Example: `examples/sample-pob-code.txt` (decoded: `examples/sample-build.xml`).
