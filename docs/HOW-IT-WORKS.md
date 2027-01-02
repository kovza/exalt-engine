# How it works

What happens in a tuning run, what the build card shows, and the rules every build is scored by.

## How a tuning run works

The AI designs; the server optimizes, scores and enforces the rules, so a run can't quietly skip
steps or keep a worse build.

1. **Concepts.** The AI proposes 4–5 different ideas. Each is optimized once: invalid rare mods are
   removed, free affixes and empty armour/jewellery slots get realistic mods (item level 82, mid
   rolls, at most 3 prefixes and 3 suffixes), and support gems are swapped where that helps.
   New jewellery gets the base whose implicit helps most, checked again once the build has
   settled. Magic (1 prefix + 1 suffix) and normal items were tested as per-slot challengers on
   the example builds, with and without survivability constraints, and never beat the realistic
   rare: a rare can carry the same mods and more, and rarity changes neither requirements nor
   Path of Building's numbers. So the optimizer doesn't try them.
   Before that, a concept that wouldn't be a fair test is refused for free, like a setup mistake:
   an item it asks for that can't be equipped, or a tree that leaves more than 8 passive points
   unspent (a thinner tree would lose for that alone).
   A build imported from a Path of Building code keeps its tree jewels and corrupted gems as they are. In a run
   started from it, each version uses a jewel when it has that jewel's socket and a corrupted gem when it uses the same
   gem; the result says which are used. The engine never picks or re-rolls a jewel. The
   kinds of catalyst on its amulet and rings stay too: a re-rolled piece, or a version's, gets the kind its slot had.
   Its uniques keep how they rolled, on every build of the run that uses the same ones; any other unique has average rolls.
   A unique that can have different lines (Morior Invictus, Loreweave...) keeps its own the same way, and a Mageblood its Legacies.
2. **Cut.** Concepts scoring under half of the best are dropped, with the numbers. The best two are
   tuned; the rest wait in reserve. A concept whose main skill has damage Path of Building doesn't
   count (likely understated) goes to reserve instead of being dropped, unless the leader uses the
   same skill.
3. **Rounds.** The AI changes a kept concept (passives, uniques, supports...) and the optimizer
   re-tunes it. An armour or jewellery slot the round leaves empty gets the concept's best build's item; weapons
   aren't copied, so a round that leaves out the best build's weapon (or, with the same weapon, its off-hand) is
   refused before scoring, without using the round, unless leaving it out is the change (`no_weapon`). A run has 6 rounds in total, at most 3 per concept. A concept stops when a round
   improves its best by less than 5%, except the run's leader: it gets one more try in another
   direction, and stops after two such rounds in a row. A concept that breaks twice in a row is replaced by the best
   reserve, from the same 6 rounds.
4. **Answer.** The best build seen anywhere in the run, with its build id and viewer link, damage
   and defenses, every round's numbers, and the runners-up.

**Asking for a skill.** When you name a skill ("a Spark build"), that skill is the one scored, with
no extra question. The AI may also try up to two alternatives that use your skill only for clearing
with a different skill for bosses. Alternatives are scored once and never become the answer, but
if one does at least 1.25× the boss damage it is shown next to the result (for example "Spark for
clearing with Arc for bosses: 2× the boss damage of the best Spark build"), so you can pick it.
The AI asks which skill should handle bosses only when your request leaves it unclear ("Spark for
mapping"). With no skill named, it picks clear and boss skills freely.

The goal is the most damage against a Pinnacle boss (Path of Building's default enemy: level 82,
50% elemental resistance); builds can't change that enemy. Defenses are always shown, but not
optimized; ask for a survivable version to see the trade (for example "−18% DPS, +2,400 life").
Settings about the enemy's state (for example "Enemy was Hit by Fire Damage?" for Elemental
Equilibrium) are allowed; only settings that change the enemy itself (level, resistances, armour,
damage) are refused. Configuration conditions (charges, buffs, enemy ailments) start off; when the AI switches one on,
the server looks for something in the build that creates it (Path of Building's own source check,
then a word match) and flags it if it finds nothing. Flagged conditions still count, so read the
flags. A round must keep the concept's main skill, class, ascendancy and level; gems above level
or quality 20 are refused. A build must also be playable as built, measured with Path of
Building's own numbers: the passive tree within the points the character has (paths to the
chosen nodes included), at most 8 ascendancy points, the main skill's weapon equipped, gems no
higher than the character's level allows, the main skill's cost payable from the mana left after
reservations, spirit not over-reserved, and attribute requirements met. The problems the
optimizer can't fix (passive and ascendancy points, the weapon, gem levels) are refused before
anything is scored, with the exact fix ("uses 147 points … has 114: remove 33 (32 with the league's
bonus point)"), and nothing is recorded. That bonus point is one passive point beyond levels and
quests: once a league's first level 100 character has been sacrificed, [every player in the league
can claim it](https://pathofexile2.com/news/12548) at the Site of the Chosen. A build that uses it
is accepted, and its result says so; the number of points the AI is told to design to leaves it out.
The optimizer avoids gear that leaves the skill unpayable or requirements unmet; a build still
unplayable after that gets no damage number, can't be the answer or a runner-up, and the result says
exactly what failed.

Setup mistakes are free. A build that isn't playable or doesn't work (unknown main skill, no
damage, a Path of Building error) is refused without using a concept slot or a tuning round, and
the AI gets the exact error to fix; the third refusal in a row for the same concept or round is
final (a new concept is recorded as dropped, a tuning concept stops, and no round is charged).
Path of Building stopping (a crash or time-out) is retried once and never charged. If a run
would end with rounds left while its leading concept was never tuned, those rounds go to it.
When fewer than 3 concepts produce a playable build, closing the first pass first offers a
top-up (more concepts); a run closed with fewer is marked thin, and the AI tells the user. A full run is about 11 tool calls of 25–35 seconds each
(measured on an Apple Silicon Mac), so roughly 5 minutes plus the AI's thinking time. One that starts from your own
or a popular build takes 10 to 15 minutes: its bigger tree takes 1 to 2 minutes a call, and adding the original up to 3 minutes. The
optimizer's search is a fixed number of evaluations, not a time limit, so a slower computer takes
longer but finds the same builds. Only a computer about three times slower than that Mac, or a
somewhat slower or busy one with an imported build, reaches the 90-second safety limit; the result then says it timed out, and may differ from a faster
computer's. Runs are kept for 7 days in the data folder.

## The Start wizard

Not sure what to ask for? Say so, or ask for "a strong build" and nothing more, or choose **Start here
(guided)** among the prompts, and the AI opens the Start wizard: four short steps.

1. **What would you like?** A new build, improve my build, or Surprise me (the AI picks the class,
   ascendancy and main skill; it goes straight to the last step).
2. **Class and ascendancy** (the ascendancy can be left to the AI), or **your build**: its Path of
   Building code, or a few sentences about it.
3. **Main skill** (with suggestions as you type, or left to the AI), or for your own build, **keep
   your main skill** or change anything.
4. **Kind of build**: the strongest, meta or not (the default), something few people play, or an
   improved popular build. Then **Start**.

The card's last line says which Exalt Engine is running, and whether it is up to date when the daily update
check knows. You can also ask in the chat: "What version of Exalt Engine do I have?"

In apps that show cards, the steps are buttons on a card, with the class portraits; **Start** sends
a short message in your name, such as "Start my build with the Exalt Engine wizard: a new Sorceress
build (Stormweaver), around Spark, ...", and the AI starts the run. Only your choices on the card start
it: the card hands them to the server itself (with `start_card_choose`, a tool only the card can call),
the message names the plan the server kept, and the AI's own answers are refused (AI apps keep tools like
that one away from the AI). If the card doesn't show, say so and the AI asks the steps in the chat. Elsewhere
the AI asks the same questions in the chat, and is told never to fill in an answer you didn't give. Either way the run is the same as from the prompts or the Start page. A
pasted Path of Building code is kept on your computer and passed on by its id, so the AI doesn't
copy it out.

## The build card

AI apps that support [MCP Apps](https://github.com/modelcontextprotocol/ext-apps) show the results
of `tuning_report`, `make_survivable` and `load_saved_build` as an interactive card in the chat:
class and ascendancy, main skill and supports, boss DPS, life, energy shield and resistances, the
run's labels and notes, and a bar for each concept the run tried. Its buttons open the build in
the viewer, copy the PoB code, make the build survivable (the card then switches between the two
versions) and save it to your builds; the AI is told what you did. The card gets the code and
link from the server itself (with `card_build_links`, a tool only the card can call), so the AI
never handles them there. Other apps show the same results as text, with a viewer link and a code
file, so nothing is lost without it.

The card says plainly what the numbers rest on: the answer's bar is highlighted whatever happened
to it later, an answer no tuning round improved is tagged **Untuned**, the configuration conditions
its Boss DPS assumes are listed under it, a hit's Boss DPS is split into hit and damage over time
when it has both, warnings come first and the other notes sit in one labelled panel, a gem's effects
Path of Building doesn't count are one plain line with the effects behind a **PoB detail** pill
("so real damage is likely higher" only when the number is tagged **likely understated**), a tag's
reason opens under its strip of pills on a tap, concepts are sorted by score with tags they all
share shown once above them, each concept's
name starts with its main skill, a failed setup and its retry are one row with no empty
bar, "too weak (35% of the best)" is told apart from a setup error, and a build that can't be
played as built (a saved build from before a game patch, say; a tuning run never picks one) gets a
red banner with a **Fix it** button that asks the AI to fix it.

When a newer Exalt Engine is out, the card shows one line about it above the build: the version,
the Path of Building version it brings if it brings one, and how to restart the server in your app.
See [Updating](SETUP.md#updating) for how the server finds out.

**Concepts tried** is its own panel, numbered in score order. A row that can be opened shows a
**›** and highlights under the pointer, and the build on show is outlined.

A concept that made a working build (a runner-up, an unverified one, or the original in an
**Improve** run) opens from its bar into the same view as the answer, with how it stands against
the answer ("Runner-up: 80% of the answer's Boss DPS"). There it can be opened in the viewer,
saved, compared with the answer side by side, or handed to the AI with **Tune this one**, which
starts an Improve run from exactly that build (`start_tuning_run` with `build_id`). The original
has no **Tune this one**: it is the build the run started from. The panel stays under it, with that
row outlined, so you can step from build to build; **← Back to the answer** at the top, or the answer's
row, goes back. Concepts dropped for scoring under half the best stay plain rows.

Some skills spend something on every use that Path of Building doesn't count, so it scores them as if
used nonstop: Eviscerate spends a Frenzy Charge, Hammer of the Gods spends Glory. A build whose main
skill does that with no way to get it in a boss fight (charges from kills don't count, so Killing Palm, Rending
Dash and Cull the Weak aren't a way; nor are gems that only react to charges or use them up, such as Charged Sparks
and Charge Regulation, or supports on a skill they can't support or the build has no weapon for) is **unverified**:
it can't be the answer while a fully counted build exists, and the report shows it beside the answer
instead. Glory skills are always unverified, since Glory builds up between uses. Engage, Disengage and
Frenzied Riposte give Frenzy Charges only by consuming Parried, so they count as a way to get them only in a
build with something that applies Parried: a Parry in either weapon set (from a buckler or targe, a Parrying
Dagger in the off hand, two one-handed swords, or a Flourished or Balanced Longsword), Makoto's Perfect Draw,
Greentusk in the off hand (for Engage), Redirection (a quarterstaff's), Refutation with Runic Ward, or Raise Shield with Bastion of
Light. How often a boss's hits can be parried isn't checked. Some skills that give charges also need their own weapon
in the build, in either hand of either weapon set: Engage a sword, Disengage a spear, Siphoning Strike a
quarterstaff (or Hollow Palm Technique and empty hands), Boneshatter a mace (or Facebreaker and empty hands),
Wing Blast a talisman, and Magma Barrier a shield.

Some supports get the same treatment: Path of Building gives their bonus on every use but doesn't
count what they need or spend (checked by hand against its skill data). Hit and Run can only be used
after moving 10 metres; Ferocity spends a Frenzy Charge, Rageforged spends Rage, Concoct and Ambrosia
spend flask charges. The optimizer never adds one, and a build that asks for one is scored but
unverified.

The optimizer also never adds a support whose cost, need or bonus isn't counted right. For example: ones that
cost Runic Ward or life, need minions, need an ailment they stop the skill inflicting (Immolate, Bleed IV) or have a
cooldown (Hourglass), Close Combat on a skill that isn't melee, and any that Path of Building marks as no longer
obtainable. A build that already has one of those whose number can't be trusted keeps it in every version, and
the result says what isn't counted; it isn't unverified for that. A support another skill uses can be used again,
as in the game (Lineage supports, one per character, are never added).

The main skill's mana has to last, too. What comes back each second is regeneration, leech with mana
on hit, and one mana flask: the build's own (Flask 2), or else a plain one on the best base its level
allows at 20% quality. The flask counts at the rate its charges come back (from "charges per second"
mods: kills don't count in a boss fight), so with nothing refilling it, it gives nothing a second; a
full flask is noted but not counted, as no fight length is assumed ("increased flask charges gained"
isn't counted either, so the flask is if anything undercounted). A cost paid in life instead
(Lifetap) is checked the same way against life regeneration and leech. With Eldritch Battery,
energy shield pays first and mana after, so both pools' regeneration and leech count, and the mana
flask (energy shield recharge isn't counted: being hit stops it).

Barrage's repeats aren't in Boss DPS. Barrage empowers only your next attack (three with Olroth's Conviction),
then goes on cooldown, and casting it takes time you could attack in; each repeat also makes the attack 5%
longer. Path of Building counts the repeats on every attack: version 0.27.0 adds 1 to 2%, and 0.28.0 about
doubles the number of a bow or spear build that has the gem. In a steady boss fight a fast attack gains nothing
from it without Frenzy Charges, so it's left out for every build. The result says so, with what one empowered
attack deals in all beside it, and that figure never ranks. This undercounts slow, heavy attacks (a few percent
at one attack a second, more for a charged shot such as Snipe) and builds that refill their Frenzy Charges
quickly. Barrage's own mana cost isn't counted either.

Four damage buffs aren't in Boss DPS either, though Path of Building counts them all the time. Freezing Mark
and Voltaic Mark give extra Cold or Lightning damage only for a while after the marked enemy is Frozen or
Electrocuted, and Mana Tempest's extra Lightning damage lasts only while you stand in the storm and can pay for
it: it drains mana faster the more you spend, which the mana check doesn't count. Mana Battery is the same
storm for 8 seconds after each mana flask use (no item in Path of Building's data grants it yet). How often a
build has them up against a boss isn't in the data, so they're left out for every build, a pasted code included
(so its number is below what Path of Building shows). The result says so, with what Boss DPS would be with each one up. That
figure never ranks. A build that freezes or electrocutes bosses often is undercounted by this.

A skill a totem uses (Ancestral Warrior Totem, Spell Totem, Mortar Cannon, or a totem gem's own
attack) is scored as one totem's. An imported build keeps such a totem, and so do variations of it with
the same main skill. Path of Building leaves some of it out or counts it differently, so Exalt Engine
puts this right:

- **Attack rate.** An Ancestral Warrior Totem conjures a warrior "every 150% of socketed Attack time",
  so its skill is used a third less often than Path of Building has it.
- **One totem everywhere.** Its hits, bleeding, bonuses per totem, defences and mana are all for one
  totem. "# of Summoned Totems" in the configuration isn't used.
- **Mana.** You pay the skill's cost each time a totem uses it, and the cost of placing a totem (if it
  has one) once in its lifetime. Font of Mana's leech counts as income; the result then says it works
  only while you stand within 4 metres of your totems.
- **Charges.** A totem that takes charges to place needs a way to gain them, or its number is
  unverified. With Ancestral Bond none are needed.

With Ancestral Bond the result also says how many totems the build can keep up (by its totem limit, Spirit and mana). That
count never multiplies Boss DPS. It matters in one place: when you improve a build that keeps up several
totems, another version goes before yours only if it also deals over 1% more with all the totems each
can keep up (every totem's hits, and damage over time once). When your build with better supports deals
the most that way, that is the version to beat. One that only hits harder with one totem is
shown beside yours, with the reason. The same holds when a run starts from a popular build.

A build like that is re-tuned twice: once for one totem, and once so its mana and Spirit pay for as many totems as
the build you gave keeps up. One that beats yours on both counts, one totem and all of them up, goes before one
that doesn't. When both do, the higher Boss DPS goes first; when neither does, the one that
deals more with all its totems up. The other is shown beside it when they differ by over 10%. A support that allows
only one totem (Splinter Totem, Cirel's Cultivation) makes it one, and the optimizer never adds Splinter Totem.

The optimizer first finds the most damaging build. If that one can't pay, it buys sustain back at the
lowest damage cost it can, one change at a time: a cheaper support, or a rare affix for mana
regeneration, leech, maximum mana or flask charges. The version that sustains is then the answer,
unless it costs more than 30% of the damage: past that, the stronger version stays the answer. Either
way the card says what it costs ("**Mana fix**: paying for it cost 12% of Boss DPS"), and above 10%
you get both versions, each with its number and its own link. This step is sized in evaluations, like
the search, so the answer doesn't depend on how fast your computer is.

The search changes one rare at a time, so what the build must have (attributes, Spirit) can stay stuck on the
piece it rolled first, usually the weapon, in place of a damage mod. So it then rolls the free mods of
every rare a second time, the last piece first. If that gear is better, it pays for its mana too, and
its versions are scored beside the first ones: the best of all of them is the answer, by the rules
above. When the second gear deals the same damage, the first stays, unless the second meets a requirement
or comes nearer a sturdier version's target. When the first roll's answer is one whose mana lasts, a
stronger version from the second roll whose mana may not last never takes its place, even when the answer
is over 30% below it, or misses a sturdier version's target that the other reaches: the other is shown
beside it. And for a sturdier version that can't reach its targets either way, the second
roll's gear is used only when it's at least as close to every target and deals at least as much damage.
The second roll looks at damage, like the first, so resistances and life can come out lower than the first
roll's. They are shown with the result, and a sturdier version asks for them.

A build that can't pay is marked **Mana may not sustain**, with how much of the time it could keep
going, and is unverified: it never beats a build whose mana lasts (but see Improve, below). When it has a version that pays,
runs rank it by that version's number. It says "may" because Path of Building leaves some mana out,
such as the leech of Mark of Siphoning and Font of Mana or what Mana Remnants give. When you improve
your own build, the two are compared like for like: with the mana of both lasting, or else both at
their most damaging.

Every build's sockets are filled by one rule, so concepts compare fairly: each weapon, body armour,
helmet, pair of gloves, pair of boots and shield or focus gets its uncorrupted sockets (2 on two-handed
weapons, staves included, and body armour; 1 on everything else, wands and sceptres included; a unique
keeps its own, such as Morior Invictus's), each filled with a common rune at the best tier the level
allows (Perfect, or Greater where a rune has no Perfect tier). Items with two or more sockets can mix
rune kinds. Soul cores, named runes, Warding runes, talismans, idols and corrupted extra sockets aren't
counted, so adding yours in game can push damage higher; the card says this. A unique whose sockets
take only soul cores (Atziri's Splendour), or a belt with sockets of its own (Darkness Enthroned), has
them left empty, with a warning: its number can only be low. An imported build's own runes and soul
cores are scored first ("As imported: X Boss DPS. Under engine rules: Y"), then replaced by the rule
and the build tuned, and comparisons use the second number. Shaman's bonded rune effects (Wisdom of the Maji) and uniques that
gain from socketed items, as Path of Building counts them, apply to the rule's runes.

Every rare weapon and armour piece has 20% quality, as uniques already do in Path of Building, since
currency takes any piece there. It raises a weapon's physical damage and the defences of armour, shields
and foci. Wands, staves and sceptres get none: in the game their quality only raises that of the skill they
grant, which isn't counted. An imported rare's own quality becomes 20%, so
anything above that isn't counted. A pasted code scored as it is keeps its own.

Worldcutter's stages (up to 3, 150% more damage for each one after the first) are scored by Path of
Building at one stage, unless an imported code has more set. Boss DPS and the ranking use that one-stage number; the figure
with all three stages every use is shown beside it as "up to", tagged **Estimate**, since how long
the stages take isn't in Path of Building's data. The build is also tagged **likely understated**,
so a cut never drops it for being under half the leader: it goes to reserve.

Path of Building shows a few skills' damage per use rather than per second (Worldcutter, Leap Slam,
Geyser, channelled skills such as Flameblast, some traps), and a per-use number can't be ranked
against per-second ones. Where the skill's use rate has been checked by hand, Boss DPS is made per
second: damage per use x uses a second (from its attack or cast time; Worldcutter's from its own
2.666 s swing, which Path of Building's main hand ignores), plus damage over time once, as Path of
Building counts it for every other skill. The card tags it **Converted** and shows the per-use number
and the math. Where the rate isn't known (a Channel, a trap's cooldown, a trigger, Glory), the number
stays per use and the build is **unverified**. This is sustained damage against one boss: it assumes
the skill is used back to back, with its damage over time always up. Builds saved, and runs started,
before this say their numbers may be per use.

Flameblast is scored as full 10-stage Channels back to back, never interrupted: Path of Building's hit,
Channel time and burning at 10 stages, with 0.6 s added to every use for its release. That time is in the
game's data but Path of Building doesn't count it, so adding it is Exalt Engine's own assumption (it lowers
the number). The card tags it **Full channels** and shows other numbers beside it: the same build releasing
at one stage every time (and at two or more, when its shortest Channel reaches them), and Path of Building's
own damage per use. What grows while you Channel (Burgeon) counts the Channel's own time, in whole seconds as
Path of Building does, whatever the code's "Channeling for" setting says. Its mana cost goes up with cast speed, as its text says, which Path of Building leaves out
too; the release is assumed to cost none. On a totem or with a cooldown its timing isn't known, so it's
unverified, as other Channelled skills still are, and its number is worked out at 10 stages all the same.

An **Improve** run that starts from your code also scores that code exactly as it is, by the same rules.
When the re-tuned version isn't over 1% stronger, your own build stays the original, unchanged, and is the
answer unless a variation beats it by over 1%: less isn't worth new gear, passives and supports. What they
must beat is the best version of your build, with the better supports found for it included. Two builds made
here need no such margin between them. The mana rule above applies here too: if your build's mana doesn't
last, a version whose mana does is the answer when it's at most 30% weaker. The whole
run follows that rule: the strongest build whose mana lasts, yours with other supports or another, is the answer
unless it's over 30% weaker than one whose mana may not. Then the stronger one is the answer, with the one that
lasts beside it. Your own build with supports that make its mana last stays listed when another build takes that place.
If the build you gave does last, a stronger
build whose mana may not last is only shown beside it. The exception: when that build also has a version whose
mana lasts, and that version still beats yours by over 1%, the stronger build is the answer by the same 30%
rule, with its version that lasts beside it, and the gain is counted between the two whose mana lasts.
A build shown as its version that lasts is ranked by that version's number, never by the stronger one
beside it.

It also tries other supports on your main skill, with your gear, tree and everything else left as they are: first
for the most damage, short of no more mana or attributes than your build already is, then, if your mana doesn't
last, for the most damage with mana that does. Your own supports keep their places, a swap that adds under 1%
isn't made, and one whose bonus needs something Path of Building counts as missing (Vorana's Siege and an enemy on its
own, Zenith and full mana), or that does damage of its own, stays. The answer lists every swap with what you'd give up, and still shows your build as you gave it, which the gain is
counted from. When a re-tuned build or a variation wins instead, a short note tells you about the better supports found for
your own build, if any, as a smaller step that needs no new gear. It's damage to one boss: a support you use for clearing, speed or safety may be worth keeping.

The card is one self-contained page (`src/exalt_engine/build_card.html`) that loads nothing from
the internet, so it works under the strict rules AI apps set for these cards. Its class or
ascendancy portrait comes from the server as a small head-and-shoulders close-up made on your
computer (see Portraits in [VIEWER.md](VIEWER.md)); until those are downloaded, or with
`EXALT_PORTRAITS=off`, it shows the class initials. The main skill's icon comes the same way (see
Skill icons in [VIEWER.md](VIEWER.md)); without it, or with `EXALT_ICONS=off`, the card shows the skill's name alone.
