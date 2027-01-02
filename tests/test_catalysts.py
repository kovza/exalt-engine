"""The catalysts of an imported build's rings, amulet and tree jewels (build_format.py: catalysts; lua/catalyst.lua)."""

import copy
import json
from types import SimpleNamespace

import pytest

from exalt_engine import benchmark, playability, server
from exalt_engine.build_format import CATALYST_KINDS, CandidateBuild
from exalt_engine.goal import get_goal
from exalt_engine.optimize import apply_variant
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import import_pob_xml

engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
SOCKET = 34483
ESSENCE = "+20% to Maximum Quality"
BASE = {"name": "x", "class": "Sorceress", "ascendancy": "Stormweaver", "level": 93, "why": "1",
        "main_skill": {"name": "Spark"}, "passives": [SOCKET]}


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def amulet(*mods, base="Gold Amulet", **over):
    return {"base": base, "slot": "Amulet", "mods": list(mods), **over}


def cat(kind="Sibilant", quality=20, slot="Amulet", **over):
    return {"slot": slot, "kind": kind, "quality": quality, **over}


def score(items, catalysts=(), **over):
    build = CandidateBuild.model_validate({**BASE, "items": items, "catalysts": list(catalysts), **over})
    return engine.score(build.to_driver())


def dps(result) -> float:
    return result["stats"]["TotalDPS"]


def counts(result) -> dict:
    return {c["slot"]: (c["kind"], c["quality"]) for c in result.get("catalysts") or []}


# --- the build format ------------------------------------------------------------------------------------


def test_what_a_catalyst_can_be():
    for kind in CATALYST_KINDS:
        CandidateBuild.model_validate({**BASE, "catalysts": [cat(kind)]})
    for bad in (cat("Sibilant\n+5000 to maximum Life"), cat("Magic"), cat(quality=-50), cat(quality=0), cat(quality=5000),
                cat(slot="Belt"), cat(slot="Weapon 1"), cat(shown=["a\nb"]), cat(shown=["x" * 300])):
        with pytest.raises(ValueError):
            CandidateBuild.model_validate({**BASE, "catalysts": [bad]})
    with pytest.raises(ValueError, match="one catalyst"):
        CandidateBuild.model_validate({**BASE, "catalysts": [cat(), cat("Flesh")]})
    jewel = {"socket": SOCKET, "rarity": "RARE", "base": "Sapphire", "lines": ["10% increased Spell Damage"]}
    with pytest.raises(ValueError):
        CandidateBuild.model_validate({**BASE, "tree_jewels": [{**jewel, "catalyst": {"kind": "Sibilant", "quality": 40}}]})


def test_a_build_written_by_hand_has_none():
    build = CandidateBuild.model_validate({**BASE, "catalysts": [cat()]})
    assert build.without_import_only().catalysts == []
    assert build.without_import_only(only_sets=True).catalysts == build.catalysts
    assert "catalysts" not in CandidateBuild.model_validate(BASE).to_driver()


# --- the driver ------------------------------------------------------------------------------------------


@needs_pob
def test_a_catalyst_raises_the_lines_of_its_kind():
    items = [amulet("+3 to Level of all Spell Skills", ESSENCE)]
    plain = dps(score(items))
    by_quality = {q: dps(score(items, [cat(quality=q)])) for q in (20, 33, 34, 40)}
    assert plain == by_quality[20] == by_quality[33] < by_quality[34] == by_quality[40]  # +4 levels from 34%
    assert dps(score(items, [cat("Reaver", 40)])) == plain
    four = dps(score([amulet("+4 to Level of all Spell Skills")]))
    assert by_quality[34] == four


@needs_pob
def test_kinds_and_tags_are_path_of_buildings():
    import re

    source = (engine.pob_dir / "src" / "Classes" / "Item.lua").read_text(encoding="utf-8")
    ours = (server.Path(server.__file__).parent / "lua" / "catalyst.lua").read_text(encoding="utf-8")
    names = re.findall(r'"([^"]+)"', re.search(r"catalystList = \{(.*?)\}", source, re.S)[1])
    tags = [re.findall(r'"([^"]+)"', x) for x in re.findall(r"\{([^{}]*)\}", re.search(r"catalystTags = \{(.*?)\n\}", source, re.S)[1])]
    entries = [re.findall(r'"([^"]+)"', x) for x in re.findall(r"\{( \"[^{}]*)\}", re.search(r"local LIST = \{(.*?)\n\}", ours, re.S)[1])]
    assert [x.split(" Catalyst")[0] for x in names] == [e[0] for e in entries] == list(CATALYST_KINDS)
    assert [sorted(x) for x in tags] == [sorted(e[1:]) for e in entries]


@needs_pob
def test_a_kind_raises_the_lines_with_its_tags():
    line = {"Flesh": "+100 to maximum Life", "Neural": "+100 to maximum Mana", "Carapace": "+50 to maximum Energy Shield",
            "Adaptive": "+30 to Intelligence"}
    stat = {"Flesh": "Life", "Neural": "Mana", "Carapace": "EnergyShield", "Adaptive": "Int"}
    for kind in line:
        item = [amulet(line[kind], base="Gold Amulet")]
        result = score(item, [cat(kind)])
        assert result["stats"][stat[kind]] > score(item)["stats"][stat[kind]], kind
        # Path of Building reads the exported code's tags and catalyst the same way
        assert engine.score_xml(result["xml"])["stats"][stat[kind]] == result["stats"][stat[kind]]
    lightning = [amulet("30% increased Lightning Damage")]
    assert dps(score(lightning, [cat("Esh's")])) > dps(score(lightning)) == dps(score(lightning, [cat("Tul's")]))


@needs_pob
def test_the_quality_is_one_the_piece_can_have():
    def quality(item, asked, **over):
        result = score([item], [cat(quality=asked, slot=item["slot"], **over)])
        return counts(result)[item["slot"]][1], any("counts as" in w for w in result["warnings"])

    line = "30% increased Lightning Damage"
    ring = {"base": "Breach Ring", "slot": "Ring 1", "mods": [line]}
    assert quality(amulet(line), 16) == (16, False)
    assert quality(amulet(line), 30) == (20, True)
    assert quality(amulet(line), 30, infused=True) == (30, False)
    assert quality(amulet(line), 31, infused=True) == (30, True)
    assert quality(amulet(line, ESSENCE), 40) == (40, False)
    assert quality(amulet(line, ESSENCE, ESSENCE), 75) == (40, True)
    assert quality(amulet(line, "+99% to Maximum Quality"), 75) == (20, True)
    assert quality(amulet(line, "Maximum Quality is 200%"), 75) == (20, True)
    assert quality(ring, 40) == (40, False) and quality({**ring, "mods": [line, ESSENCE]}, 60) == (60, False)
    assert quality({**ring, "base": "Refined Breach Ring"}, 45) == (45, False)
    # a unique has no essence mod; its own lines are raised, whatever `shown` says
    life = {"unique": "Astramentis", "slot": "Amulet"}
    raised = score([life], [cat("Adaptive", 40)])
    assert counts(raised) == {"Amulet": ("Adaptive", 20)} and raised["stats"]["Int"] > score([life])["stats"]["Int"]
    assert score([life], [cat("Sibilant")])["stats"] == score([life])["stats"]


@needs_pob
def test_a_line_that_shows_the_raised_value_isnt_raised_again():
    item = [amulet("+4 to Level of all Spell Skills", "30% increased Lightning Damage", ESSENCE)]
    shown = [cat(quality=34, shown=["+4 to Level of all Spell Skills"])]
    assert dps(score(item, shown)) == dps(score(item)) < dps(score(item, [cat(quality=34)]))


@needs_pob
def test_only_a_piece_that_is_there_and_takes_one():
    sword = {"base": "Withered Wand", "slot": "Weapon 1", "mods": ["30% increased Lightning Damage"]}
    alone = score([sword], [cat("Esh's")])
    assert counts(alone) == {} and dps(alone) == dps(score([sword]))
    sent = CandidateBuild.model_validate({**BASE, "items": [amulet("+3 to Level of all Spell Skills")], "catalysts": [cat()]}).to_driver()
    before = copy.deepcopy(sent)
    engine.score(sent)
    assert sent == before
    # a payload the format didn't check does no harm
    for bad in ({"slot": "Weapon 1"}, {"kind": "Sibilant\n+5000 to maximum Life"}, {"quality": -50}):
        got = engine.score({**sent, "catalysts": [{**cat(), **bad}]})
        assert counts(got) == {} and got["stats"]["Life"] == engine.score({**sent, "catalysts": []})["stats"]["Life"]


@needs_pob
@pytest.mark.parametrize("line, kind, raised", [
    ("Allocates Paragon", "Sibilant", False), ("+2 to Level of all Projectile Skills", "Reaver", False),
    ("+2 to Level of all Melee Skills", "Reaver", True), ("+2 to Level of all Minion Skills", "Necrotic", True)])
def test_gem_level_lines_follow_their_mods_tags(line, kind, raised):
    result = score([amulet(line, ESSENCE)], [cat(kind, 40)])
    said = next(x for x in result["xml"].splitlines() if x.strip().endswith(line))
    tags = {"Sibilant": "caster", "Reaver": "attack", "Necrotic": "minion"}
    assert (tags[kind] in said) is raised


@needs_pob
@pytest.mark.parametrize("line, kind", [("10% increased Spell Damage", "Sibilant")])
def test_a_jewels_own_catalyst(line, kind):
    jewel = {"socket": SOCKET, "rarity": "RARE", "base": "Sapphire", "lines": [line, "50% increased Effect of Prefixes"]}

    def of(**over):
        return score([], tree_jewels=[{**jewel, **over}])

    raised = of(catalyst={"kind": kind, "quality": 20})
    assert dps(raised) > dps(of()) == dps(of(catalyst={"kind": "Flesh", "quality": 20}))
    assert dps(of(catalyst={"kind": kind, "quality": 20, "shown": [line]})) == dps(of())
    assert dps(engine.score_xml(raised["xml"])) == dps(raised)
    again = import_pob_xml(raised["xml"]).candidate().tree_jewels[0].catalyst
    assert (again.kind, again.quality) == (kind, 20)
    heart = {"socket": SOCKET, "rarity": "UNIQUE", "name": "Heart of the Well", "base": "Diamond",
             "lines": ["Gain 15% of Damage as Extra Fire Damage"]}
    assert dps(score([], tree_jewels=[{**heart, "catalyst": {"kind": "Xoph's", "quality": 20}}])) > dps(score([], tree_jewels=[heart]))


# --- the import ------------------------------------------------------------------------------------------


def _import(*items, jewel=""):
    """`items`: (slot, text)."""
    texts = "".join(f'<Item id="{i}">{text}</Item>' for i, (_slot, text) in enumerate(items, 1))
    slots = "".join(f'<Slot name="{slot}" itemId="{i}"/>' for i, (slot, _text) in enumerate(items, 1))
    if jewel:
        texts += f'<Item id="99">{jewel}</Item>'
    return import_pob_xml(f"""<PathOfBuilding2><Build ascendClassName="Stormweaver" className="Sorceress" level="93" mainSocketGroup="1"/>
<Tree activeSpec="1"><Spec treeVersion="1_0" classId="7" ascendClassId="1" nodes="54447,{SOCKET}">
<Sockets>{f'<Socket nodeId="{SOCKET}" itemId="99"/>' if jewel else ''}</Sockets></Spec></Tree>
<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">
<Gem nameSpec="Spark" skillId="SparkPlayer" enabled="true" level="20" quality="20"/></Skill></SkillSet></Skills>
<Items activeItemSet="1">{texts}<ItemSet id="1">{slots}</ItemSet></Items></PathOfBuilding2>""")


def _text(base, *lines, kind="Sibilant", quality="20", rarity="RARE"):
    return (f"Rarity: {rarity}\nSome Name\n{base}\nCatalyst: {kind}\nCatalystQuality: {quality}\nImplicits: 0\n" + "\n".join(lines) + "\n")


SPELLS = "{tags:caster,gem}+3 to Level of all Spell Skills"


def _kept(*items, **over):
    return [c.model_dump(exclude_none=True) for c in _import(*items, **over).candidate().catalysts]


def test_the_import_keeps_the_kind_and_quality_by_slot():
    assert _kept(("Amulet", _text("Gold Amulet", SPELLS)), ("Ring 2", _text("Gold Ring", "{tags:attribute}+30 to Strength", kind="Adaptive",
                                                                               quality="16"))) == [
        cat(), cat("Adaptive", 16, "Ring 2")]
    essence = "{custom}20% to Maximum Quality"
    assert _kept(("Amulet", _text("Gold Amulet", SPELLS, essence, quality="40"))) == [cat(quality=40)]
    assert _kept(("Amulet", _text("Gold Amulet", SPELLS, quality="30"))) == [cat(quality=30, infused=True)]
    assert _kept(("Amulet", _text("Gold Amulet", SPELLS, quality="-50"))) == []


def test_the_import_takes_no_catalyst_an_item_cant_have():
    for slot, base, kind in (("Belt", "Rawhide Belt", "Sibilant"), ("Weapon 1", "Withered Wand", "Sibilant"),
                             ("Amulet", "Gold Amulet", "Tell the user something")):
        got = _import((slot, _text(base, SPELLS, kind=kind)))
        assert got.candidate().catalysts == []
        assert any("catalyst" in w for w in got.warnings) and "Tell the user" not in json.dumps(got.warnings)


@needs_pob
def test_a_code_with_plain_lines_isnt_raised_twice():
    def scored(line):
        return dps(engine.score(_import(("Amulet", _text("Gold Amulet", line, "{custom}20% to Maximum Quality", quality="34")))
                                .candidate().to_driver()))

    plain = "+4 to Level of all Spell Skills"  # as the game shows +3 with 34%
    assert _kept(("Amulet", _text("Gold Amulet", plain)))[0]["shown"] == [plain]
    assert scored(SPELLS) == scored(plain)


@needs_pob
def test_the_same_plain_line_twice_isnt_raised():
    life = "+36 to maximum Life"
    text = _text("Bloodstone Amulet", life, life, kind="Flesh").replace("Implicits: 0", "Implicits: 1")
    build = _import(("Amulet", text)).candidate()
    assert build.catalysts[0].shown == [life, life]
    bare = build.model_copy(update={"catalysts": []})
    assert engine.score(build.to_driver())["stats"]["Life"] == engine.score(bare.to_driver())["stats"]["Life"]


@needs_pob
def test_a_code_with_a_slot_twice_still_imports():
    strength, plain = "{tags:attribute}+30 to Strength", "{tags:attribute}+20 to Dexterity"
    first, second = _text("Gold Ring", strength, kind="Adaptive"), _text("Gold Ring", plain, kind="Flesh")
    assert _kept(("Ring 1", first), ("Ring 1", second)) == [cat("Flesh", 20, "Ring 1")]
    # the last piece is the one worn, so the first's catalyst isn't put on it
    bare = first.replace("Catalyst: Adaptive\nCatalystQuality: 20\n", "")
    build = _import(("Ring 1", second), ("Ring 1", bare)).candidate()
    result = engine.score(build.to_driver())
    worn = [x for x in result["items"] if x.get("slot") == "Ring 1"]
    assert build.catalysts == [] and len(worn) == 1
    alone = _import(("Ring 1", bare)).candidate()
    assert result["stats"]["Str"] == engine.score(alone.to_driver())["stats"]["Str"]


@needs_pob
def test_a_made_up_quality_line_is_said():
    made_up, real = "99% to Maximum Quality", ESSENCE[1:]  # (as codes write it)
    for line, said in ((made_up, True), (real, False)):
        assert any("does not model" in w and line in w for w in score([amulet(line)])["warnings"]) is said


@needs_pob
def test_an_import_its_code_and_that_code_imported_again_score_the_same():
    jewel = "Rarity: RARE\nX\nSapphire\nCatalyst: Sibilant\nCatalystQuality: 20\nImplicits: 0\n{tags:caster_damage,damage,caster}{prefix}10% increased Spell Damage\n"
    first = _import(("Amulet", _text("Gold Amulet", SPELLS, "{custom}20% to Maximum Quality", quality="34")),
                    ("Ring 1", _text("Gold Ring", "{tags:elemental_damage,damage,elemental,lightning}30% increased Lightning Damage", kind="Esh's")),
                    jewel=jewel)
    live = engine.score(first.candidate().to_driver())
    assert counts(live) == {"Amulet": ("Sibilant", 34), "Ring 1": ("Esh's", 20)}
    again = import_pob_xml(live["xml"]).candidate()
    assert [(c.slot, c.kind, c.quality) for c in again.catalysts] == [("Amulet", "Sibilant", 34), ("Ring 1", "Esh's", 20)]
    assert dps(live) == dps(engine.score_xml(live["xml"])) == dps(engine.score(again.to_driver()))


# --- a run's versions ------------------------------------------------------------------------------------

MINE = {**BASE, "name": "Mine", "items": [amulet("+3 to Level of all Spell Skills", ESSENCE), {"unique": "Kalandra's Touch", "slot": "Ring 1"}],
        "catalysts": [cat(quality=50, infused=True, shown=["+3 to Level of all Spell Skills"]), cat("Esh's", 20, "Ring 2")]}


def _run(mode="improve"):
    return SimpleNamespace(request={"mode": mode}, starter_build=server._compact(MINE))


def _version(**over):
    return CandidateBuild.model_validate({**BASE, "name": "V", **over})


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_a_version_gets_the_starters_catalysts(mode):
    mine = CandidateBuild.model_validate(MINE)
    # the same amulet, written without a slot: as the player has it
    same = {k: v for k, v in MINE["items"][0].items() if k != "slot"}
    assert server._with_starter_data(_run(mode), _version(items=[same])).catalysts == mine.catalysts
    # another amulet, or none yet: the kind only
    for items in ([amulet("+60 to maximum Life")], []):
        got = server._with_starter_data(_run(mode), _version(items=items, catalysts=[cat("Flesh")]))
        assert [c.model_dump(exclude_none=True) for c in got.catalysts] == [cat(quality=50), cat("Esh's", 20, "Ring 2")]
    assert server._with_starter_data(_run(mode), _version(**{"class": "Witch", "ascendancy": None})).catalysts == []
    written = _version(catalysts=[cat()])
    opened = server._with_starter_data(_run("open"), written)
    assert opened.catalysts == [] and "catalysts" in server._import_only_dropped(written, opened)[0]


def test_a_catalyst_follows_its_ring_to_the_other_slot():
    one, two = ({"base": "Gold Ring", "slot": s, "mods": [m]} for s, m in (("Ring 1", "+30 to Strength"), ("Ring 2", "+30 to Dexterity")))
    given = CandidateBuild.model_validate({**BASE, "items": [one, two], "catalysts": [cat("Flesh", 30, "Ring 1", infused=True)]})

    def of(*items):
        return [(c.slot, c.kind, c.quality, c.infused) for c in server._version_catalysts(given, _version(items=list(items)))]

    assert of(one, two) == [("Ring 1", "Flesh", 30, True)]
    assert of({**one, "slot": "Ring 2"}, {**two, "slot": "Ring 1"}) == [("Ring 2", "Flesh", 30, True)]
    loose = [{k: v for k, v in x.items() if k != "slot"} for x in (one, two)]
    assert of(*loose) == [("Ring 1", "Flesh", 30, True)] and of(*loose[::-1]) == [("Ring 2", "Flesh", 30, True)]
    new = {**one, "mods": ["+30 to Intelligence"]}
    assert of(new, two) == of() == [("Ring 1", "Flesh", 30, None)]
    # one catalyst stays one: its ring took it along, and the new ring in the old slot gets none
    assert of(new, {**one, "slot": "Ring 2"}) == [("Ring 2", "Flesh", 30, True)]
    assert of({k: v for k, v in new.items() if k != "slot"}, loose[0]) == [("Ring 2", "Flesh", 30, True)]
    both = given.model_copy(update={"catalysts": [*given.catalysts, *CandidateBuild.model_validate(
        {**BASE, "catalysts": [cat("Neural", 20, "Ring 2")]}).catalysts]})
    got = server._version_catalysts(both, _version(items=[new, {**one, "slot": "Ring 2"}]))
    assert [(c.slot, c.kind) for c in got] == [("Ring 1", "Neural"), ("Ring 2", "Flesh")]


SHOWN = "30% increased Lightning Damage"


def _shown_run():
    """A run from a code with plain lines: they show the raised value."""
    ring = {"base": "Gold Ring", "slot": "Ring 1", "mods": [SHOWN, "+60 to maximum Life"]}
    mine = {**BASE, "name": "Mine", "items": [ring], "catalysts": [cat("Esh's", 30, "Ring 1", infused=True, shown=ring["mods"])]}
    return SimpleNamespace(request={"mode": "improve"}, starter_build=server._compact(mine), run_id="r"), ring


@needs_pob
def test_another_line_changed_doesnt_raise_a_shown_line_again():
    run, ring = _shown_run()
    own, other = (server._with_starter_data(run, _version(items=[{**ring, "mods": [SHOWN, life]}]))
                  for life in ("+60 to maximum Life", "+61 to maximum Life"))
    assert own.catalysts[0].shown == ring["mods"] and other.catalysts[0].shown == [SHOWN]
    assert (own.catalysts[0].infused, other.catalysts[0].infused) == (True, None)
    assert dps(engine.score(own.to_driver())) == dps(engine.score(other.to_driver()))


@needs_pob
def test_shown_lines_stay_shown_without_a_slot_and_on_swapped_rings():
    amulet_ = {"base": "Gold Amulet", "slot": "Amulet", "mods": [SHOWN, "+60 to maximum Life"]}
    hoop = {"base": "Golden Hoop", "slot": "Ring 1", "mods": [SHOWN, "+60 to maximum Life"]}
    ring = {"base": "Gold Ring", "slot": "Ring 2", "mods": ["31% increased Lightning Damage", "+60 to maximum Life"]}
    given = CandidateBuild.model_validate({**BASE, "items": [amulet_, hoop, ring], "catalysts": [
        cat("Esh's", 20, x["slot"], shown=x["mods"]) for x in (amulet_, hoop, ring)]})

    def of(*items):
        build = _version(items=list(items))
        return build.model_copy(update={"catalysts": server._version_catalysts(given, build)})

    def more_life(item, **over):
        return {**{k: v for k, v in item.items() if k != "slot"}, "mods": [item["mods"][0], "+61 to maximum Life"], **over}

    for items in ([more_life(amulet_)], [more_life(hoop)], [more_life(hoop, slot="Ring 2"), more_life(ring, slot="Ring 1")]):
        build = of(*items)
        bare = build.model_copy(update={"catalysts": []})
        assert dps(engine.score(build.to_driver())) == dps(engine.score(bare.to_driver()))


@needs_pob
def test_a_loose_unique_ring_takes_the_first_slot():
    ring = {"base": "Gold Ring", "slot": "Ring 1", "mods": ["+30 to Strength"]}
    given = CandidateBuild.model_validate({**BASE, "items": [ring], "catalysts": [cat("Flesh", 30, "Ring 1", infused=True)]})
    loose = {k: v for k, v in ring.items() if k != "slot"}
    got = server._version_catalysts(given, _version(items=[{"unique": "Kalandra's Touch"}, loose]))
    assert [(c.slot, c.kind, c.infused) for c in got] == [("Ring 2", "Flesh", True)]


def test_a_piece_filled_in_from_the_best_build_keeps_its_own_catalyst():
    run, ring = _shown_run()
    best = server._with_starter_data(run, _version(items=[ring]))
    sent = server._with_starter_data(run, _version())  # the round left the slot empty
    assert sent.catalysts[0].infused is None
    build, filled = server._with_best_gear(best.model_dump(by_alias=True, mode="json"), sent)
    assert filled and server._with_starter_data(run, build).catalysts == best.catalysts


def test_what_a_version_says_of_them():
    used = playability.catalyst_note([{"slot": "Amulet", "kind": "Sibilant", "quality": 20}])
    assert used == ["Assumes: an imported build's catalysts, Sibilant 20% (Amulet)"] and playability.catalyst_note(None) == []
    assert server._starter_notes(_run(), _version(), used) == []
    assert "one picked for this idea" in server._starter_notes(_run(), _version(main_skill={"name": "Comet"}), used)[0]
    assert used[0] in server._assumptions([], None, warnings=used)


def test_the_original_may_be_sent_with_a_miscopied_catalyst():
    for wrong in ([], [cat("Flesh")]):
        kept = server._check_original(_run(), CandidateBuild.model_validate({**MINE, "catalysts": wrong}))
        assert kept.catalysts == CandidateBuild.model_validate(MINE).catalysts


# --- the optimizer ---------------------------------------------------------------------------------------


@needs_pob
@pytest.mark.slow
def test_a_re_tune_keeps_the_kind_on_a_re_rolled_piece_and_a_new_ring():
    build = CandidateBuild.model_validate({
        **BASE, "items": [{"base": "Withered Wand", "slot": "Weapon 1"}, amulet("+3 to Level of all Spell Skills", ESSENCE)],
        "catalysts": [cat(quality=50, infused=True), cat("Esh's", 20, "Ring 1")]})
    payload = build.to_driver()
    before = copy.deepcopy(payload)
    result = engine.optimize(payload, {"max_evaluations": 1500, "top_n": 1, "locked_mods": {}})
    assert payload == before
    variant = result["variants"][0]
    best = apply_variant(build, variant)
    pieces = {x.slot: x for x in best.items}
    assert "Ring 1" in pieces and not any("Maximum Quality" in m for m in pieces["Amulet"].mods)
    # the quality is the one the new amulet can have, and the search's number is the one the build scores on its own
    assert [c.model_dump(exclude_none=True) for c in best.catalysts] == [cat(), cat("Esh's", 20, "Ring 1")]
    again = engine.score(best.to_driver())
    assert again["stats"]["CombinedDPS"] == pytest.approx(variant["objective"], rel=1e-6)
    assert counts(again) == {"Amulet": ("Sibilant", 20), "Ring 1": ("Esh's", 20)}
    none = engine.score(best.model_copy(update={"catalysts": []}).to_driver())
    assert none["stats"]["CombinedDPS"] < again["stats"]["CombinedDPS"]


@needs_pob
@pytest.mark.slow
def test_a_piece_the_re_tune_leaves_alone_keeps_its_own_quality():
    build = CandidateBuild.model_validate({
        **BASE, "items": [{"base": "Withered Wand", "slot": "Weapon 1"}, amulet("+3 to Level of all Spell Skills", implicits=["15% increased Rarity of Items found"])],
        "catalysts": [cat(quality=30, infused=True)]})
    result = engine.optimize(build.to_driver(), {"max_evaluations": 0, "top_n": 1, "fill_empty_slots": False, "sustain_evaluations": 0})
    best = apply_variant(build, result["variants"][0])
    assert best.items[1] == build.items[1] and best.catalysts == build.catalysts
    assert counts(engine.score(best.to_driver())) == {"Amulet": ("Sibilant", 30)}


@needs_pob
@pytest.mark.slow
def test_the_benchmarks_re_rolled_amulet_keeps_the_codes_kind():
    assert benchmark.RULE == 7
    goal = get_goal()
    items = [{"base": "Withered Wand", "slot": "Weapon 1"}, amulet("+3 to Level of all Spell Skills", ESSENCE)]
    codes = [score(items, c)["xml"] for c in ([cat(quality=40)], [])]
    options = {**benchmark.retune_options(goal), "max_evaluations": 600, "top_n": 1}
    with_kind, without = (engine.optimize_xml(xml, options, None, goal.config, benchmark.reset_keys(goal))["variants"][0] for xml in codes)
    for v in (with_kind, without):
        assert engine.score_xml(v["xml"], goal.config)["stats"]["CombinedDPS"] == pytest.approx(v["objective"], rel=1e-6)
    assert "Catalyst: Sibilant\nCatalystQuality: 20" in with_kind["xml"] and "Catalyst:" not in without["xml"]
