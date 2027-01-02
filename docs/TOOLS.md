# MCP tools and the build format

What your AI can call, and the build format it writes. How a tuning run uses them:
[HOW-IT-WORKS.md](HOW-IT-WORKS.md).

## MCP tools

| Tool | What it does |
|---|---|
| `list_classes` | Classes and ascendancies, as PoB names them |
| `search_skills`, `search_supports` | Gems by words/tags, with readable stat lines |
| `search_passives` | Keystones, notables and ascendancy nodes |
| `search_uniques` | Unique items by name/mods/type ("sword" finds one- and two-handed); says so when Path of Building has no uniques of a type |
| `list_weapon_bases` | Weapon and off-hand bases for rare items: damage, crit, speed, requirements, implicit |
| `get_patch_notes`, `list_patch_notes` | Official patch notes (optionally filtered to lines mentioning a skill) |
| `score_build` | Build a candidate in headless PoB and return DPS, life, ES, resistances, warnings |
| `export_pob_code` | Same, plus the build's id, a viewer link and a file holding its PoB import code (the "why" goes into PoB's Notes tab) |
| `get_pob_code` | The PoB import code for a build id (or a saved build's id), for when you ask for the code itself |
| `score_pob_code` | Recalculate any existing PoB code (with a viewer link) |
| `import_pob_code` | Turn a PoB code into a candidate build the other tools accept, listing what couldn't be carried over (items' quality above 20%, what corruption and enchantments gave a unique) |
| `optimize_build` | Make one build's rares realistic (checked against PoB's mod pools) and tune its rares and support gems for damage; returns the best version, what changed and two runners-up |
| `start_tuning_run`, `add_concept`, `close_first_pass`, `tune_concept`, `drop_concept`, `tuning_report` | A full exploration with server-kept rules (see [HOW-IT-WORKS.md](HOW-IT-WORKS.md)) |
| `start_wizard` | A guided start in four steps for a player who isn't sure what to ask for: a card with buttons in apps that show one, questions in the chat elsewhere; the answers come back as the plan to follow (a pasted PoB code is kept on your computer and passed on by its id). With the card, only the player's choices on it count: the AI gets them by a `plan_id` (if the card doesn't show, the player says so and answers in the chat, one question at a time or all in one line; "show the card" brings it back) |
| `get_version` | Which Exalt Engine is running, and whether a newer one is out (from the once-a-day update check; it says when that isn't known) |
| `make_survivable` | Re-optimize a run's winner with capped resistances and a life or energy-shield floor, and show the trade |
| `save_build`, `list_saved_builds`, `load_saved_build`, `delete_saved_build` | Keep favourite builds on your computer (one JSON file each; nothing is uploaded) |

**PoB codes stay out of the chat.** Codes are thousands of characters, and an AI that types one
out spends minutes on it and can get it wrong. So tools return a short `build_id` instead, plus
(in apps without the build card) a link such as `http://127.0.0.1:47615/b/<id>` and the path of a
file holding the code. The link opens the viewer the server runs on your computer while your AI
app is open; only this computer can reach it. Codes are kept in the `codes` folder of the data
folder until they go 30 days unused. `get_pob_code` returns a code when you ask for it.

A build opened from such a link also shows what the engine noted about it, under **From Exalt
Engine**: the same tags as the build card (Unverified, Likely understated...), why the run picked
it, what its Boss DPS is made of (where it has both hits and damage over time), and what that
number assumes. The notes are kept next to the
code; a code pasted into the viewer, or opened from a hosted copy, shows none.

The build card's last line says which Exalt Engine made the result ("Made with Exalt Engine 0.1.4"), so you
can quote it when you report a problem. A build scored before this was kept shows none.

**Loading lines.** While a build is being tuned (`optimize_build`, `add_concept`, `tune_concept`,
`make_survivable`: about 25 to 35 seconds each, up to 3 minutes for your own build), apps that show progress messages show what the engine
is doing, in plain words, at most one line every 3 seconds: "Ice Strike Monk, round 2: choosing
rare gear (Boots)." Every third line adds a light one ("Rerolling boots. Again."). They are
progress notifications only, sent when the app asks for them: the AI never reads them, and no
tool's result changes. There is no percentage (the progress value is a plain counter that only
goes up, with no total). The lines are in `src/exalt_engine/loading.py`.

## Build format

A candidate build is a small JSON object (full schema: `src/exalt_engine/build_format.py`;
example: `examples/candidate-build.json`):

```json
{
  "name": "Storm Loop Stormweaver",
  "class": "Sorceress",
  "ascendancy": "Stormweaver",
  "level": 90,
  "main_skill": { "name": "Spark", "supports": ["Lightning Attunement", "Controlled Destruction"] },
  "other_skills": [{ "gems": ["Archmage"] }],
  "ascendancy_nodes": ["Strike Twice", "Tempest Caller"],
  "passives": ["Chaos Inoculation"],
  "attribute_preference": "intelligence",
  "items": [
    { "unique": "Adonia's Ego" },
    { "base": "Sapphire Ring", "mods": ["+40% to Cold Resistance"], "slot": "Ring 1" }
  ],
  "why": "Why this breaks the game, in a few sentences."
}
```

**Tree pathing** is deliberately simple: list the keystones and notables you want, and the engine
repeatedly allocates whichever is currently cheapest to reach, along Path of Building's own
shortest path (when a name exists twice on the tree, the nearer copy is used). Travel nodes that
grant an attribute choose `attribute_preference`, which defaults to the main skill gem's colour, and
`attribute_split` can put a number of them on the others (`{"strength": 4}`). The optimizer first
puts just enough of them on the attributes the gear and gems need, then the rest on whichever
attribute gives the most damage (then life). The change list shows the split ("Attribute nodes:
4 strength, 50 intelligence") and the card's subtitle shows it too ("4 strength, rest intelligence").
An imported build scored or optimized as it is keeps its own.
Choice passives (one passive with options, such as Master at Arms' Defensive Styles: Restraint,
Abundance or Bait and Switch) take an option by its name ("Bait and Switch") or as
"Defensive Styles: Bait and Switch"; `search_passives` lists the options.
`score_build` reports `passive_points_used` against `passive_points_available` for the level (one more is
accepted, with a note: the league's bonus point, see HOW-IT-WORKS.md), and
warns when the level is too low, a slot is invalid, or a name is unknown (with "did you mean"
suggestions).
