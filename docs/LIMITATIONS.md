# Known limitations (v1)

What Path of Building and Exalt Engine don't cover yet. The numbers come from Path of Building's
calculations, so check a build in Path of Building before you spend currency on it.

- Numbers come from Path of Building, with PoB's default configuration (no flasks, charges or
  conditional buffs unless you set `config`). PoB doesn't model every mechanic; unmodelled item mods
  come back as warnings.
- Some skills are counted differently from what Path of Building shows, closer to how they play on a boss, and
  the result says so. A skill Path of Building shows per use (Sunder, Leap Slam, Geyser, Worldcutter and others)
  is made per second where its use rate is known: damage per use x uses a second, used back to back. Flameblast
  is a full 10-stage channel, with 0.6 s added for its release. A skill a totem uses is one totem's damage, and an
  Ancestral Warrior Totem uses its skill once every 150% of that skill's attack time. Barrage's repeats are left
  out, as Barrage empowers only your next attack (three with Olroth's Conviction) and then goes on cooldown.
  The damage buffs of Freezing Mark, Voltaic Mark, Mana Tempest and Mana Battery are left out too: a build has them
  only some of the time (after the marked enemy is Frozen or Electrocuted; while standing in the storm; for 8
  seconds after using a mana flask).
- Rare items are "stat targets": PoB accepts any mod lines, so check that they can actually roll.
- Pathing is greedy shortest-path, not optimal point usage, and the engine never picks tree jewels itself. An
  imported build keeps its own, as rolled (see below). Two of them are kept because some of its passives
  need them: From Nothing and Split Personality, which let passives be taken without a path to them and do
  nothing else. Tuning such a build keeps them in every version whose tree still has their sockets (for
  passives listed by name, Split Personality's can still be given a longer path than they need, when the
  jewel's socket is further away); a run's builds made from scratch never have one. Controlled Metamorphosis
  does the same but changes resistances too, and isn't kept: a build that needs it can go over its passive
  points here. The import says so first, and a tuning run's refusal repeats it. Builds are ranked on one
  weapon set: Boss DPS is the main skill alone, in the set it is used in. An imported build saved on weapon
  set 2 is scored with its set-2 weapons (set 1's are kept as swap gear), and as set 2: Rigwald's Ferocity
  gives other bonuses in each set. A build that isn't imported is always scored as set 1. Weapon-set
  passives are kept per set only for an imported build that includes a skill of its other set in Path of
  Building's Full DPS: that build also gets PoB's Full DPS of both sets, shown beside Boss DPS as an
  estimate (every included skill as if it ran all the time, swap time not counted); it never changes the
  ranking. Builds Exalt Engine writes have no weapon-set passives. Weapon set 3 isn't supported: a build
  saved on it is scored with set 1, and skills used only in set 3 are dropped.
- Minion damage, companions included, isn't counted. A build whose main skill is a minion or companion gets a
  note instead of a Boss DPS and can't be improved, and the Boss DPS of a build with a
  damaging skill of its own leaves out what its minions add.
- Tree jewels and corrupted gems come only from an imported Path of Building code, and only that build and a
  tuning run started from it have them. A version of it keeps each jewel in its own socket when its tree
  takes that socket, or something the build keeps grants it, such as Voices (same class only), and a
  corrupted gem's level and quality where it uses the same gem; nothing swaps or re-rolls them, and the
  result says which are used. A jewel's lines are checked against Path of Building's data, and one it
  doesn't have is left out with a warning. Many codes write a Time-Lost jewel's lines without "Passive
  Skills in Radius also grant", so Path of Building counts each once. The jewel has those words in the game, so
  Exalt Engine puts them back, on an imported build and on a code it scores as it is: such a line counts for each
  Small or Notable passive taken in the radius, as its words say, and the number differs from Path of Building's for the same code (the result says so, and
  the code it gives you has the words). A line that could just as well be the jewel's corruption, or whose value
  the jewel can't roll, stays as written and counts once. Of a Timeless Jewel (such as Heroic Tragedy) only the keystone it changes is counted. Jewels in
  gloves aren't kept.
- Catalysts too come only from an imported code: the kind and quality on its amulet, rings and tree jewels,
  no other item's (Grasping Mail's is left out). A re-rolled ring or amulet, or one a version of the build has in
  the same slot (same character class only), gets the same kind, with no more quality than it can have: 20%, or more
  on a Breach Ring. The essence mod "+20% to Maximum Quality" and the 10% of a Vaal Catalysing Infuser stay
  with the piece that has them. The engine never picks a catalyst, so a build that isn't
  imported has none. (Scoring or saving a build outside a tuning run takes it as it is sent.)
- An imported build's uniques keep their own rolls, and so does any build of a tuning run started from it that
  uses the same unique; every other unique has average rolls (the result says which is which). A line of a
  unique counts with its roll when the code has that line as Path of Building's data has it, range included;
  a line rolled in another range (an older version's) counts with its number where that fits today's range and
  stays at the average past the end of it. A number written without its range that is outside today's counts as
  the nearest end. A line that isn't there stays at the average. Not kept: what corruption and enchantments gave
  a unique, its own quality, and an older version of a unique that only game patches changed (today's version is
  used: lines it has that yours doesn't still count, at average rolls where they roll, and lines only yours has
  are left out). The import says each of these. (Scoring or saving a build outside a tuning run takes the rolls,
  lines and Legacies it is sent.)
- Some uniques drop with different lines: Morior Invictus, Loreweave, Grip of Kulemak, The Unborn Lich,
  The Watcher in the Dark, Atziri's Splendour, The Fallen Formation, Sunsplinter, Serpent's Egg,
  Byrnabas, Cursecarver, Guiding Palm, Darkness Enthroned and The Vertex. An imported one keeps its own,
  on every build of the run that uses the same unique. A line that can't be found on it counts nothing,
  and the import says how many; when none can be found it has Path of Building's default lines, and the
  import says so. One that isn't imported has the default lines, and the result says which; the engine
  never picks them. The Unborn Lich hasn't been checked against a real staff. Path of Building can read
  two of Loreweave's lines as one (Fire Damage instead of Physical Damage from Bleeding, and Curses that
  affect Hexproof Enemies), so the result can show both or neither for a piece that has one, and a code
  from Path of Building can leave out the second. The numbers of The Unborn Lich's hidden lines, written
  without their ranges, count at average rolls, as the staff itself raises them. The Watcher in the
  Dark's hidden line is treated the same way.
- An imported Mageblood keeps its own four Legacies, on every build of the run that uses the belt; if
  the four can't be read, it has the default four and the import says so. A belt that isn't
  imported has Path of Building's default four (Amethyst, Basalt, Bismuth and Diamond), and the result says so; the
  engine never picks Legacies.
- With gear that lowers how many enemies it takes to be Surrounded (Constricting Command), Path of
  Building can count the boss alone as enough. The result then says how near the boss has to be.
- An imported build's own runes are replaced by the engine's socket rule when it is tuned, so its number then
  differs from Path of Building's for the same code.
- The optimizer finds a strong version of a build, not always the strongest: it changes one thing at a time and rolls
  the gear twice, so it can miss a support that only pays off with other gear (one that allows critical hits, on gear
  rolled while Controlled Destruction ruled them out).
- Choice passives: the optimizer doesn't try their options. One with no option asked for (often one
  on the way to another, such as Formative Years) has Path of Building's first option, and the
  report and card say that. A passive that needs a particular option (Lightning Strikes needs
  Lessons in War set to Brinerot) sets it.
- The PoB process stays running between calls for speed (about 0.2 s per build after a ~2 s start)
  and settles around 1 GB of memory after many builds. It restarts itself after any error.
- Item slots are the usual gear slots, flasks and charms; special slots, such as jewel sockets in gloves, aren't supported.
- `uvx exalt-engine@latest` checks PyPI for updates when your app starts it, so it needs a network
  connection; use `setup --pin` to stay on one version offline.
- Viewer: stats are the ones saved in the code (not recalculated); bloodline ascendancy nodes are
  drawn dimmed; a couple of exact half-circle connections may curve the other way from PoB.
- Patch notes: v1 reads the official forum. The 1.0.0 notes are published on pathofexile2.com, which
  needs a browser; the tool returns that link instead of the text.
