"""A build that keeps up several totems is re-tuned twice: for one totem, and to pay for them all (lua/optimizer.lua
all_totems). What the second one pays for, which of the two goes first, and what is said about it.

Tests that run Path of Building are skipped if it isn't set up, like tests/test_engine.py.
"""

from dataclasses import replace

import pytest

from exalt_engine import benchmark, metagame, server, tuning
from exalt_engine.goal import get_goal
from exalt_engine.optimize import optimize_build
from exalt_engine.pob import PobEngine
from test_totems import AWT, CASTER, CROSSBOW, SPELL, SWAP, WARRIOR, close, made, version

engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
slow = pytest.mark.slow
CANT = f"{tuning.CANT_SUSTAIN}: x"


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def totem(keeps, total):
    return {"name": AWT, "held": True, "keeps": keeps, "totems_total": total}


def single(score, keeps=1, total=None, code="one", **extra):
    return tuning.Attempt(round=0, score=score, stats={}, totem=totem(keeps, total or score * keeps), pob_code=code, **extra)


def two(one, many_score, keeps=5, total=None, made_for=5):
    """A build with both versions, the one for one totem in front (as the server makes it)."""
    many = single(many_score, keeps, total, code="many", made_for=made_for)
    return replace(one, other_totems=tuning.as_version(many))


def run_of(mode="improve", score=1000.0, keeps=5, code=True, original=True, **own):
    run = tuning.Run.new({"mode": mode})
    run.totems = {"name": AWT, "keeps": keeps, "totems_total": score * keeps, "score": score, "code": code}
    if original:
        extra = {"kept_own": {"re_tuned": 900, "lasting": score, "totems_total": score * keeps, "totem_reference": totem(keeps, score * keeps)}}
        run.add_concept("Mine", "i", {"boss": "Sunder"}, single(score, keeps, code="own", **(extra if code else {}), **own), baseline=True)
    return run


def add(run, a, name="V"):
    run.add_concept(name, "i", {"boss": "Sunder"}, a)
    return a


# -- which version goes first --------------------------------------------------------------


@pytest.mark.parametrize("one, many, first, words", [
    # only the one that pays for five beats theirs (1,000 and 5,000) on both numbers
    ((2000, 1), (1500, 5), "many", "Made for 5 totems: one totem deals 1,500 and it can keep up 5, as your build does. A version for one "
                                   "totem deals 2,000 but can keep up only 1, so with all its totems up this one deals more."),
    # both do: the higher Boss DPS, and the other said beside it
    ((2000, 3), (1500, 5), "one", "where this one keeps up 3. This one deals more with one totem; that one deals more with all its totems up. "
                                  "Both deal more than yours with all their totems up."),
    ((2000, 3), (1205, 5), "one", "but with all its totems up it doesn't deal over 1% more than this one. Both deal more than yours"),
    ((1700, 3), (1700, 5), "one", "where this one keeps up 3. This one deals as much with one totem; that one deals more with all"),
    # it pays for five but one totem isn't over 1% better than theirs: the one that beats both stays
    ((1300, 4), (1005, 6), "one", "with all its totems up it deals more than this one, but one totem doesn't deal over 1% more than your build's."),
    # it fails on one totem and deals less with all up too
    ((1300, 5), (1005, 6), "one", "but with all its totems up it doesn't deal over 1% more than this one."),
    # neither beats theirs: the most with all totems up
    ((2000, 1), (800, 5), "many", "so with all its totems up this one deals more."),
    ((2000, 2), (800, 5), "one", "but with all its totems up it doesn't deal over 1% more than this one."),
])
def test_which_of_the_two_versions_goes_first(one, many, first, words):
    run = run_of()
    a = add(run, two(single(*one), *many))
    assert (a.made_for, a.pob_code) == ((5, "many") if first == "many" else (None, "one"))
    assert a.score == (many if first == "many" else one)[0] and a.other_totems["pob_code"] == ("one" if first == "many" else "many")
    found = server._totem_versions(a, run)
    assert words in found["note"] and found["other"]["pob_code"] == a.other_totems["pob_code"]
    # the choice is the run's, whichever was in front, and survives being saved
    again = tuning.Run.from_json(run.to_json()).concepts[1].attempts[0]
    run.settle_totems(again)
    assert again.pob_code == a.pob_code


def test_a_version_that_cant_pay_for_one_totem_is_never_first():
    fix = {"over_limit": True, "damage_before": 3000, "damage_after": 1200, "totems_total": 1200,
           "other_version": {"score": 1200.0, "sustains": True, "pob_code": "paid", "build": None, "totem": totem(1, 1200)}}
    a = add(run_of(), two(single(3000, unverified=CANT, cannot_sustain=CANT, sustain_fix=fix), 1500))
    assert a.made_for == 5 and a.unverified is None and a.sustain_fix is None
    found = server._totem_versions(a, run_of())
    # compared with its version whose mana lasts; the stronger one that may not is beside it too
    assert "A version for one totem deals 1,200 and can keep up only 1" in found["note"] and found["other"]["pob_code"] == "paid"
    assert found["unpaid"]["score"] == 3000 and found["unpaid"]["pob_code"] == "one" and not found["unpaid"]["sustains"]
    # with no version whose mana lasts there is nothing to compare
    a = add(run_of(), two(single(3000, unverified=CANT, cannot_sustain=CANT), 700))
    assert a.made_for == 5 and server._totem_versions(a, run_of())["other"] is None


def test_the_order_builds_come_in_never_changes_the_choice():
    given = dict(score=1000.0, keeps=5)
    before = run_of(original=False, **given)
    a = add(before, two(single(2000, 3), 1500))
    assert a.made_for is None  # (both beat the build they gave: Boss DPS)
    # their build with better supports deals 7,000 with all its totems up: now only the version for five beats it
    kept = {"re_tuned": 900, "lasting": 1400, "totems_total": 7000, "totem_reference": {**totem(5, 7000), "supports": True}}
    before.add_concept("Mine", "i", {"boss": "Sunder"}, single(1400, 5, code="own", kept_own=kept), baseline=True)
    assert a.made_for == 5 and a.score == 1500 and before.may_replace_own(a)
    after = run_of(original=False, **given)
    after.add_concept("Mine", "i", {"boss": "Sunder"}, single(1400, 5, code="own", kept_own=kept), baseline=True)
    assert add(after, two(single(2000, 3), 1500)).made_for == 5
    # dropped, the build as they gave it is still the least to beat
    before.drop_concept("c2", "x")
    assert a.made_for is None and before.totems_to_beat()["totems_total"] == 5000


@pytest.mark.parametrize("mode", ["refine-meta", "improve"])
def test_an_original_without_a_code_that_comes_last_settles_first(mode):
    for late in (False, True):
        run = run_of(mode, keeps=2, code=False, original=False)

        def mine(run=run):
            run.add_concept("Mine", "i", {"boss": "Sunder"}, two(single(1500, 1), 1400, 5), baseline=True)

        if not late:
            mine()
        a = add(run, two(single(2000, 2), 1450, 5, 7250))
        if late:
            mine()
        assert a.made_for == 5 and run.best()[1] is a, late


def test_a_note_names_the_build_that_one_totem_must_beat():
    # with their code: 1,121 is over 1% more than their 946, not than its version with better supports, 1,200
    kept = {"re_tuned": 900, "lasting": 1200, "swaps": SWAP, "totems_total": 6000, "totem_reference": {**totem(5, 6000), "supports": True}}
    run = run_of(score=946.0, original=False)
    run.add_concept("Mine", "i", {"boss": "Sunder"}, single(1200, 5, code="own", kept_own=kept), baseline=True)
    a = add(run, two(single(1500, 5), 1121, 8))
    assert a.made_for is None and "one totem doesn't deal over 1% more than your build's with better supports." in server._totem_versions(a, run)["note"]
    # without it the bar is the re-tuned original, by any margin
    for mode, whose in (("improve", "your build's"), ("refine-meta", "the original's")):
        run = run_of(mode, score=1035.0, code=False, original=False)
        run.add_concept("Mine", "i", {"boss": "Sunder"}, single(1160, 5), baseline=True)
        a = add(run, two(single(1500, 5), 1132, 8))
        assert f"one totem doesn't deal more than {whose} as re-tuned here." in server._totem_versions(a, run)["note"]


def test_a_note_never_names_better_supports_there_are_none_of():
    # (what is kept of the build as they gave it is rounded to a tenth)
    run = run_of(score=1000.0, original=False)
    given = {"score": 1000.0, "lasting": 1000.04, "totem_reference": totem(5, 5000.2), "totems_total": 5000.2}
    run.add_concept("Mine", "i", {"boss": "Sunder"}, single(1050, 5, code="re", as_given=given), baseline=True)
    a = add(run, two(single(1400, 4), 1005, 6))
    assert run.score_to_beat(a)["which"] == "given"
    assert "one totem doesn't deal over 1% more than your build's." in server._totem_versions(a, run)["note"]


def test_better_supports_of_a_run_saved_before_still_say_why():
    old = {"keeps": 3, "theirs": 5, "loses": True, "close": False, "dot": False, "supports": False}
    assert server._totems_why(old) == "it can keep up 3 totems where yours keeps up 5"
    assert "your build with better supports keeps up 5" in server._totems_why({**old, "supports": True})


def test_a_verdict_says_which_version_it_judged():
    run = run_of(original=False)
    kept = {"re_tuned": 900, "lasting": 1400, "totems_total": 7000, "totem_reference": {**totem(5, 7000), "supports": True}}
    run.add_concept("Mine", "i", {"boss": "Sunder"}, single(1400, 5, code="own", kept_own=kept), baseline=True)
    add(run, two(single(2400, 3), 1500))
    close(run)
    said = run.record_round("c2", two(single(2050, 3), 1650))["verdict"]
    row = run.concepts[1].attempts[-1]
    assert row.score == 1650 and row.verdict == said
    run.drop_concept("c1", "x")
    assert row.score == 2050 and row.verdict == said + " (judged as its version for 5 totems, 1,650)"
    run.concepts[0].status = tuning.BASELINE
    run._settle_all()
    assert row.score == 1650 and row.verdict == said


def test_a_sturdier_version_that_meets_its_targets_goes_first():
    one, many = version(2000, 3), {**version(1500, 5), "made_for": 5}
    for met in ((False, True), (True, False), (True, True)):
        o = {**one, "constraints_met": met[0], "other_totems": {**many, "constraints_met": met[1]}}
        assert server._put_first(o, lambda *_: True)["score"] == (1500 if met == (False, True) else 2000)


def test_a_round_is_judged_by_one_totem_and_says_the_rest():
    run = run_of()
    add(run, single(1500, 5))
    close(run)
    out = run.record_round("c2", two(single(4000, 1), 1800))
    assert out["score"] == 1800 and "(+20.0% vs best so far); with all the totems each can keep up: +20.0%" in out["verdict"]


# -- the number to beat --------------------------------------------------------------------


def test_with_their_build_out_of_the_run_the_most_with_all_totems_up_is_the_answer():
    broken = single(0.0, broken="x")
    for original in (None, broken, single(1000, 5)):
        run = run_of(original=False)
        if original is not None:
            run.add_concept("Mine", "i", {"boss": "Sunder"}, original, baseline=True)
        strong, most = add(run, single(3000, 1), "A"), add(run, single(1100, 4), "B")
        if original is not None and not original.broken:
            assert run.best()[1] is original
            run.drop_concept("c1", "x")
        assert run.short_of_given() and run.best()[1] is most
        why = server._picked_because(run, (*run.best(), None))
        assert "the build you gave deals more that way: 5,000 against 4,400" in why
        assert [x for _, x in run.totem_rivals(run.best())] == [strong]
        assert "can't be the answer as it is" in server._totem_verdict(run, strong)
        # one that beats their number is the answer as in any run
        winner = add(run, single(1200, 5), "C")
        assert run.best()[1] is winner and not run.short_of_given()


def test_a_popular_build_and_one_written_down_are_held_to_the_same_number():
    for mode in ("refine-meta", "improve"):
        run = run_of(mode, code=False)
        hits, both = single(3000, 1), single(1005, 6)
        for a in (hits, both):
            add(run, a)
        assert run.loses_with_totems(hits) and not run.may_replace_own(hits)
        # (without their code the 1% is on all totems only: here 5 of 1,000 against 6 of 1,005)
        assert run.may_replace_own(both) and run.best()[1] is both and run.beats_given(None, 1001, 5100)
        assert not run.beats_given(None, 1001, 5040) and not run.beats_given(None, 999, 9000)
        assert ("one of the original's totems" if mode == "refine-meta" else "one of your totems") in server._run_totems_text(
            run, tuning.Attempt(round=0, score=3000.0, stats={}))
        text = server._run_totems_text(run, hits)
        assert ("the original" in text) is (mode == "refine-meta") and "keeps up 5" in text
    # a build that keeps up one totem at most sets no such number
    run = run_of("refine-meta", code=False, original=False)
    run.totems = None
    a = add(run, two(single(2000), 1500))
    assert not run.loses_with_totems(a) and a.made_for == 5


def test_their_own_re_tuned_versions_beat_the_build_they_gave_not_themselves(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    given = version(1000, 5)

    def tuned(one, many, tried=()):
        o = {**version(*one), "other_totems": {**version(*many), "made_for": 5}}
        return server._attempt(server._with_own_versions(o, given, list(tried)))

    a = tuned((2000, 1), (1500, 5))
    assert (a.score, a.made_for, a.other_totems["score"]) == (1500, 5, 2000) and not a.kept_own and a.as_given["score"] == 1000
    a = tuned((2000, 3), (1500, 5))
    assert (a.score, a.made_for, a.other_totems["score"], a.other_totems["made_for"]) == (2000, None, 1500, 5)
    # a run keeps that choice, though the re-tuned build is then the number for the others
    run = run_of(original=False)
    run.add_concept("Mine", "i", {"boss": "Sunder"}, a, baseline=True)
    assert a.score == 2000 and run.totems_to_beat()["totems_total"] == 6000 and run.best()[1] is a
    # neither beats theirs: theirs is kept, with each version that hits harder beside it once
    a = tuned((2000, 1), (1200, 3), [version(1500, 3, swaps=SWAP)])
    assert a.score == 1000 and a.kept_own["re_tuned"] == 1200 and a.other_totems is None
    assert [(x["what"].split(" (")[0], x["score"]) for x in a.totem_behind] == [
        ("the re-tuned build", 2000), ("your own build with other supports", 1500), ("the re-tuned build made for 5 totems", 1200)]
    assert len({x["pob_code"] for x in a.totem_behind}) == 3
    # a stronger one whose mana may not last is still beside theirs, whichever copy is compared
    unpaid = version(3000, 1, lasts=False)
    unpaid["sustain_fix"] = {"summary": "x", "over_limit": True, "damage_before": 3000, "damage_after": 950, "totems_total": 950.0,
                             "other_version": {"what": "paid", "score": 950.0, "sustains": True, "pob_code": "p", "build": None, "totem": totem(1, 950)}}
    o = {**unpaid, "other_totems": {**version(800, 5), "made_for": 5}}
    a = server._attempt(server._with_own_versions(o, given, []))
    assert a.score == 1000 and a.kept_own["re_tuned"] == 800
    assert a.sustain_fix["other_version"]["score"] == 3000 and not a.sustain_fix["other_version"]["sustains"]
    # it deals more with all up, but one totem of it is weaker than theirs: said
    a = tuned((2000, 1), (900, 7))
    assert a.score == 1000 and a.kept_own["re_tuned"] == 900
    a = tuned((950, 6, 7000), (900, 7))
    assert a.score == 1000 and "a version made for 5 totems deals more than yours with all its totems up, but one totem of it, 900" in server._kept_own_text(a)


def test_a_gain_of_one_totem_says_what_it_is_with_all_of_them_up(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    # 46.9% with one totem, 3.8% with all five: much of it is bleeding
    given, swapped = version(102703, 5, 513511), version(150833, 5, 532995, swaps=SWAP)
    said = ("Boss DPS is one totem's damage. With all 5 totems up it deals 3.8% more than as you gave it, as much of its damage is over time "
            "(bleeding, poison or ignite), which more totems don't add to. ")
    a = server._attempt(server._with_own_build(version(50642, 5), given, [swapped]))
    assert f"with the change: 150,833. {said}" in server._kept_own_text(a)
    run = run_of(score=102703.0, original=False)
    run.add_concept("Mine", "i", {"boss": "Sunder"}, a, baseline=True)
    beside = server._show_own_supports(run, add(run, single(200000, 5)))["summary"]
    assert f"and its mana still lasts. {said}" in beside and beside.count("one totem") == 1
    gain = server._all_up_gain
    assert gain(totem(6, 9000), 1500, totem(5, 5000), 1000) == (
        "Boss DPS is one totem's damage. With all the totems each can keep up (6 against 5) it deals 80.0% more than as you gave it.")
    # the same gain either way, or theirs keeps up one: nothing to add
    assert gain(totem(5, 7500), 1500, totem(5, 5000), 1000) == gain(totem(5, 7500), 1500, totem(1, 1000), 1000) == gain(None, 1, None, 1) == ""


@pytest.mark.parametrize("mode, code, more", [
    # without a code the original is the popular (or described) build as re-tuned here, 2,000 with 5 totems, like the gain
    ("refine-meta", False, "5.0% more than the original as re-tuned here."), ("improve", False, "5.0% more than your build as re-tuned here."),
    # with it, their build as they gave it, 1,000 with 5
    ("improve", True, "110.0% more than your build as you gave it."),
])
def test_the_gain_with_all_totems_is_against_the_original_shown(monkeypatch, tmp_path, mode, code, more):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path))
    run = run_of(mode, code=code, original=False)
    run.request.update({"starter": {"skill": "Sunder", "ascendancy": "Titan"}} if mode == "refine-meta" else
                       {"original": {"skill": "Sunder", "ascendancy": "Titan", "source": "code" if code else "description"}})
    given = {"score": 1000.0, "stats": {}, "lasting": 1000.0, "totem_reference": totem(5, 5000), "totems_total": 5000, "totem": totem(5, 5000)}
    run.add_concept("Mine", "i", {"boss": "Sunder"}, single(2000, 5, as_given=given if code else None), baseline=True)
    a = add(run, single(2200, 5, 10500))
    result = {}
    server._annotate_result(result, run, run.concepts[1], a, metagame.Availability(None, "x", "missing"))
    note = result["vs_original"]["original_note"]
    assert note.startswith("Boss DPS is one totem's damage. With all 5 totems up it deals ") and more[:-1] in note
    assert result["vs_original"]["gain"] == ("+120%" if code else "+10%")
    # one that no totem uses: only the original's number is one totem's
    run.add_concept("B", "i", {"boss": "Boneshatter"}, tuning.Attempt(round=0, score=12000.0, stats={}))
    b = run.concepts[-1]
    server._annotate_result(result, run, b, b.attempts[0], metagame.Availability(None, "x", "missing"))
    whose = "The original's" if mode == "refine-meta" else "Your build's"
    assert f"{whose} number is one totem's damage. With all 5 of its totems up, this build deals {'140.0' if code else '20.0'}% more than " in (
        result["vs_original"]["original_note"])


def test_other_supports_on_their_build_are_told_to_pay_for_its_totems(monkeypatch):
    import anyio

    asked = []

    class Fake:
        def own_supports(self, xml, options, *_):
            asked.append(options)
            return {"sets": []}

    monkeypatch.setattr(server, "_engine", Fake())
    monkeypatch.setattr(server, "_conditional_supports", lambda: [])
    assert anyio.run(server._own_supports, {**version(1000, 5), "source": "x"}, get_goal(), None) == []
    assert asked[0]["totems"] == "own"


def test_only_a_build_with_their_skill_and_totem_must_pay_for_theirs():
    run = run_of(original=False)
    run.starter_build = server._compact(made(WARRIOR, "Sunder", AWT).model_dump(by_alias=True, mode="json"))
    assert server._totems_for(run, made(WARRIOR, "Sunder", AWT)) == 5
    for other in (made(WARRIOR, "Boneshatter", AWT), made(WARRIOR, "Sunder"), made(WARRIOR, "Sunder", "Mortar Cannon")):
        assert server._totems_for(run, other) is None
    run.totems = None
    assert server._totems_for(run, made(WARRIOR, "Sunder", AWT)) is None


def test_font_of_mana_for_several_totems_says_so():
    raw = {"stats": {"CombinedDPS": 1000.0}, "mainSkill": "Sunder", "damageSplit": {"hit": 1000.0},
           "totem": {"held": True, "name": AWT, "keeps": 5, "bond": True, "needsFont": True}}
    assert any("within 4 metres of your totems" in w for w in server._summarise(raw)["warnings"])
    raw["totem"] = {**raw["totem"], "keeps": 1, "needsFont": None}
    raw["manaSustain"] = {"needsFont": True}
    assert any("within 4 metres of a totem" in w for w in server._summarise(raw)["warnings"])


def test_the_report_gives_each_code_once(monkeypatch, tmp_path):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path))
    a = add(run := run_of(), two(single(2000, 1, sustain_fix={
        "summary": "x", "damage_before": 2500, "damage_after": 2000,
        "other_version": {"what": "the most damaging version", "score": 2500.0, "sustains": False, "pob_code": "unpaid", "build": None}}), 1500))
    result = {}
    server._show_totem_versions(result, a, run)
    ids = [result[k]["build_id"] for k in ("totem_version", "other_version")]
    assert len(set(ids)) == 2 and result["other_version"]["score"] == 2500 and result["totem_version"]["score"] == 2000
    assert "totem" not in result["totem_version"] and "pob_code" not in result["totem_version"]
    result = {}
    server._show_totem_versions(result, a, run, {"one"})  # (already in the answer)
    assert "totem_version" not in result and "Made for 5 totems" in result["totem_versions_note"]
    # two versions with nearly the same numbers are one build to the user
    same = add(run_of(), two(single(1500, 5), 1490))
    assert server._totem_versions(same) is None


# -- the benchmark --------------------------------------------------------------------------


def test_the_benchmark_ranks_both_versions_and_old_files_are_stale():
    def scored(dps, keeps):
        return {"stats": {"CombinedDPS": dps}, "damageSplit": {"hit": dps}, "totem": {"keeps": keeps, "times": 1}}

    class Fake:
        def optimize_xml(self, xml, options, *_):
            assert options["totems"] == "own"
            return {"variants": [{"xml": "one", "objective": 2000.0, "sustained": True}],
                    "all_totems": {"variant": {"xml": "many", "objective": self.many, "sustained": True}}}

        def score_xml(self, xml, *_):
            return scored(2000.0, 1) if xml == "one" else scored(self.many, 5)

    fake = Fake()
    for fake.many, xml in ((1500.0, "many"), (300.0, "one")):
        out = benchmark.score_re_tuned(fake, "x", get_goal())
        assert out["xml"] == xml and out["score"] == out["optimizer_score"] and not out["mana_may_not_sustain"]
    stamp = benchmark.current_stamp()
    assert benchmark.stale_reasons(stamp, stamp) == []
    assert any("rule changed" in r for r in benchmark.stale_reasons({k: v for k, v in stamp.items() if k != "rule"}, stamp))


# -- the optimizer --------------------------------------------------------------------------


def lua(code):
    """Runs Lua in the engine's own interpreter with its modules, no Path of Building; returns what it prints."""
    import subprocess

    from exalt_engine import pob

    out = subprocess.run([str(engine.luajit), "-e", f"package.path = '{(pob.PACKAGE_DIR / 'lua').as_posix()}/?.lua;' .. package.path\n" + code],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return out.stdout.split()


@needs_pob
def test_what_several_totems_lack_by_hand():
    base = """local t = require("totem")
local function out(over)
	local o = { CombinedDPS = 1000, TotalDPS = 800, ExaltTotem = { bond = true, limit = 5, times = 1, keeps = 1, spirit = { each = 75, room = 300 } },
		ExaltManaSustain = { costPerSecond = 20, income = 50, life = { costPerSecond = 3, income = 10 } } }
	for k, v in pairs(over or {}) do o.ExaltTotem[k] = v end
	return o
end
local function say(r) print(r.short.mana or 0, r.short.life or 0, r.short.spirit or 0, r.short.limit or 0, r.paid and 1 or 0, r.total, string.format("%.4f", r.share)) end
"""
    row = lambda code: [float(x) for x in lua(base + code)]  # noqa: E731
    # 5 totems: 100 mana against 50, 15 life against 10, 375 Spirit against 300; hits five times, the 200 over time once
    assert row("say(t.forTotems(out(), 5, 0.05))") == [50, 5, 75, 0, 0, 4200, round(50 / 100 + 5 / 15 + 75 / 375, 4)]
    assert row("say(t.forTotems(out(), 2, 0.05))") == [0, 0, 0, 0, 1, 1800, 0]
    assert row("say(t.forTotems(out(), 7, 0.05))")[3] == 2  # over the limit
    # one totem at most: without Ancestral Bond, or for Mortar Cannon
    assert row("say(t.forTotems(out({ bond = false }), 2, 0.05))")[3] == 1 == row("say(t.forTotems(out({ ready = 5 }), 2, 0.05))")[3]
    # measured against what a search started from: a cheaper skill is as good as the mana it saves
    assert row("""local from = t.forTotems(out(), 5, 0.05).needs
local cheap = out(); cheap.ExaltManaSustain.costPerSecond = 15
say(t.forTotems(cheap, 5, 0.05, from))""")[-1] == round(25 / 100 + 5 / 15 + 75 / 375, 4)
    # within the tolerance of a pool counts as paid; Spirit has none
    assert row("local o = out({ spirit = { each = 60, room = 300 } }); o.ExaltManaSustain = { costPerSecond = 10.01, income = 50 }; say(t.forTotems(o, 5, 0.05))")[4] == 1
    assert row("local o = out({ spirit = { each = 60, room = 299 } }); o.ExaltManaSustain = nil; say(t.forTotems(o, 5, 0.05))")[2] == 1


BOND = {"passives": ["Ancestral Bond"], "level": 90}


@needs_pob
def test_the_totals_of_the_optimizer_and_the_server_are_one_number():
    # (the optimizer adds them up in Lua, what is ranked in Python)
    for supports in (["Bleed I"], ["Culling Strike I"]):
        r = engine.optimize(made(WARRIOR, "Sunder", AWT, supports, **BOND).to_driver(),
                            {"max_evaluations": 50, "sustain_evaluations": 0, "totems": 3})
        assert "all_totems" not in r
        for v in r["variants"]:
            result = v["result"]
            keeps, total = tuning.totem_deals({**result, "totem": {**result["totem"], "keeps": 3}}, result["stats"]["CombinedDPS"])
            assert keeps == 3 and v["totems"]["total"] == pytest.approx(total, rel=1e-3) and total > result["stats"]["CombinedDPS"]


@needs_pob
def test_a_support_that_allows_one_totem_makes_it_one():
    many, one = (engine.score(made(WARRIOR, "Sunder", AWT, supports, **BOND).to_driver())["totem"]
                 for supports in ((), ("Splinter Totem I",)))
    r = engine.score(made(WARRIOR, "Sunder", AWT, ["Splinter Totem I"], **BOND).to_driver())
    assert r["totem"]["onlyOne"]
    # (this small build's mana may not pay for one totem, which has a sentence of its own)
    summary = server._summarise({**r, "totem": {k: v for k, v in r["totem"].items() if k != "short"}})
    assert any("A support on it allows only one totem at a time" in w for w in summary["warnings"])
    assert not any("one active totem" in str(x).casefold() for x in summary.get("not_modelled") or [])
    assert many["limit"] > 1 and one["limit"] == 1 and one["keeps"] == 1


@slow
@needs_pob
@pytest.mark.parametrize("base, skill, totem_gem, supports", [
    (WARRIOR, "Sunder", AWT, ["Heavy Swing", "Bleed I"]), (WARRIOR, "Shockwave Totem", None, ["Heavy Swing"]),
    (CASTER, "Spark", SPELL, []), (CROSSBOW, "Artillery Ballista", None, []),
])
def test_the_optimizer_makes_a_second_version_that_pays_for_the_totems(base, skill, totem_gem, supports):
    build = made(base, skill, totem_gem, supports, **BOND)
    options = {"max_evaluations": 700, "sustain_evaluations": 1500, "top_n": 2}
    plain, both = (optimize_build(engine, build, {**options, **more}) for more in ({}, {"totems": 2}))
    # the version for one totem is untouched, to the last evaluation
    assert "all_totems" not in plain and both["evaluations"] == plain["evaluations"]
    strip = lambda r: [(v["objective"], v["main_supports"], v["items"], v.get("runes")) for v in r["variants"]]  # noqa: E731
    assert strip(plain) == strip(both)
    found = both["all_totems"]
    print(skill, both["input"]["totem"], {k: v for k, v in found.items() if k != "variant"})
    assert found["target"] == 2 and found["evaluations"] <= 1500 + 700
    assert not any(str(s).startswith("Splinter Totem") for r in (plain, both) for v in r["variants"] for s in v["main_supports"])
    if found["reached"] > 1:
        many = found["variant"]
        assert many["result"]["totem"]["keeps"] >= found["reached"] and many["role"] == "all totems"
        assert many["totems"]["paid"] is (found["reached"] == 2)
        # scored again from its build it is the same, as every version is
        assert engine.score(tuning_build(many).to_driver())["stats"]["CombinedDPS"] == pytest.approx(many["objective"], rel=1e-6)
    else:
        assert "variant" not in found


def tuning_build(variant):
    from exalt_engine.build_format import CandidateBuild

    return CandidateBuild.model_validate(variant["build"])


@slow
@needs_pob
def test_a_number_it_cant_pay_for_is_tried_again_at_the_one_it_can():
    options = {"max_evaluations": 300, "sustain_evaluations": 1500, "top_n": 1, "totems": 4}
    found = engine.optimize(made(CASTER, "Spark", SPELL, **BOND).to_driver(), options)["all_totems"]
    assert found["target"] == 4 and found["reached"] == 2 and found["evaluations"] > 1500 + 1000  # (a second search)
    assert found["variant"]["result"]["totem"]["keeps"] >= 2 and found["variant"]["totems"]["paid"] is False
    # other supports on such a build never leave it paying for fewer
    xml = found["variant"]["xml"]
    for s in engine.own_supports(xml, {"max_evaluations": 800, "totems": "own"})["sets"]:
        assert engine.score_xml(s["xml"])["totem"]["keeps"] >= engine.score_xml(xml)["totem"]["keeps"]


@slow
@needs_pob
def test_more_totems_than_may_stand_or_without_the_bond_gives_no_version_that_cant_be():
    options = {"max_evaluations": 300, "sustain_evaluations": 1000, "top_n": 1}
    r = engine.optimize(made(WARRIOR, "Sunder", AWT, ["Heavy Swing"]).to_driver(), {**options, "totems": 5})
    assert "variant" not in (r.get("all_totems") or {})
    r = engine.optimize(made(WARRIOR, "Sunder", AWT, ["Heavy Swing"], **BOND).to_driver(), {**options, "totems": 60})
    found = r["all_totems"]
    limit = r["input"]["totem"]["limit"]
    assert found["target"] == 60 and found["reached"] <= limit
    assert found["reached"] < 2 or found["variant"]["result"]["totem"]["keeps"] >= 2
