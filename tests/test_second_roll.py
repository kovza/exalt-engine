"""The second roll of the gear (lua/optimizer.lua rollAgain) and the choice between its versions and the first search's
(choose), and how a run ranks such a build beside the user's own (tuning.Run.order)."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from exalt_engine import pob, server, tuning
from exalt_engine.build_format import CandidateBuild
from exalt_engine.pob import LUA_DIR, PobEngine

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
slow = pytest.mark.slow


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


# -- the choice, by hand ---------------------------------------------------------------


def choose(today, again, mana=None, again_mana=None):
    """M.choose on made-up versions: (name, damage, lasts, paid for its mana, life, target life, EHP, Strength short, supports), best
    first as the optimizer gives them. Returns the versions' names in order, and what it says of the mana."""
    def version(order, name, damage, lasts=True, paid=False, life=0, target=0, ehp=0, lacks=0, supports=None, second=False):
        short = max(0, target - life)
        report = f"{{ life = {{ value = {life}, target = {target} }}, chaos_resistance = {{ value = 0 }} }}" if target else "{}"
        flag = lambda x: "true" if x else "false"  # noqa: E731
        gems = f"main_supports = {{ {', '.join(map(repr, supports))} }}, " if supports else ""
        return (f"{{ {gems}name = '{name}', order = {order}, objective = {damage}, sustained = {flag(lasts)}, again = {flag(second)} or nil,"
                f" role = {flag(paid)} and 'sustain fix' or nil, constraint_report = {report},"
                f" key = {{ {lacks}, {short}, {0 if lasts else 1}, {damage}, {ehp} }}, searchKey = {{ {lacks}, {short}, 0, {damage}, {ehp} }} }}")

    def info(m):
        if m is None:
            return "nil"
        return "{ " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in m.items()) + " }"

    versions = [[version(i + 1 + 10 * k, *v, second=bool(k)) for i, v in enumerate(vs)] for k, vs in enumerate((today, again))]
    code = f"""package.path = '{(pob.PACKAGE_DIR / "lua").as_posix()}/?.lua;' .. package.path
local M = require("optimizer")
local variants, sustain = M.choose({{ {", ".join(versions[0])} }}, {{ {", ".join(versions[1])} }}, {{ sustain_max_loss = 0.3 }},
	{info(mana)}, {info(again_mana)})
for _, v in ipairs(variants) do print("v", v.name, v.role or "-") end
for k, v in pairs(sustain or {{}}) do print("s", k, tostring(v)) end"""
    out = subprocess.run([str(engine.luajit), "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    rows = [line.split("\t") for line in out.stdout.splitlines()]
    names = [r[1] for r in rows if r[0] == "v"]
    assert sum(r[0] == "v" and r[2] == "max damage" for r in rows) == 1
    return names, {r[1]: json.loads(r[2]) for r in rows if r[0] == "s"}


PAID = {"needed": True, "fixed": True, "deficit_before": 40, "deficit_after": 0, "changes_made": 3}
NOT_PAID = {"needed": True, "fixed": False, "deficit_before": 70, "deficit_after": 9, "changes_made": 5}


@needs_pob
def test_the_versions_beside_the_answer_are_other_sets_of_supports():
    def v(name, damage, supports, lasts=True, paid=False):
        return (name, damage, lasts, paid, 0, 0, 0, 0, supports)

    ab, ac, ad = ["A", "B"], ["A", "C"], ["A", "D"]
    today = [v("one", 1000, ab), v("two", 950, ac), v("three", 900, ad)]
    # the second roll's gear with the same supports in another order takes the place of the first's, not one beside it
    assert choose(today, [v("new", 1100, ["B", "A"]), v("new two", 940, ac)])[0] == ["new", "two", "three"]
    # the version that pays and the strongest one are shown whatever their supports
    names, _ = choose([v("paid", 900, ab, True, True), v("peak", 1000, ab, False)], [v("new", 1100, ab, False)], dict(PAID), dict(NOT_PAID))
    assert names == ["paid", "new"]


@needs_pob
def test_an_answer_that_lasts_stays_one_that_lasts():
    today = [("paid", 531_957, True, True), ("peak", 600_000, False), ("set 2", 590_000, False)]
    # the second roll's peak is far stronger and its own mana step failed: 32.5% is over the limit
    names, mana = choose(today, [("peak again", 788_084, False)], dict(PAID), dict(NOT_PAID))
    assert names[0] == "paid" and "peak again" in names[1:]
    assert mana["kept_lasting"] is True and "over_limit" not in mana and mana["loss"] == 0.325
    # what's said is of the version that pays; the shortfall is the strongest one's, as the two are compared
    assert (mana["fixed"], mana["changes_made"], mana["deficit_before"]) == (True, 3, 70)
    # alone, the first search still puts the stronger one first when paying costs over 30%
    names, mana = choose([("paid", 600, True, True), ("peak", 1000, False)], [], dict(PAID))
    assert names == ["peak", "paid"] and mana["over_limit"] is True and "kept_lasting" not in mana
    # and it isn't a lasting answer then, so the second roll's stronger one may take its place
    names, mana = choose([("paid", 600, True, True), ("peak", 1000, False)], [("peak again", 1100, False)], dict(PAID), dict(NOT_PAID))
    assert names[:2] == ["peak again", "paid"] and mana["over_limit"] is True


@needs_pob
def test_a_build_that_never_had_to_pay_stays_the_answer_over_one_that_cant():
    names, mana = choose([("peak", 100, True)], [("peak again", 110, False)], {"needed": False}, dict(NOT_PAID))
    assert names == ["peak", "peak again"] and mana["needed"] is True and mana["deficit_before"] == 70 and mana["loss"] == 0.091
    names, mana = choose([("peak", 100, True)], [("peak again", 110, True)], {"needed": False}, {"needed": False})
    assert names[0] == "peak again" and mana == {"needed": False}


@needs_pob
def test_the_answer_is_never_worse_than_the_first_searchs():
    today = [("paid", 568_578, True, True), ("peak", 700_000, False)]
    # a better peak whose version that pays ends up 8.3% weaker: the first one stays, and only one is shown
    names, mana = choose(today, [("paid again", 521_386, True, True), ("peak again", 720_000, False)], dict(PAID), dict(PAID, changes_made=9))
    assert names[0] == "paid" and "paid again" not in names and mana["changes_made"] == 3
    names, mana = choose(today, [("paid again", 581_892, True, True), ("peak again", 720_000, False)], dict(PAID), dict(PAID, changes_made=9))
    assert names[0] == "paid again" and "paid" not in names and mana["changes_made"] == 9 and mana["loss"] == 0.192


@needs_pob
def test_the_first_searchs_version_can_win_at_the_final_scoring():
    # the second roll was better in the search, but scored in full (the attribute passives picked again) it isn't
    names, _ = choose([("peak", 1000, True), ("set 2", 980, True)], [("peak again", 990, True)], {"needed": False}, {"needed": False})
    assert names == ["peak", "peak again"]  # (and no more versions than the first search has)
    # the same damage changes nothing, whatever the EHP
    assert choose([("peak", 1000, True)], [("peak again", 1000, True, False, 0, 0, 500)])[0] == ["peak"]
    names, mana = choose([("paid", 900, True, True), ("peak", 1000, False)],
                         [("paid again", 900, True, True, 0, 0, 500), ("peak again", 1000, False, False, 0, 0, 500)], dict(PAID), dict(PAID, changes_made=9))
    assert names[:2] == ["paid", "peak"] and mana["changes_made"] == 3


@needs_pob
def test_targets_come_first_and_a_little_closer_isnt_worth_damage():
    def life(name, damage, value, lasts=True):
        return (name, damage, lasts, False, value, 4000)

    first = lambda today, again: choose([today], [again])[0][0]  # noqa: E731
    # only one gear reaches the target: that one, whichever it is
    assert first(life("old", 1000, 3900), life("new", 600, 4000)) == "new"
    assert first(life("old", 600, 4000), life("new", 1000, 3900)) == "old"
    # neither does: the new one must be at least as close, and deal at least as much
    assert choose([life("old", 1000, 3900)], [life("new", 910, 3929)])[0] == ["old"]
    assert choose([life("old", 1000, 3900)], [life("new", 1100, 3890)])[0] == ["old"]
    assert first(life("old", 1000, 3900), life("new", 1000, 3929)) == "new"
    assert first(life("old", 1000, 3900), life("new", 1100, 3929)) == "new"
    assert choose([life("old", 1000, 3900)], [life("new", 1100, 3929, False)])[0] == ["old"]  # its mana doesn't last
    # a lasting answer stays one even when only the other reaches the target: that one is beside it
    assert choose([life("old", 973, 3965)], [life("new", 1100, 4000, False)], {"needed": False}, dict(NOT_PAID))[0] == ["old", "new"]
    assert choose([life("old", 973, 3965, False)], [life("new", 764, 4000, False)])[0][0] == "new"
    # but one the character can't use is no answer, and what it can use is never dropped for it
    assert choose([("old", 1000, True, False, 3900, 4000, 0, 12)], [life("new", 900, 3900, False)])[0][0] == "new"


# -- beside the user's own build ----------------------------------------------------------


def test_a_version_that_lasts_isnt_ranked_by_the_stronger_one_beside_it():
    assert tuning.MANA_LOSS_LIMIT == 0.3
    cant = f"{tuning.CANT_SUSTAIN}: 10 a second short"

    def order(own, **build):
        run = tuning.Run.__new__(tuning.Run)
        a = tuning.Attempt(round=0, stats={}, **build)
        base = SimpleNamespace(best=tuning.Attempt(round=0, stats={}, score=own, unverified=cant, kept_own={"swaps": []}), status="kept")
        run.__dict__.update(loses_with_totems=lambda _a: False, _behind=lambda _a: False, baseline=lambda: base)
        return tuning.Run.order(run, a)

    fix = {"damage_before": 748_969.0, "damage_after": 505_608.0}
    # it's shown as the 505,608 that lasts, 30.7% under theirs: the 748,969 beside it doesn't put it before theirs
    assert order(730_000.0, score=505_608.0, sustain_fix=fix)[0] is False
    # shown as the stronger one, it counts by that
    assert order(730_000.0, score=748_969.0, unverified=cant, sustain_fix={**fix, "over_limit": True}) == (True, False, 748_969.0)
    # and within the limit the one that lasts still goes before theirs
    assert order(720_000.0, score=505_608.0, sustain_fix=fix) == (True, True, 505_608.0)


def test_a_version_kept_for_its_mana_over_the_limit_says_why():
    args = (1000.0, 675.0, {}, {}, [])
    kept = server._sustain_fix(*args, {**PAID, "max_loss": 0.3, "kept_lasting": True})["summary"]
    assert "cost 32.5% of Boss DPS (1,000 -> 675), over the 30% limit; " in kept and "a version that lasts stays the answer" in kept
    assert "limit" not in server._sustain_fix(*args, PAID)["summary"]
    lives = server._sustain_fix(1000.0, 675.0, {"life": 1900}, {"life": 1700}, [], {**PAID, "max_loss": 0.3, "kept_lasting": True})
    assert lives["summary"].endswith("stays the answer; life 1,900 -> 1,700")


# -- the optimizer ---------------------------------------------------------------------

STRENGTH = "+32 to Strength"
SIZE = {"locked_mods": {}, "top_n": 1, "sustain_evaluations": 0}


def sunder(mods=(), **extra):
    """A Sorceress with a two-handed mace: short of Strength for it, so the first piece rolled (the mace) has to give some."""
    return CandidateBuild.model_validate({
        "name": "x", "class": "Sorceress", "ascendancy": "Stormweaver", "level": 90,
        "items": [{"base": "Massive Greathammer", "slot": "Weapon 1", "mods": list(mods)}],
        "main_skill": {"name": "Sunder", "supports": []}, **extra}).to_driver()


def rolled(variant, slot="Weapon 1"):
    return next((i["mods"] for i in variant["items"] if i["slot"] == slot), None)


def answer(result):
    return [(v["role"], v["objective"], v["items"], v.get("runes")) for v in result["variants"]]


@pytest.fixture(scope="module")
def first_roll():
    return engine.optimize(sunder(), {**SIZE, "second_roll": False})


@slow
@needs_pob
def test_a_requirement_leaves_the_weapon_it_was_rolled_on(first_roll):
    old, new = first_roll["variants"][0], None
    assert STRENGTH in rolled(old)
    result = engine.optimize(sunder(), SIZE)
    new = result["variants"][0]
    # (also a build with no supports to tune)
    assert new["objective"] > 1.1 * old["objective"] and not any("to Strength" in m for m in rolled(new))
    assert any("to Strength" in m for i in new["items"] for m in i["mods"])  # another piece has it now
    stats = new["result"]["stats"]
    assert stats["Str"] >= stats["ReqStr"] if "ReqStr" in stats else not new["result"].get("problems")
    assert result["evaluations"] > first_roll["evaluations"] and not result["timed_out"] and not result["stopped_early"]
    again = engine.optimize(sunder(), SIZE)
    for r in (result, again):
        r.pop("elapsed_s")
    assert result == again


@slow
@needs_pob
def test_the_second_roll_stays_inside_the_searchs_evaluations(first_roll):
    limit = first_roll["evaluations"] + 200  # not enough to roll the gear again
    result = engine.optimize(sunder(), {**SIZE, "max_evaluations": limit})
    off = engine.optimize(sunder(), {**SIZE, "max_evaluations": limit, "second_roll": False})
    assert result["evaluations"] <= limit + 60 and answer(result) == answer(off)
    assert result["stopped_early"] is True and result["timed_out"] is False


@slow
@needs_pob
def test_cut_off_by_the_clock_it_is_dropped_and_said(first_roll, monkeypatch, tmp_path):
    lua = tmp_path / "lua"
    shutil.copytree(LUA_DIR, lua)
    text = (lua / "optimizer.lua").read_text(encoding="utf-8")
    line = "message = string.format(\"refining rares %d/%d (%s)\", done + 1, count, rares[i].slot) })\n"
    assert text.count(line) == 1
    # the clock runs out after the second roll's first piece
    (lua / "optimizer.lua").write_text(text.replace(line, line + "\t\tdeadline.time = 0\n"), encoding="utf-8")
    monkeypatch.setattr(pob, "LUA_DIR", lua)
    slow_one = PobEngine()
    try:
        result = slow_one.optimize(sunder(), SIZE)
    finally:
        slow_one.close()
    assert result["timed_out"] is True and answer(result) == answer(first_roll)


@slow
@needs_pob
def test_mods_to_keep_stay_and_without_a_free_one_nothing_is_rolled_again():
    keep = {**SIZE, "locked_mods": {"Weapon 1": [STRENGTH]}}
    assert STRENGTH in rolled(engine.optimize(sunder([STRENGTH]), keep)["variants"][0])
    # every rare's mods kept, and no room on any: the second roll has nothing to do
    full = engine.optimize(sunder(), {**SIZE, "fill_empty_slots": False, "second_roll": False})["variants"][0]
    only = {"top_n": 1, "sustain_evaluations": 0, "fill_empty_slots": False}
    on, off = (engine.optimize(sunder(rolled(full)), {**only, "second_roll": x}) for x in (True, False))
    assert on["evaluations"] == off["evaluations"] and answer(on) == answer(off)


@slow
@needs_pob
def test_the_version_for_several_totems_still_starts_from_the_first_search():
    build = CandidateBuild.model_validate({
        "name": "x", "class": "Warrior", "ascendancy": "Titan", "level": 90, "passives": ["Ancestral Bond"],
        "items": [{"base": "Massive Greathammer", "slot": "Weapon 1"}],
        "main_skill": {"name": "Sunder", "supports": ["Heavy Swing"], "totem": {"name": "Ancestral Warrior Totem"}}}).to_driver()
    options = {"locked_mods": {}, "top_n": 1, "sustain_evaluations": 1000, "totems": 2}
    on, off = (engine.optimize(build, {**options, "second_roll": x}) for x in (True, False))
    both = [r["all_totems"] for r in (on, off)]
    for r in both:
        r.pop("elapsed_s")
    assert both[0] == both[1]
    assert on["variants"][0]["objective"] >= off["variants"][0]["objective"]
