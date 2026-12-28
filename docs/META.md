# Meta data and the test set

## Meta data (poe.ninja)

To tell popular builds from unusual ones, Exalt Engine can use a weekly snapshot of
[poe.ninja](https://poe.ninja)'s Path of Exile 2 build statistics: which main skill and
ascendancy pairs level 90+ characters play in the current league, which uniques they use, and
rough unique prices. The server, not the AI, uses it to label builds "meta" or "off-meta", to
suggest under-used skills and cheap, rarely used uniques, and to break near-ties by price. The
data is credited to poe.ninja; Exalt Engine is not affiliated with poe.ninja.

- **You can switch it off:** set `EXALT_META_DATA=off` in your app's server entry.
- **Maintainers switch the weekly update** with the repository variable `NINJA_SNAPSHOT` (`on` or
  off). Off means no updates, and releases ship without a snapshot.
- **Not available yet:** until poe.ninja's owner allows an automated download, no snapshot is
  shipped and the engine runs in open mode (no meta labels). An old (over 21 days), thin or
  invalid snapshot is ignored the same way.

**Run modes.** The AI picks one from your words, or from the "Kind of build" choice on the viewer's
Start a build page (and the `mode` option of the "New build" prompt):

- **Open** (default): anything, popular or not ("the strongest build, meta or not").
- **Off-meta:** builds few players run. The server refuses a main skill + ascendancy pair
  used by 1.5% or more of level 90+ characters (a popular pair with an unusual unique is fine),
  and the AI gets lists of under-used skills and cheap, rarely used uniques instead of the
  popularity list. Results are marked "untested in play": Path of Building measures the numbers,
  not how a build feels.
- **Refine-meta:** start from the most popular build that fits your request ("improve the top Spark
  build", or just "check the meta" for your class) and report the gain over it, measured
  like-for-like: the original is scored once with the same realistic gear rules, as the yardstick,
  and the AI's variations of it are tuned. With no popular build that fits, the run is open.
- **Improve** ("improve my build"): your own build is the original, from your PoB code (imported
  with its own runes and soul cores, so you see "As imported" beside "Under engine rules") or from
  your description, which the AI writes as a build. Like refine-meta's original, it is re-tuned
  like-for-like and scored once. "Keep my main skill" keeps its skill in every variation; "Change
  anything" lets the skill change too, to the one you name if you name one. The class stays yours,
  and so does the ascendancy, if the build has one (a build without one may gain one). The
  variations are tuned against it, and if none beats it, your build stays the answer: a cheaper
  variation never replaces it unless it also scores higher. The report and build card show the two
  side by side, and the card's "Compare with the original" button opens them in the viewer's
  compare view (a refine-meta card shows its original the same way). It needs no meta data.

Off-meta and refine-meta need usable meta data. Without it (switched off, no snapshot, out of date,
too thin, or no popular build that fits a refine-meta request) the run is an open build, and it
says so in plain words: the AI tells you why before the run starts and again with the result, and
the build card shows it as a warning ("Open run (asked for off-meta)").

With price data, when two results are within 5% of each other the one with cheaper uniques
(rough weekly price bands; rares aren't priced) becomes the answer, and the report says so. A
result that relies on a configuration condition the server flagged is marked "verify".

Format and checks: [META_SNAPSHOT.md](META_SNAPSHOT.md).

## Test set (meta benchmark)

To say "this build does X% of the best meta build's damage", the engine scores a local test set
of popular builds with the same goal and enemy a tuning run uses. No test set ships with Exalt
Engine: you collect the Path of Building codes yourself (guides, build-of-the-week posts) and
they stay on your computer.

1. In the data folder (`~/Library/Application Support/exalt-engine` on macOS, see
   `EXALT_DATA_DIR`), make a `testset/` folder.
2. Add `testset/testset.json`, listing the builds:
   `{"builds": [{"slug": "spark-guide", "name": "…", "class": "Sorceress", "ascendancy": "Stormweaver", "main_skill": "Spark", "source": "https://…"}]}`
3. Put each build's PoB code in `testset/<slug>.txt`.
4. Run `uv run exalt-engine-cli benchmark` (`--testset DIR` for another folder, `--if-stale` to
   skip it when nothing changed).

Each build gets two numbers: **as played** (its own gear) and **re-tuned** (run through the same
optimizer, with the same gear rules as a tuning run: mid rolls, and 20% quality on rare
weapons and armour; an item that grants the main skill stays as it is). Re-rolled rings and amulets
keep the kind of their catalyst. Results compare against the
re-tuned number, which is like-for-like for rares, uniques and gems. Jewels in the tree, flasks,
charms, swap gear and corrupted gems keep their real values, so a meta build's re-tuned number can still be
a little high: a tuning run's builds have such jewels and corrupted gems only when the run starts from an
imported build that has them. Runes and soul cores count as played; re-tuned fills the sockets by the rule
every build follows, described in [HOW-IT-WORKS.md](HOW-IT-WORKS.md#the-build-card). `benchmark.json` keeps only numbers, names and sources,
never the codes. When Path of Building, the tree, the goal or the test set changes, results say
the benchmark is stale until you run the command again. A result at least 2.5 times the best
re-tuned meta build of its ascendancy (or class) is marked "verify".
