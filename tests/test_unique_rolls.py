"""How an imported build's uniques rolled (build_format.py: unique_rolls; pob_import.py _take_rolls; lua/driver.lua applyRolls)."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from exalt_engine import playability, server
from exalt_engine.build_format import ITEM_SLOTS, MAX_MOD_CHARS, MAX_UNIQUE_ROLLS, CandidateBuild, UniqueRolls, rolls_by_item
from exalt_engine.optimize import apply_variant
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import _RANGE, _apply_range, _id_list, _ModLine, _rolls_of, _uniques, import_pob_xml

BASE = {"name": "x", "class": "Warrior", "level": 90, "main_skill": {"name": "Boneshatter"}}
ALL = "+(5-7) to all Attributes"
MANY = "+(50-100) to all Attributes"
FEWER = "Require (2-4) fewer enemies to be Surrounded"
LIFE = "+(80-120) to maximum Life"

_engine = None


@pytest.fixture
def engine():
    global _engine
    _engine = _engine or PobEngine()
    return _engine


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    if _engine:
        _engine.close()


def rolls(unique, slot, **lines):
    return {"unique": unique, "slot": slot, "rolls": [{"line": k, "roll": v} for k, v in lines.items()]}


def astramentis(low, high, slot="Amulet"):
    return rolls("Astramentis", slot, **{ALL: low, MANY: high})


def score(engine, items, unique_rolls=(), **over):
    build = CandidateBuild.model_validate({**BASE, "items": items, "unique_rolls": list(unique_rolls), **over})
    return engine.score(build.to_driver())


AMULET = {"unique": "Astramentis", "slot": "Amulet"}
HELMET = {"unique": "Constricting Command", "slot": "Helmet"}


# -- the format


@pytest.mark.parametrize("roll", [-0.01, 1.01, float("nan"), float("inf"), "much"])
def test_a_roll_is_inside_its_range(roll):
    with pytest.raises(ValidationError):
        CandidateBuild.model_validate({**BASE, "unique_rolls": [astramentis(0, roll)]})


def test_the_format_has_bounds():
    one = astramentis(0, 1)
    for bad in ([one] * 17, [{**one, "rolls": []}], [{**one, "rolls": one["rolls"] * 9}], [{**one, "mods": ["+500 to Strength"]}],
                [rolls("Astramentis", "Amulet", **{"+(5-7) to all\nRarity: RARE": 1})], [rolls("Astramentis", "Amulet", **{"x" * 201: 1})]):
        with pytest.raises(ValidationError):
            CandidateBuild.model_validate({**BASE, "unique_rolls": bad})


def test_a_build_written_by_hand_has_none():
    build = CandidateBuild.model_validate({**BASE, "items": [AMULET], "unique_rolls": [astramentis(1, 1)]})
    assert build.without_import_only().unique_rolls == []
    assert build.without_import_only(only_sets=True).unique_rolls == build.unique_rolls
    assert "rolls" in build.to_driver()["items"][0]
    assert "rolls" not in build.without_import_only().to_driver()["items"][0]


def test_each_copy_gets_its_own_rolls_by_slot_first():
    owned = [UniqueRolls.model_validate(astramentis(0, n / 10, slot)) for n, slot in ((1, "Ring 1"), (2, "Ring 2"))]
    items = CandidateBuild.model_validate({**BASE, "items": [
        {"unique": "Astramentis", "slot": "Ring 2"}, {"unique": "Headhunter", "slot": "Belt"},
        {"unique": "astramentis"}, {"unique": "Astramentis", "slot": "Amulet"}]}).items
    assert [r and r.slot for r in rolls_by_item(items, owned)] == ["Ring 2", None, "Ring 1", None]


# -- the engine


def test_the_unique_is_scored_at_its_rolls(engine):
    average, low, high = (score(engine, [AMULET], r) for r in ([], [astramentis(0, 0)], [astramentis(1, 1)]))
    assert high["stats"]["Dex"] - low["stats"]["Dex"] == 52
    assert low["stats"]["Dex"] < average["stats"]["Dex"] < high["stats"]["Dex"]
    assert high["uniqueRolls"] == [{"name": "Astramentis", "lines": 2}] and "uniqueRolls" not in average


def test_a_line_the_unique_doesnt_have_does_nothing(engine):
    got = score(engine, [AMULET], [rolls("Astramentis", "Amulet", **{"+(500-900) to all Attributes": 1.0})])
    assert got["stats"]["Dex"] == score(engine, [AMULET])["stats"]["Dex"]
    assert "uniqueRolls" not in got and any("its roll isn't used" in w for w in got["warnings"])


def test_a_unique_in_the_swap_slots_isnt_named(engine):
    axe = {"unique": "Hoghunt", "slot": "Weapon 1 Swap"}
    line = next(x for x in _uniques()["hoghunt"]["mods"] if _RANGE.search(x))
    got = score(engine, [{"base": "Wooden Club", "slot": "Weapon 1"}, axe], [rolls("Hoghunt", "Weapon 1 Swap", **{line: 1.0})])
    assert "uniqueRolls" not in got and not any("isn't used" in w for w in got["warnings"])


def test_a_scored_build_leaves_the_next_one_alone(engine):
    before = score(engine, [AMULET])["stats"]
    score(engine, [AMULET], [astramentis(1, 1)])
    assert score(engine, [AMULET])["stats"] == before


def test_surrounded_by_the_boss_alone_is_said(engine):
    def helmet(roll, **over):
        return score(engine, [HELMET], [rolls("Constricting Command", "Helmet", **{FEWER: roll})], **over)

    metres = helmet(1.0)["surroundedByOne"]
    assert metres >= 3 and "surroundedByOne" not in helmet(0.5) and "surroundedByOne" not in score(engine, [HELMET])
    # the build's own setting says it is Surrounded: not assumed from the boss alone
    assert "surroundedByOne" not in helmet(1.0, config={"conditionSurrounded": True})
    note, = playability.surrounded_note(metres)
    assert note.startswith(playability.SURROUNDED_BY_ONE) and f"{metres:g} metres" in note
    assert "within 3.6 metres" in playability.surrounded_note(3.6)[0]
    assert playability.surrounded_note(None) == playability.surrounded_note(True) == []


def test_the_result_says_both_kinds_of_rolls(engine):
    summary = server._summarise(score(engine, [AMULET], [astramentis(1, 1)]))
    note, = (w for w in summary["warnings"] if w.startswith(playability.UNIQUE_ROLLS_USED))
    assert "Astramentis" in note and "any other unique is at average rolls" in note
    two = playability.unique_rolls_note([{"name": "Greentusk"}, {"name": "Greentusk"}])  # one on each hand
    assert two[0].count("Greentusk") == 1
    assert not any(w.startswith(playability.UNIQUE_ROLLS_USED) for w in server._summarise(score(engine, [AMULET]))["warnings"])


def test_every_unique_takes_its_own_lines(engine):
    """The data's text of each rolling line is the text the driver matches: what an import finds is always used."""
    rolling = {u["name"]: [x for x in (*u.get("implicits", []), *u.get("mods", [])) if _RANGE.search(x)] for u in _uniques().values()}
    # (Path of Building 0.28.0 can't score a build with The Raven's Flock at all: CalcDefence.lua, the aura it gives)
    names = [n for n, lines in rolling.items() if lines and n != "The Raven's Flock"]
    assert len(names) > 200 and max(map(len, rolling.values())) <= MAX_UNIQUE_ROLLS
    assert max(len(x) for lines in rolling.values() for x in lines) <= MAX_MOD_CHARS
    for i in range(0, len(names), 16):
        some = names[i:i + 16]
        got = score(engine, [{"unique": n} for n in some], [
            {"unique": n, "rolls": [{"line": x, "roll": 1.0} for x in rolling[n]]} for n in some])
        assert not [w for w in got["warnings"] if "its roll isn't used" in w]


# -- the import


def _import(*items):
    text = "".join(f'<Item id="{i}">{t}</Item>' for i, (_, t) in enumerate(items, 1))
    slots = "".join(f'<Slot name="{s}" itemId="{i}"/>' for i, (s, _) in enumerate(items, 1))
    return import_pob_xml(
        '<PathOfBuilding2><Build level="90" className="Warrior" ascendClassName="None" mainSocketGroup="1"/>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        '<Gem nameSpec="Boneshatter" skillId="BoneshatterPlayer" level="20" enabled="true"/></Skill></SkillSet></Skills>'
        f'<Items activeItemSet="1">{text}<ItemSet id="1">{slots}</ItemSet></Items></PathOfBuilding2>')


def _amulet(*lines):
    return "Amulet", "\n".join(["Rarity: UNIQUE", "Astramentis", "Stellar Amulet", "Implicits: 1", *lines])


def _kept(got):
    return {(u.slot, r.line): r.roll for u in got.candidate().unique_rolls for r in u.rolls}


def test_an_import_keeps_tagged_and_written_out_rolls():
    got = _import(_amulet("{range:0.5}" + ALL, "{tags:attribute}{range:0.92}" + MANY))
    assert _kept(got) == {("Amulet", ALL): 0.5, ("Amulet", MANY): 0.92}
    got = _import(_amulet("+7 to all Attributes", "+60 to all Attributes"))
    assert _kept(got) == {("Amulet", ALL): 1.0, ("Amulet", MANY): 0.2}
    assert not any(ALL in w or MANY in w for w in got.warnings)


def test_a_roll_outside_the_range_is_the_nearest_end_and_said():
    got = _import(_amulet("+7 to all Attributes", "+130 to all Attributes"))
    assert _kept(got)["Amulet", MANY] == 1.0
    assert any("nearest end" in w and MANY in w for w in got.warnings)


def test_a_line_that_isnt_there_stays_at_the_average_and_is_said():
    got = _import(_amulet("+7 to all Attributes", "{range:1}+(80-160) to all Attributes"))  # another range: an older version
    assert _kept(got) == {("Amulet", ALL): 1.0}
    assert any("average rolls" in w and MANY in w for w in got.warnings)


def test_lines_of_another_version_are_said():
    got = _import(_amulet("+7 to all Attributes", "+60 to all Attributes", "+90 to Spirit", "{enchant}+5 to Strength"))
    said, = (w for w in got.warnings if "are left out" in w)
    assert "'+90 to Spirit'" in said and "Attributes" not in said and "Strength" not in said


def test_the_imports_own_version_is_said():
    legacies = [x for x in _uniques()["mageblood"]["mods"] if x.startswith("Legacy of")]
    text = "\n".join(["Rarity: UNIQUE", "Mageblood", "Utility Belt", "Implicits: 0", "Legacy of Copper", *legacies[1:]])
    got = _import(("Belt", text)).warnings
    counted, = (w for w in got if "they count as that version has them" in w)
    left_out, = (w for w in got if "are left out" in w)
    assert legacies[0] in counted and not any(x in counted for x in legacies[1:]) and "Legacy of Copper" in left_out


def test_only_the_chosen_bases_lines_count():
    text = "\n".join(["Rarity: UNIQUE", "Headhunter", "Heavy Belt", "Base Variant: Regular Base", "Base Variant: Runemastered",
                      "Selected Base Variant: 1", "Implicits: 1", "{base:1,2}{range:0.2}(20-30)% increased Stun Threshold",
                      "{base:2}{range:1}(15-25)% Life Recovery from Flasks also applies to Runic Ward"])
    assert not any("are left out" in w for w in _import(("Belt", text)).warnings)
    other = _import(("Belt", text.replace("Variant: 1", "Variant: 2")))
    assert any("are left out" in w and "Runic Ward" in w for w in other.warnings)


def test_enchantments_give_no_roll():
    got = _import(_amulet("{enchant}+7 to all Attributes", "{range:0.1}" + ALL, "{range:0}" + MANY))
    assert _kept(got) == {("Amulet", ALL): 0.1, ("Amulet", MANY): 0.0}


def test_a_catalysts_raised_number_isnt_read_as_a_roll():
    catalyst = ("Amulet", _amulet("+7 to all Attributes", "+90 to all Attributes")[1].replace(
        "Implicits: 1", "Catalyst: Adaptive\nCatalystQuality: 20\nImplicits: 1"))
    assert _kept(_import(catalyst)) == {}


@pytest.mark.parametrize("line, text, roll", [
    ("Has (1-2) Charm Slot", "Has 2 Charm Slots", 1.0),
    ("Has (1-2) Charm Slot", "Has 1 Charm Slot", 0.0),
    ("Adds (10-20) to (30-50) Fire Damage", "Adds 15 to 50 Fire Damage", 0.833333),  # one roll a line: 65 in all
    ("Adds (0-5) to (6-18) Physical Damage", "Adds 1 to 10 Physical Damage", 0.294118),
    ("(30-20)% reduced Duration", "25% reduced Duration", 0.5),
])
def test_numbers_written_out(line, text, roll):
    got = _rolls_of(line, [_ModLine(text=text, flags=set(), range=None, implicit=False, raw=text)], True)
    assert got == [(0.0, roll, [0])]


def test_a_line_on_two_lines_of_the_code():
    lines = [_ModLine(text=t, flags=set(), range=None, implicit=False, raw=t) for t in ("Other", "Enemies take 20% more", "while near")]
    assert _rolls_of("Enemies take (10-20)% more while near", lines, True) == [(0.0, 1.0, [1, 2])]


def test_two_lines_with_the_same_words():
    # the implicit isn't there: +60 is the mod's, whose range it is in; +130 is nearer to the mod's too
    got = _import(_amulet("+60 to all Attributes"))
    assert _kept(got) == {("Amulet", MANY): 0.2} and any("average rolls" in w and ALL in w for w in got.warnings)
    assert _kept(_import(_amulet("+130 to all Attributes"))) == {("Amulet", MANY): 1.0}
    assert _kept(_import(_amulet("+100 to all Attributes", "+5 to all Attributes"))) == {("Amulet", ALL): 0.0, ("Amulet", MANY): 1.0}


def test_every_unique_written_out_is_read_back():
    """Each unique's lines as plain numbers, fixed ones included: every roll is found where it was."""
    # (but not those the item itself raises: their numbers aren't the rolls)
    raised = {u["name"] for u in _uniques().values() if any(x.get("desecrated") for c in u.get("picks") or [] for x in c["from"])}
    assert raised == {"The Unborn Lich", "The Watcher in the Dark"}
    slots, uniques = list(ITEM_SLOTS), [u for u in _uniques().values() if u["name"] not in raised and any(
        _RANGE.search(x) for x in (*u.get("implicits", []), *u.get("mods", [])))]
    for i in range(0, len(uniques), len(slots)):
        some = list(zip(slots, uniques[i:i + len(slots)]))[:16]
        got = _import(*((s, "\n".join(["Rarity: UNIQUE", u["name"], u["base"], f"Implicits: {len(u.get('implicits', []))}",
                                       *(_apply_range(x, 1.0) for x in (*u.get("implicits", []), *u.get("mods", [])))]))
                        for s, u in some))
        assert not [w for w in got.warnings if "average rolls" in w or "nearest end" in w]
        kept = {u.slot: {r.roll for r in u.rolls} for u in got.candidate().unique_rolls}
        assert kept == {s: {1.0} for s, _ in some}


def test_a_long_or_odd_code_stays_quick():
    assert _id_list("1-3, 7,²,1-30000000,x") == {1, 2, 3, 7}
    slot, text = _amulet("{range:1}" + MANY)
    got = _import((slot, "\n".join([text, *["+60 to all Attributes"] * 5000])))
    assert _kept(got)["Amulet", MANY] == 1.0
    odd = _import((slot, text.replace("Implicits: 1", "Version: a\nImplicits: 1") + "\n{version:²}+1 to Strength"))
    assert _kept(odd)["Amulet", MANY] == 1.0

def test_a_code_and_that_code_imported_again_score_the_same(engine):
    mine = _import(_amulet("{range:0.25}" + ALL, "{range:0.92}" + MANY)).candidate()
    first = engine.score(mine.to_driver())
    again = import_pob_xml(first["xml"]).candidate()
    assert again.unique_rolls == mine.unique_rolls
    assert engine.score(again.to_driver())["stats"]["Dex"] == first["stats"]["Dex"]


# -- a run started from an imported build


MINE = {**BASE, "items": [AMULET, HELMET], "unique_rolls": [
    astramentis(0.25, 0.92), rolls("Constricting Command", "Helmet", **{FEWER: 1.0})]}


def _run(mode="improve"):
    return SimpleNamespace(request={"mode": mode}, starter_build=server._compact(MINE))


def _version(**over):
    return CandidateBuild.model_validate({**BASE, "name": "V", **over})


def _rolled(build):
    return {x["unique"]: [r["roll"] for r in x["rolls"]] for x in build.to_driver()["items"] if x.get("rolls")}


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_any_build_of_the_run_with_the_same_unique_has_its_rolls(mode):
    got = server._with_starter_data(_run(mode), _version(items=[AMULET, {"unique": "Headhunter", "slot": "Belt"}]))
    assert _rolled(got) == {"Astramentis": [0.25, 0.92]}
    # without a slot, on another class, and whatever was written in it
    other = _version(**{"class": "Witch", "items": [{"unique": "Constricting Command"}], "unique_rolls": [
        rolls("Constricting Command", "Helmet", **{FEWER: 0.0})]})
    assert _rolled(server._with_starter_data(_run(mode), other)) == {"Constricting Command": [1.0]}


def test_an_open_run_has_none_and_says_what_it_left_out():
    written = _version(items=[AMULET], unique_rolls=[astramentis(1, 1)])
    opened = server._with_starter_data(_run("open"), written)
    assert _rolled(opened) == {} and "uniques' rolls" in server._import_only_dropped(written, opened)[0]


@pytest.mark.slow
def test_the_optimizer_scores_with_them_and_keeps_them(engine):
    build = CandidateBuild.model_validate(MINE)
    got = engine.optimize(build.to_driver(), {"max_evaluations": 300})
    best = apply_variant(build, got["variants"][0])
    assert best.unique_rolls == build.unique_rolls and _rolled(best) == _rolled(build)
    again = engine.score(best.to_driver())
    assert again["stats"]["CombinedDPS"] == pytest.approx(got["variants"][0]["objective"], rel=0.005)
    assert again["surroundedByOne"] >= 3
