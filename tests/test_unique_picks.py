"""An imported unique keeps its own lines where it can have different ones (data/uniques.json: picks; pob_import.py _own_picks;
lua/unique_picks.lua)."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from exalt_engine import playability, server
from exalt_engine.build_format import CandidateBuild
from exalt_engine.optimize import apply_variant
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import _RANGE, _apply_range, _kind, _ModLine, _own_picks, _picked_lines, _rolls_of, _uniques, import_pob_xml

BASE = {"name": "x", "class": "Witch", "level": 90, "main_skill": {"name": "Fireball"}}
PICKS = {u["name"]: u["picks"] for u in _uniques().values() if u.get("picks")}
SLOT = {"Morior Invictus": "Body Armour", "Loreweave": "Body Armour", "Atziri's Splendour": "Body Armour", "The Fallen Formation": "Body Armour",
        "Byrnabas": "Belt", "Darkness Enthroned": "Belt", "The Vertex": "Helmet", "Grip of Kulemak": "Ring 1", "Serpent's Egg": "Amulet",
        "Sunsplinter": "Weapon 2"}
MORIOR = ["Current", "Spirit", "Life", "Mana"]  # Path of Building's default
MINE = ["Spirit", "Global Defences", "All Resistances", "Current"]
LICH = ["His Foul Emergence", "Elemental Damage and Ailment Duration", "Additional Spell Projectiles", "Damage as Extra Chaos Damage"]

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


def slot_of(name):
    return SLOT.get(name, "Weapon 1")


def owned(name, picks, slot=None, rolls=()):
    return {"unique": name, "slot": slot or slot_of(name), "picks": picks, "rolls": [{"line": k, "roll": v} for k, v in rolls]}


# (Morior Invictus's lines count for each socket that is filled)
FILLED = {"Body Armour": ["Iron Rune", "Iron Rune"]}


def build(name="Morior Invictus", picks=None, rolls=(), **over):
    return CandidateBuild.model_validate({**BASE, "items": [{"unique": name, "slot": slot_of(name)}],
                                          "unique_rolls": [owned(name, picks, rolls=rolls)] if picks else [], **over})


def score(engine, *args, **over):
    return engine.score(build(*args, **over).to_driver())


def lines_of(name, picks):
    return sorted(x for option in _picked_lines(PICKS[name], picks) for x in option["lines"])


def notes(result):
    return [w for w in server._summarise(result)["warnings"] if w.startswith((playability.PICKS_OWN, playability.PICKS_DEFAULT))]


def kept(got):
    return [u.picks for u in got.candidate().unique_rolls if u.picks]


def _import(*items):
    text = "".join(f'<Item id="{i}">{t}</Item>' for i, (_, t) in enumerate(items, 1))
    slots = "".join(f'<Slot name="{s}" itemId="{i}"/>' for i, (s, _) in enumerate(items, 1))
    return import_pob_xml(
        '<PathOfBuilding2><Build level="90" className="Witch" ascendClassName="None" mainSocketGroup="1"/>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        '<Gem nameSpec="Fireball" skillId="FireballPlayer" level="20" enabled="true"/></Skill></SkillSet></Skills>'
        f'<Items activeItemSet="1">{text}<ItemSet id="1">{slots}</ItemSet></Items></PathOfBuilding2>')


def written(name, picks, roll=0.5, leave_out=(), more=(), slot=None):
    """A code with the item's lines as the game shows them, those of these choices among them."""
    u = next(u for u in _uniques().values() if u["name"] == name)
    lines = [*u.get("implicits", []), *u["mods"]]
    for x in lines_of(name, [x for c in PICKS[name] for x in c["default"]]):
        lines.remove(x)
    lines += [x for x in lines_of(name, picks) if x not in leave_out]
    return slot or slot_of(name), "\n".join(["Rarity: UNIQUE", name, u["base"], "Implicits: 0", *(_apply_range(x, roll) for x in lines), *more])


# -- the data and the format


def test_the_data_lists_the_fourteen():
    assert len(PICKS) == 14 and {"Morior Invictus", "Loreweave", "Grip of Kulemak", "The Unborn Lich"} < set(PICKS) and "Mageblood" not in PICKS
    for name, choices in PICKS.items():
        for choice in choices:
            assert len(choice["default"]) == choice["count"] and set(choice["default"]) <= {x["name"] for x in choice["from"]} | {"None"}, name


@pytest.mark.parametrize("bad", [[], ["x"] * 9, [""], ["x" * 81], ["Life\nRarity: RARE"]])
def test_the_format_has_bounds(bad):
    with pytest.raises(ValidationError):
        CandidateBuild.model_validate({**BASE, "unique_rolls": [owned("Morior Invictus", bad)]})


# -- the engine


def test_every_choice_goes_in_and_comes_back(engine):
    for name, choices in PICKS.items():
        if sum(c["count"] for c in choices) != 1:
            continue
        for option in choices[0]["from"]:
            got = score(engine, name, [option["name"]])
            own, = got["uniquePicks"]
            assert own["own"] and own["picks"] == [option["name"]] and len(own["lines"]) == len(option["lines"]), (name, option)
            again, = kept(import_pob_xml(got["xml"]))
            assert lines_of(name, again) == lines_of(name, [option["name"]])


@pytest.mark.parametrize("name, picks", [
    ("Morior Invictus", MINE), ("Morior Invictus", ["Life (Pre 0.4.0)", "Attributes", "Mana", "Pre 0.4.0"]), ("The Unborn Lich", LICH),
    *(("Loreweave", [x["name"] for x in PICKS["Loreweave"][0]["from"]][i:i + 3]) for i in (0, 40, 80)),
    ("Grip of Kulemak", [x["name"] for x in PICKS["Grip of Kulemak"][0]["from"]][3:40:10])])
def test_several_choices_go_in_and_come_back(engine, name, picks):
    got = score(engine, name, picks)
    assert got["uniquePicks"][0]["own"] and got["uniquePicks"][0]["picks"] == picks
    again = import_pob_xml(got["xml"])
    assert lines_of(name, kept(again)[0]) == lines_of(name, picks)
    assert engine.score(again.candidate().to_driver())["stats"] == got["stats"]


def test_the_lines_count_and_the_next_build_has_the_default(engine):
    plain, mine = score(engine, runes=FILLED), score(engine, picks=MINE, runes=FILLED)
    assert plain["uniquePicks"][0]["own"] is False and sorted(plain["uniquePicks"][0]["picks"]) == sorted(MORIOR)
    assert mine["stats"]["Life"] < plain["stats"]["Life"] and mine["stats"]["FireResist"] > plain["stats"]["FireResist"]
    assert score(engine, runes=FILLED)["stats"] == plain["stats"] == score(engine, picks=MORIOR, runes=FILLED)["stats"]
    assert score(engine, "The Unborn Lich", LICH)["stats"]["CombinedDPS"] > 2 * score(engine, "The Unborn Lich")["stats"]["CombinedDPS"]


def test_a_line_that_isnt_there_counts_nothing(engine):
    def life(*picks):
        return score(engine, picks=[*picks, "Current"], runes=FILLED)["stats"]["Life"]

    assert life("Life", "None", "None") == life("Life", "Mana", "Spirit") > life("Spirit", "None", "None") == life("Mana", "Spirit", "Global Defences")
    dps = [score(engine, "The Unborn Lich", p)["stats"]["CombinedDPS"] for p in (LICH, [*LICH[:3], "None"], [LICH[0], "None", "None", "None"])]
    assert dps[0] > dps[1] > dps[2]


@pytest.mark.parametrize("picks", [
    ["Nope", "Life", "Mana", "Current"], ["Life", "Mana", "Spirit"], ["Life", "Life", "Mana", "Current"],  # renamed; too few; one twice
    ["Life", "Life (Pre 0.4.0)", "Mana", "Current"], ["Spirit", "Life", "Mana", "Attributes"], ["Spirit", "Life", "Current", "Pre 0.4.0"], ["None"] * 4])
def test_lines_one_piece_cant_have_are_refused(engine, picks):
    got = score(engine, picks=picks)
    assert got["stats"] == score(engine)["stats"] and got["uniquePicks"][0]["own"] is False
    assert any("keeps the default ones" in w for w in got["warnings"])


def test_a_wrapped_line_the_wrong_way_round():
    line = "10% chance to revive one of your Persistent Minions when you kill an enemy affected by Abyssal Wasting"
    lines = [_ModLine(text=t, flags=set(), range=None, implicit=False, raw=t) for t in ("(6-10)% increased Spirit", "enemy affected by Abyssal Wasting", line[:-34])]
    assert lines[2].raw.endswith("kill an")
    names, missing = _own_picks(lines, PICKS["Grip of Kulemak"])
    assert "Kurgal Abyssal Wasting Revive Chance" in names and missing == 0


def test_wrapped_lines_apart(engine):
    ground = [f"{x} Ground Boost 1" for x in ("Bereks Grip Shocked", "Bereks Pass Chilled", "Bereks Respite Ignited")]
    for picks in ([*ground[:2], "None"], [ground[2], ground[0], "Glowswarm 1"], ground, [ground[1], "The Taming Elemental Ground Boost 1", ground[2]]):
        got = score(engine, "Loreweave", picks)
        want = lines_of("Loreweave", picks)
        shown = got["uniquePicks"][0]["lines"]
        assert len(shown) == len(want) and {x for x in want if not _RANGE.search(x)} <= set(shown)
        again = import_pob_xml(got["xml"])
        assert lines_of("Loreweave", kept(again)[0]) == want
        assert not any("can't be" in w for w in again.warnings) or "None" in picks


def test_a_wrapped_line_leaves_the_others_their_rolls(engine):
    name, fire = "Grip of Kulemak", "Abyssal Wasting also applies -(15-10)% to Fire Resistance"
    for more in ("None", "Kurgal Abyssal Wasting Revive Chance"):
        low, high = (score(engine, name, ["Amanamu Abyssal Wasting Reduces Fire Res", more, "None", "None"], [(fire, r)]) for r in (0.0, 1.0))
        assert "-15%" in low["uniquePicks"][0]["lines"][0] and "-10%" in high["uniquePicks"][0]["lines"][0]
        assert low["stats"]["CombinedDPS"] > high["stats"]["CombinedDPS"]
        assert not any("its roll isn't used" in w for w in low["warnings"] + high["warnings"])


def test_the_number_of_a_line_whose_rows_are_apart_isnt_read():
    rows = [_ModLine(text=t, flags=set(), range=None, implicit=False, raw=t) for t in ("while near", "Other", "Enemies take 12% more")]
    assert _rolls_of("Enemies take (10-20)% more while near", rows, True) == []


def test_every_choice_takes_its_rolls(engine):
    """Every line that can roll, of every choice, among others of the same unique."""
    for name in ("Grip of Kulemak", "Loreweave", "Morior Invictus", "The Unborn Lich"):
        choices = PICKS[name]
        names = [x["name"] for x in choices[0]["from"] if x["lines"]]
        if name == "Morior Invictus":
            sets = [[a, "None", "None", "Current"] for a in names if _kind(a)]
        elif len(choices) > 1:
            sets = [LICH]
        else:
            n = choices[0]["count"]
            sets = [(names[i:i + n] + names)[:n] for i in range(0, len(names), n)]
        for picks in sets:
            rolling = [x for x in lines_of(name, picks) if _RANGE.search(x)]
            got = score(engine, name, picks, [(x, 1.0) for x in rolling]) if rolling else {"warnings": []}
            assert not [w for w in got["warnings"] if "its roll isn't used" in w or "can't have these" in w], picks


def test_two_lines_read_as_one_take_no_others_place(engine):
    """Path of Building puts Veilpiercer 3's row under Blistering Bond 1's number: four lines for three places."""
    for picks in (["Blistering Bond 1", "Kulemak 13", "Mings Heart 1"], ["Mings Heart 1", "Glowswarm 1", "Blistering Bond 1"], ["Blistering Bond 1", "Kulemak 13", "Veilpiercer 3"]):
        got = score(engine, "Loreweave", picks)
        again = import_pob_xml(got["xml"])
        if "Veilpiercer 3" not in picks:
            assert sorted(kept(again)[0]) == sorted(picks)
        assert "Kulemak 13" in kept(again)[0] or "Kulemak 13" not in picks
        assert engine.score(again.candidate().to_driver())["stats"]["CombinedDPS"] == got["stats"]["CombinedDPS"]


def test_two_wrapped_lines_with_the_same_end():
    rest = "enemy affected by Abyssal Wasting"
    starts = ["10% chance to revive one of your Persistent Minions when you kill an", "15% chance to gain Onslaught for 3 seconds when you kill an"]
    lines = [_ModLine(text=t, flags=set(), range=None, implicit=False, raw=t) for t in (rest, starts[0], rest, starts[1])]
    names, _ = _own_picks(lines, PICKS["Grip of Kulemak"])
    assert {"Kurgal Abyssal Wasting Revive Chance", "Amanamu Abyssal Wasting Onslaught Chance"} < set(names)


def test_two_grips_keep_their_own(engine):
    names = [x["name"] for x in PICKS["Grip of Kulemak"][0]["from"]]
    one, two = names[3:40:10], names[5:42:10]
    items = [{"unique": "Grip of Kulemak", "slot": s} for s in ("Ring 1", "Ring 2")]
    got = score(engine, items=items, unique_rolls=[owned("Grip of Kulemak", two, "Ring 2"), owned("Grip of Kulemak", one, "Ring 1")])
    assert sorted(x["picks"] for x in got["uniquePicks"]) == sorted([one, two])
    wrapped, = (x["lines"] for x in got["uniquePicks"] if x["picks"] == two)
    assert len(wrapped) == 4 and any(x.endswith("when you kill an enemy affected by Abyssal Wasting") for x in wrapped)
    assert {u.slot: lines_of("Grip of Kulemak", u.picks) for u in import_pob_xml(got["xml"]).candidate().unique_rolls} == {
        "Ring 1": lines_of("Grip of Kulemak", one), "Ring 2": lines_of("Grip of Kulemak", two)}


# -- what the result says


def test_the_result_says_which(engine):
    assert notes(score(engine, picks=MINE)) == [playability.PICKS_OWN + "Morior Invictus (Spirit, Global Defences, All Resistances)"]
    note, = notes(score(engine))
    assert note.startswith(playability.PICKS_DEFAULT + "Morior Invictus (Spirit, Life, Mana)") and "can have others" in note
    assert notes(score(engine, items=[])) == []
    assert playability.picks_note(None) == playability.picks_note([]) == playability.picks_note([None]) == []


def test_loreweave_shows_the_numbers_that_count(engine):
    picks = ["Cracklecreep 1", "Kulemak 13", "Mings Heart 1 Big Range"]
    rolling = [x for x in lines_of("Loreweave", picks) if _RANGE.search(x)]
    low, high = (notes(score(engine, "Loreweave", picks, [(x, r) for x in rolling]))[0] for r in (0.0, 1.0))
    assert low != high and not _RANGE.search(low) and not _RANGE.search(high) and "Cracklecreep" not in low


# -- the import


def test_every_choice_written_out_is_read_back():
    for name, choices in PICKS.items():
        if sum(c["count"] for c in choices) != 1:
            continue
        for option in choices[0]["from"]:
            got = _import(written(name, [option["name"]]))
            assert lines_of(name, kept(got)[0]) == lines_of(name, [option["name"]]), (name, option)
            assert not any("can't be" in w for w in got.warnings)


@pytest.mark.parametrize("name, picks", [("Morior Invictus", MINE), ("Morior Invictus", ["Life", "Mana", "Attributes", "Current"]), ("The Unborn Lich", LICH)])
def test_several_written_out_are_read_back(name, picks):
    got = _import(written(name, picks))
    assert lines_of(name, kept(got)[0]) == lines_of(name, picks) and not any("can't be" in w for w in got.warnings)


def test_a_line_that_cant_be_found_is_said_and_no_default_takes_its_place(engine):
    lost = lines_of("Morior Invictus", ["Global Defences", "None", "None", "None"])
    got = _import(written("Morior Invictus", MINE, leave_out=lost))
    mine, = kept(got)
    assert "None" in mine and not {"Life", "Mana"} & set(mine)
    assert any("1 of the lines it can have can't be found on it; nothing is counted in its place" in w for w in got.warnings)
    assert "Life" not in notes(engine.score(got.candidate().to_driver()))[0]


def test_when_none_can_be_found_it_has_the_default_and_that_is_said(engine):
    got = _import(("Weapon 1", "Rarity: UNIQUE\nGuiding Palm\nShrine Sceptre\nImplicits: 0\nSomething else"))
    assert kept(got) == [] and any("can't be told" in w and "Lightning" in w for w in got.warnings)
    assert notes(engine.score(got.candidate().to_driver()))[0].startswith(playability.PICKS_DEFAULT)


def test_odd_text_is_no_line():
    morior = PICKS["Morior Invictus"]
    long = [_ModLine(text=t, flags=set(), range=None, implicit=False, raw=t) for t in ("Gain " + "1" * 1000, "+" + "1" * 100 + " to maximum Life per Socket filled")]
    assert _own_picks(long * 60, morior) is None
    twice = [_ModLine(text=t, flags=set(), range=None, implicit=False, raw=t) for t in ["+60 to maximum Life per Socket filled"] * 3]
    names, missing = _own_picks(twice, morior)
    assert [_kind(x) for x in names].count("Life") == 1 and missing >= 2


def test_a_code_with_one_item_in_many_slots_stays_quick(monkeypatch):
    """The lines are looked for once an item, and not at all for items past the most a build has."""
    from exalt_engine import pob_import
    calls = []
    monkeypatch.setattr(pob_import, "_own_picks", lambda *a: calls.append(1) or _own_picks(*a))
    lines = [x for option in PICKS["Loreweave"][0]["from"] for x in option["lines"]][:64]
    text = "\n".join(["Rarity: UNIQUE", "Loreweave", "Ringmail", "Implicits: 0", *(f"{_apply_range(x, 1.0)} {i}" for i, x in enumerate(lines))])
    got = _import(*[("Body Armour", text)] * 40)  # forty items, one slot
    assert len(calls) == len(got.build["items"]) == 16
    calls.clear()
    got = _import(*[("Body Armour", text + "\nUnidentified")] * 40)
    assert calls == [] and got.build["items"] == [] and not any("of the lines" in w or "can't be told" in w for w in got.warnings)
    same = import_pob_xml('<PathOfBuilding2><Build level="90" className="Witch" ascendClassName="None" mainSocketGroup="1"/>'
                          '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
                          '<Gem nameSpec="Fireball" skillId="FireballPlayer" level="20" enabled="true"/></Skill></SkillSet></Skills>'
                          f'<Items activeItemSet="1"><Item id="1">{text}</Item><ItemSet id="1">' + '<Slot name="Body Armour" itemId="1"/>' * 400
                          + "</ItemSet></Items></PathOfBuilding2>")
    assert len(calls) == 1 and len(same.build["items"]) == 16


def test_loreweaves_line_in_rows_reads_as_one():
    lines = _picked_lines(PICKS["Loreweave"], ["The Taming Elemental Ground Boost 1", "None", "None"])[0]["lines"]
    note, = playability.picks_note([{"name": "Loreweave", "own": True, "picks": ["The Taming Elemental Ground Boost 1", "None", "None"], "lines": lines}])
    assert "have: 33%" in note and "Ignited Ground, 33%" in note and ";" not in note


@pytest.mark.parametrize("line, text, want", [
    ("+(50-100) to all Attributes", "{range:1}+(40-60) to all Attributes", [0.2]),  # rolled in another range: its number where it fits
    ("+(50-100) to all Attributes", "{range:1}+(10-20) to all Attributes", []),  # past the end: the average
    ("+(50-100) to all Attributes", "+20 to all Attributes", [0.0]),
    ("(-15-15)% reduced Cast Speed", "9% increased Cast Speed", [0.2]),  # a range that goes below zero
    ("(-15-15)% reduced Cast Speed", "9% reduced Cast Speed", [0.8])])
def test_rolls_from_another_range(line, text, want):
    tagged = text.startswith("{")
    raw = text.split("}")[-1]
    one = _ModLine(text=_apply_range(raw, 1.0) if tagged else raw, flags=set(), range=1.0 if tagged else None, implicit=False, raw=raw)
    assert [roll for _, roll, _ in _rolls_of(line, [one], True)] == want


# -- saved builds and runs


def test_a_saved_build_keeps_them():
    mine = build(picks=MINE)
    assert CandidateBuild.model_validate(server._compact(mine)) == mine
    assert mine.without_import_only().unique_rolls == [] and mine.without_import_only(only_sets=True).unique_rolls == mine.unique_rolls


def _run(mode):
    return SimpleNamespace(request={"mode": mode}, starter_build=server._compact(build(picks=MINE)))


def _picks(b):
    return [x.get("picks") for x in b.to_driver()["items"]]


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_every_build_of_the_run_with_the_unique_has_the_players(mode):
    for version in (build(), build(picks=MORIOR), build(items=[{"unique": "Morior Invictus"}], **{"class": "Warrior"})):
        assert _picks(server._with_starter_data(_run(mode), version)) == [MINE]
    assert _picks(server._with_starter_data(_run(mode), build("Loreweave"))) == [None]


def test_an_open_run_has_the_default_and_says_what_it_left_out():
    mine = build(picks=MINE)
    opened = server._with_starter_data(_run("open"), mine)
    assert _picks(opened) == [None] and "own lines" in server._import_only_dropped(mine, opened)[0]


@pytest.mark.slow
def test_the_optimizer_scores_with_them_and_keeps_them(engine):
    mine = build("The Unborn Lich", LICH)
    got = engine.optimize(mine.to_driver(), {"max_evaluations": 300})
    best = apply_variant(mine, got["variants"][0])
    assert best.unique_rolls == mine.unique_rolls
    again = engine.score(best.to_driver())
    assert again["uniquePicks"][0]["picks"] == LICH and again["uniquePicks"][0]["own"]
    assert again["stats"]["CombinedDPS"] == pytest.approx(got["variants"][0]["objective"], rel=0.005)
