"""The tuning loop's rules, without PoB: verdicts, early stop, drops, best-so-far, the shared budget."""

import json
import os
import time
from datetime import datetime, timezone

import pytest

from exalt_engine import tuning
from exalt_engine.goal import BOSS_DPS, get_goal
from exalt_engine.tuning import (
    COLLAPSED, DROPPED, FINISHED, FIRST_PASS, KEPT, RESERVE, STOPPED, TUNING,
    Attempt, Run, RunError, RunStore,
)

SKILLS = {"boss": "Spark", "clear": None}


def att(score, broken=None, **kw):
    return Attempt(round=-1, score=score, stats={"combined_dps": score}, broken=broken, **kw)


def close(run):
    """Close the first pass, going on past a top-up offer (fewer than 3 working concepts)."""
    out = run.close_first_pass()
    return run.close_first_pass() if out.get("closed") is False else out


def run_with(*scores):
    run = Run.new({"class": "Sorceress"})
    for i, s in enumerate(scores):
        if isinstance(s, str):
            run.add_concept(f"concept {i + 1}", "idea", SKILLS, att(0, broken=s))
        else:
            run.add_concept(f"concept {i + 1}", "idea", SKILLS, att(s))
    return run


# --- goal -------------------------------------------------------------------


def test_goal_is_boss_dps_against_a_pinnacle_boss():
    goal = get_goal()
    assert goal is BOSS_DPS and goal.pob_stat == "CombinedDPS"
    assert goal.score({"stats": {"combined_dps": 1234.5}}) == 1234.5
    for bad in ({}, {"stats": {}}, {"stats": {"combined_dps": -1}}, {"stats": {"combined_dps": float("nan")}},
                {"stats": {"combined_dps": float("inf")}}, {"stats": {"combined_dps": True}},
                {"stats": {"combined_dps": "9000"}}):
        assert goal.score(bad) == 0.0
    assert goal.apply({"config": {}})["config"] == {"enemyIsBoss": "Pinnacle"}
    # the goal's enemy always wins, and the input isn't mutated
    payload = {"config": {"enemyIsBoss": "None", "conditionEnemyShocked": True}}
    assert goal.apply(payload)["config"] == {"enemyIsBoss": "Pinnacle", "conditionEnemyShocked": True}
    assert payload["config"]["enemyIsBoss"] == "None"
    assert goal.apply({"x": 1}) == {"x": 1, "config": {"enemyIsBoss": "Pinnacle"}}
    assert goal.enemy_overrides({"enemyIsBoss": "None", "enemyLevel": 1, "enemyLightningResist": 0,
                                 "conditionEnemyShocked": True, "enemies": 3}) == [
        "enemyIsBoss", "enemyLevel", "enemyLightningResist"]
    assert goal.enemy_overrides({"enemyIsBoss": "Pinnacle"}) == []
    # enemy conditions belong to the build (Elemental Equilibrium, critical weakness, distance...)
    assert goal.enemy_overrides({"enemyConditionHitByFireDamage": True, "enemyCriticalWeaknessStacks": 5,
                                 "enemyDistance": 30, "enemyMultiplierEnemyPresenceSeconds": 4,
                                 "enemyInRFOrScorchingRay": True, "enemySizePreset": "Large"}) == []
    with pytest.raises(ValueError):
        get_goal("clear_speed")


# --- first pass -------------------------------------------------------------


def test_first_pass_limits_and_broken_concepts():
    run = run_with(1000, "unknown main skill 'Sparkk'", 0, 800)
    c1, c2, c3, c4 = run.concepts
    assert c1.status == "scored" and c4.status == "scored"
    assert c2.status == DROPPED and "unknown main skill" in c2.reason
    assert c3.status == DROPPED and "no damage" in c3.reason  # a zero score is broken
    run.add_concept("five", "idea", SKILLS, att(10))
    with pytest.raises(RunError, match="at most 5"):
        run.add_concept("six", "idea", SKILLS, att(10))
    with pytest.raises(RunError, match="close the first pass"):
        run.check_can_tune("c1")


def test_nan_score_counts_as_broken():
    run = run_with(float("nan"))
    assert run.concepts[0].status == DROPPED and run.concepts[0].attempts[0].score == 0.0


def test_closing_drops_under_half_keeps_two_reserves_rest():
    run = run_with(1000, 499, 500, 900, 700)
    out = close(run)
    status = {c.id: c.status for c in run.concepts}
    assert status == {"c1": KEPT, "c2": DROPPED, "c3": RESERVE, "c4": KEPT, "c5": RESERVE}
    assert "499" in run.concept("c2").reason and "1,000" in run.concept("c2").reason
    assert run.phase == TUNING and out["budget_left"] == 6
    with pytest.raises(RunError, match="first pass is closed"):
        run.add_concept("late", "idea", SKILLS, att(5000))
    with pytest.raises(RunError, match="already closed"):
        close(run)


def test_exactly_half_is_kept_and_ties_keep_the_earlier_concept():
    run = run_with(1000, 500, 1000)
    close(run)
    assert [c.status for c in run.concepts] == [KEPT, RESERVE, KEPT]
    run = run_with(800, 800, 800)
    close(run)
    assert [c.status for c in run.concepts] == [KEPT, KEPT, RESERVE]


def test_all_broken_finishes_without_a_result():
    run = run_with("engine error", "no damage")
    out = close(run)
    assert run.phase == FINISHED and run.best() is None and "No concept worked" in out["next"]
    with pytest.raises(RunError, match="add at least one"):
        Run.new({}).close_first_pass()


# --- tuning rounds ----------------------------------------------------------


def test_early_stop_under_five_percent_and_worse_rounds_never_win():
    run = run_with(1000, 900)
    close(run)
    v = run.record_round("c1", att(1100))  # +10%
    assert v["verdict"].startswith("keep going") and v["best_so_far"] == 1100
    v = run.record_round("c1", att(1140))  # +3.6% vs best-so-far 1100: the leader gets one more try
    assert v["verdict"].startswith("keep going: gain under 5%") and run.concept("c1").status == KEPT
    assert run.concept("c1").best.score == 1140  # a small gain still counts as the best
    v = run.record_round("c1", att(1150))  # a second round in a row without a real gain
    assert v["verdict"].startswith("stop: gain under 5%") and run.concept("c1").status == STOPPED

    v = run.record_round("c2", att(700))  # worse, and it doesn't lead: it stops at once
    assert v["verdict"].startswith("stop: gain under 5%") and "unchanged" in v["verdict"]
    assert run.concept("c2").best.score == 900
    assert run.phase == FINISHED
    c, a = run.best()
    assert (c.id, a.score) == ("c1", 1150)


def test_five_percent_exactly_keeps_going():
    run = run_with(1000)
    close(run)
    assert run.record_round("c1", att(1050))["verdict"].startswith("keep going")


def test_stop_is_measured_against_the_concepts_best_not_the_last_round():
    run = run_with(1000)
    close(run)
    run.record_round("c1", att(1200))
    # 1230 is +2.5% over the best so far (1200) even though it beats the first pass by 23%
    assert "gain under 5% (+2.5% vs best so far 1,200)" in run.record_round("c1", att(1230))["verdict"]


def test_three_rounds_per_concept():
    run = run_with(1000, 950)
    close(run)
    for score in (1100, 1210):
        assert run.record_round("c1", att(score))["verdict"].startswith("keep going")
    v = run.record_round("c1", att(1400))
    assert v["verdict"].startswith("stop: rounds used") and run.concept("c1").status == STOPPED
    with pytest.raises(RunError, match="not being tuned"):
        run.check_can_tune("c1")
    assert run.budget_left == 3


def test_shared_budget_with_reserve_promotion():
    run = run_with(1000, 900, 800)  # c3 waits in reserve
    close(run)
    run.record_round("c1", att(0, broken="unknown gem"))
    v = run.record_round("c1", att(0, broken="unknown gem"))
    assert v["verdict"].startswith("dropped: collapsed after 2 broken rounds")
    assert run.concept("c1").status == COLLAPSED and run.concept("c3").status == KEPT
    assert "c3" in v["promoted"] and run.budget_left == 4
    for score in (1000, 1100, 1210):
        run.record_round("c2", att(score)) if run.concept("c2").status == KEPT else None
    # c2: 1000 is +11%, 1100 +10%, 1210 +10% -> stops on rounds used (3 of 3), budget 1 left
    assert run.concept("c2").status == STOPPED and run.budget_left == 1
    v = run.record_round("c3", att(1000))  # +25% but it's the last round in the run
    assert v["verdict"].startswith("stop: run budget used") and run.phase == FINISHED
    assert run.budget_left == 0
    with pytest.raises(RunError, match="finished"):
        run.check_can_tune("c3")
    c, a = run.best()
    assert (c.id, a.score) == ("c2", 1210)  # the collapsed concept's first pass (1000) doesn't win


def test_a_broken_round_then_a_good_one_resets_the_streak():
    run = run_with(1000)
    close(run)
    v = run.record_round("c1", att(0, broken="no damage"))
    assert v["verdict"].startswith("keep going: this round broke") and run.concept("c1").best.score == 1000
    run.record_round("c1", att(1200))
    assert run.concept("c1").broken_streak == 0 and run.concept("c1").status == KEPT


def test_no_promotion_without_budget_and_collapsed_builds_still_count():
    run = run_with(1000, 900, 800)
    close(run)
    run.record_round("c1", att(1500))  # +50%
    run.record_round("c2", att(1000))  # +11%
    run.record_round("c2", att(1150))  # +15%
    run.record_round("c1", att(0, broken="x"))
    run.record_round("c2", att(1300))  # c2 stops: rounds used
    v = run.record_round("c1", att(0, broken="x"))  # collapses on the last budget round
    assert run.budget_left == 0 and "promoted" not in v and run.concept("c3").status == RESERVE
    assert run.phase == FINISHED
    c, a = run.best()
    assert (c.id, a.score) == ("c1", 1500)  # collapsing later doesn't erase a good earlier build


def test_ai_drop_promotes_a_reserve_and_excludes_the_concept():
    run = run_with(1000, 900, 800)
    close(run)
    run.record_round("c1", att(5000))
    out = run.drop_concept("c1", "relies on a PoB bug")
    assert run.concept("c1").status == DROPPED and "c3" in out["promoted"]
    c, a = run.best()
    assert c.id == "c2" and a.score == 900
    with pytest.raises(RunError, match="already dropped"):
        run.drop_concept("c1", "again")
    with pytest.raises(RunError, match="no concept"):
        run.drop_concept("c9", "x")


def test_reserve_can_be_dropped_without_promotion():
    run = run_with(1000, 900, 800)
    close(run)
    out = run.drop_concept("c3", "duplicate idea")
    assert "promoted" not in out and run.concept("c3").status == DROPPED


def test_standings_show_every_round():
    run = run_with(1000, 400)
    close(run)
    run.record_round("c1", att(1100, proposal="swap support"))
    rows = {r["concept_id"]: r for r in run.standings()}
    assert [r["score"] for r in rows["c1"]["rounds"]] == [1000, 1100]
    assert rows["c2"]["status"] == DROPPED and "under half" in rows["c2"]["reason"]


# --- persistence ------------------------------------------------------------


def test_store_round_trip_and_ids(tmp_path):
    store = RunStore(tmp_path)
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(1200, build={"name": "x"}, changes=["a"], conditions=[{"key": "k"}]))
    store.save(run)
    again = store.load(run.id)
    assert again.to_json() == run.to_json()
    assert again.concept("c1").best.score == 1200 and again.phase == TUNING
    for bad in ("../x", "run-1", "", 5, run.id + "\n"):
        with pytest.raises(RunError):
            store.load(bad)
    with pytest.raises(RunError, match="no run"):
        store.load("run-20260101t000000z-abcdef")
    (store.dir / "run-20260101t000000z-abcdef.json").write_text("[1]")
    with pytest.raises(RunError, match="can't be read"):
        store.load("run-20260101t000000z-abcdef")
    assert not list(store.dir.glob(".saving-*"))


def test_nan_is_refused_on_save(tmp_path):
    run = run_with(1000)
    run.concepts[0].attempts[0].stats["life"] = float("nan")
    with pytest.raises(ValueError):
        RunStore(tmp_path).save(run)


def test_cleanup_removes_runs_older_than_a_week(tmp_path):
    store = RunStore(tmp_path)
    old, new = run_with(1), run_with(2)
    store.save(old)
    store.save(new)
    week_ago = time.time() - 8 * 86400
    os.utime(store.dir / f"{old.id}.json", (week_ago, week_ago))
    (store.dir / "notes.json").write_text("{}")
    assert store.cleanup() == 1
    assert {p.name for p in store.dir.iterdir()} == {f"{new.id}.json", "notes.json"}
    store.load(new.id)


def test_run_ids_are_unique_and_valid():
    when = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ids = {Run.new({}, now=when).id for _ in range(50)}
    assert len(ids) == 50 and all(tuning._RUN_ID.fullmatch(i) for i in ids)


def test_a_broken_third_round_does_not_give_a_fourth():
    run = run_with(100, 90)
    close(run)
    run.record_round("c1", att(120))
    run.record_round("c1", att(150))
    v = run.record_round("c1", att(0, broken="no damage"))
    assert v["verdict"].startswith("stop: rounds used") and run.concept("c1").status == STOPPED
    with pytest.raises(RunError, match="not being tuned"):
        run.check_can_tune("c1")
    assert run.concept("c1").best.score == 150 and run.concept("c1").rounds_used == 3


def test_a_stopped_concept_can_still_be_dropped_after_the_run():
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(1010))
    run.record_round("c1", att(1015))
    run.record_round("c2", att(905))
    assert run.phase == FINISHED and run.best()[0].id == "c1"
    out = run.drop_concept("c1", "found a flaw")
    assert "promoted" not in out and run.best()[0].id == "c2"


@pytest.mark.parametrize("edit", [
    lambda d: d.update(budget_left=6),
    lambda d: d["concepts"][0].update(rounds_used=0),
    lambda d: d["concepts"][0].update(status="kept") or d.update(phase="first_pass"),
    lambda d: d.update(phase="done"),
    lambda d: d.update(budget_left="6"),
    lambda d: d["concepts"][0]["attempts"][0].update(score=-5),
    lambda d: d["concepts"][1].update(id="c9"),
    lambda d: d.update(calls=1),
    lambda d: d["concepts"][0].update(attempts="x"),
    lambda d: d["concepts"][1]["attempts"][0].update(score=float("inf")),
    lambda d: d.update(phase="finished"),
    lambda d: d["concepts"][1].update(alternative=True),  # a kept concept can't be an alternative
    lambda d: d["concepts"][0].update(alternative="yes"),
    lambda d: d["concepts"][0].update(baseline=True),  # a tuned concept can't be the baseline
    lambda d: d["concepts"][1].update(status="baseline"),
])
def test_edited_run_files_are_refused(tmp_path, edit):
    store = RunStore(tmp_path)
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(1200))
    store.save(run)
    path = store.dir / f"{run.id}.json"
    data = json.loads(path.read_text())
    edit(data)
    path.write_text(json.dumps(data))
    with pytest.raises(RunError):
        store.load(run.id)


# --- alternatives (the requested skill only clears) ----------------------------


ALT = {"boss": "Arc", "clear": "Spark"}


def test_alternatives_are_never_the_answer_or_tuned(tmp_path):
    run = Run.new({"class": "Sorceress", "skill": "Spark", "skill_role": "boss"})
    run.add_concept("A", "i", SKILLS, att(1000))
    run.add_concept("Arc boss", "i", ALT, att(3000), alternative=True)
    run.add_concept("Weak alt", "i", ALT, att(100), alternative=True)  # not dropped by the 50% rule
    with pytest.raises(RunError, match="at most 2"):
        run.add_concept("third", "i", ALT, att(10), alternative=True)
    close(run)
    assert [c.status for c in run.concepts] == [KEPT, tuning.ALTERNATIVE, tuning.ALTERNATIVE]
    assert run.best()[0].name == "A"
    with pytest.raises(RunError, match="not being tuned"):
        run.record_round("c2", att(4000))
    offers = run.alternatives()
    assert [(o["concept"], o["offered"], o["vs_result"]) for o in offers] == [("Arc boss", True, "3x"),
                                                                             ("Weak alt", False, "0.1x")]
    run.drop_concept("c2", "relies on a PoB bug")
    assert [o["concept"] for o in run.alternatives()] == ["Weak alt"]
    store = RunStore(tmp_path)
    store.save(run)
    assert store.load(run.id).to_json() == run.to_json()


def test_run_files_from_before_alternatives_still_load(tmp_path):
    store = RunStore(tmp_path)
    run = run_with(1000, 900)
    close(run)
    store.save(run)
    path = store.dir / f"{run.id}.json"
    data = json.loads(path.read_text())
    for c in data["concepts"]:
        del c["alternative"]
    path.write_text(json.dumps(data))
    assert store.load(run.id).to_json() == run.to_json()


# --- refine-meta: the original build as the baseline ----------------------------------------


def test_the_baseline_is_scored_once_takes_no_kept_slot_and_can_be_the_answer(tmp_path):
    run = Run.new({"class": "Sorceress", "mode": "refine-meta"})
    v = run.add_concept("Original", "the popular build", SKILLS, att(1000), baseline=True)
    assert v["verdict"].startswith("scored as the original")
    with pytest.raises(RunError, match="already has its original"):
        run.add_concept("Original again", "i", SKILLS, att(1000), baseline=True)
    with pytest.raises(RunError, match="at least one variation"):
        close(run)
    run.add_concept("Var A", "i", SKILLS, att(990))
    run.add_concept("Var B", "i", SKILLS, att(950))
    run.add_concept("Var C", "i", SKILLS, att(400))  # under half of the original: dropped
    close(run)
    assert [c.status for c in run.concepts] == [tuning.BASELINE, KEPT, KEPT, DROPPED]
    with pytest.raises(RunError, match="not being tuned"):
        run.check_can_tune("c1")
    assert run.best()[0].id == "c1"  # no variation beat it yet
    run.record_round("c2", att(1200))
    assert run.best()[0].id == "c2" and run.baseline().first_score == 1000
    assert run.standings()[0]["baseline"] is True
    store = RunStore(tmp_path)
    store.save(run)
    assert store.load(run.id).baseline().id == "c1"


# --- setup mistakes are free; thin runs ---------------------------------------


def test_refused_rounds_are_free_and_the_third_in_a_row_stops_the_concept():
    run = run_with(1000, 900, 800)
    close(run)
    out = run.refuse_round("c1", "uses 147 points, has 114: remove 33")
    assert out["tries_left"] == 2 and run.budget_left == 6 and run.concept("c1").rounds_used == 0
    run.record_round("c1", att(1100))  # a usable round resets the count
    assert run.tries == {} and run.budget_left == 5
    for left in (2, 1):
        assert run.refuse_round("c1", "x")["tries_left"] == left
    out = run.refuse_round("c1", "still x")
    c1 = run.concept("c1")
    assert c1.status == COLLAPSED and "3 tries in a row" in out["verdict"] and "no round was charged" in out["verdict"]
    assert run.budget_left == 5 and c1.rounds_used == 1 and "c3" in out["promoted"]
    assert [e["round"] for e in c1.setup_errors] == [1, 2, 2, 2]
    assert run.best()[1].score == 1100  # its best still counts


def test_an_untuned_leader_gets_the_unused_rounds_once():
    run = run_with(1000, 900)
    close(run)
    for _ in range(3):
        run.refuse_round("c1", "over budget")
    assert run.concept("c1").status == COLLAPSED and run.concept("c1").rounds_used == 0
    v = run.record_round("c2", att(920))  # +2%: c2 stops; c1 leads untuned with 5 rounds left
    c1 = run.concept("c1")
    assert c1.status == KEPT and c1.reopened and "gets 3 of the run's unused rounds" in c1.reason
    assert run.phase == TUNING
    assert "c1" in v["next"]
    for _ in range(3):
        out = run.refuse_round("c1", "over budget")
    assert c1.status == COLLAPSED and run.phase == FINISHED and out["phase"] == FINISHED  # only once


def test_a_tuned_leader_is_not_reopened():
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(1020))  # +2%: one more try (it leads)
    run.record_round("c1", att(1025))  # flat again: stops, but it was tuned
    run.record_round("c2", att(910))
    assert run.phase == FINISHED and not run.concept("c1").reopened


def test_a_thin_first_pass_is_offered_a_top_up_once():
    run = run_with(1000, "unknown gem")
    out = run.close_first_pass()
    assert out["closed"] is False and out["working_concepts"] == 1 and "Add up to 3 more" in out["next"]
    assert run.phase == FIRST_PASS
    run.close_first_pass()
    assert run.phase == TUNING and run.thin
    full = run_with(1000, 900, 800)
    assert full.close_first_pass()["phase"] == TUNING and not full.thin
    five = run_with(1000, 900, "x", "y", "z")  # no slots left: no offer, but thin
    assert five.close_first_pass()["phase"] == TUNING and five.thin


def test_refused_new_concepts_count_per_concept():
    run = Run.new({"class": "Sorceress"})
    assert run.refuse_new("A", "no weapon") == 2 and run.refuse_new(" a ", "no weapon") == 1
    assert run.refuse_new("A", "no weapon") == 0  # the last free try: the caller records it
    v = run.add_concept("A", "idea", SKILLS, att(0, broken="no weapon"))
    assert v["verdict"].startswith("dropped: setup error, still after 3 tries")
    assert [e["reason"] for e in run.concept("c1").setup_errors] == ["no weapon", "no weapon"] and run.tries == {}
    # another concept starts afresh, and a refused try of an abandoned one isn't carried over
    run.refuse_new("B", "x")
    assert run.refuse_new("C", "y") == 2
    run.add_concept("C", "idea", SKILLS, att(500))
    assert run.concept("c2").setup_errors == [{"round": 0, "reason": "y"}] and run.pending_errors == []
    run.refuse_new("D", "z")
    run.add_concept("E", "idea", SKILLS, att(400))
    assert run.concept("c3").setup_errors == [] and run.tries == {}


def test_no_working_concept_is_offered_a_top_up_and_the_original_counts():
    run = run_with("x")
    out = run.close_first_pass()
    assert out["closed"] is False and out["next"].startswith("No concept produced a playable build")
    refine = Run.new({"class": "Sorceress", "mode": "refine-meta"})
    refine.add_concept("original", "i", SKILLS, att(1000), baseline=True)
    refine.add_concept("v1", "i", SKILLS, att(900))
    refine.add_concept("v2", "i", SKILLS, att(950))
    assert refine.close_first_pass()["phase"] == TUNING and not refine.thin and refine.working_concepts == 3


def test_an_ai_drop_can_hand_the_rounds_to_an_untuned_leader():
    run = run_with(1000, 900)
    close(run)
    for _ in range(3):
        run.refuse_round("c1", "over budget")
    run.drop_concept("c2", "relies on a PoB bug")
    assert run.concept("c1").status == KEPT and run.concept("c1").reopened


def test_runs_saved_before_free_tries_still_load():
    run = run_with(1000, 900, 800)
    data = run.to_json()
    for key in ("tries", "pending_errors", "top_up_offered", "thin", "working_concepts"):
        data.pop(key)
    for c in data["concepts"]:
        c.pop("setup_errors"), c.pop("reopened")
    saved_version = data.pop("score_version")
    assert run.score_version == tuning.SCORE_VERSION and saved_version == tuning.SCORE_VERSION
    again = Run.from_json(json.loads(json.dumps(data)))
    assert again.tries == {} and not again.thin and again.concept("c1").setup_errors == []
    assert again.score_version == 1  # saved before per-second scoring: its numbers may be per use
    data["tries"] = {"add:a": "2"}
    with pytest.raises(RunError, match="try counters"):
        Run.from_json(data)
    data["tries"], data["score_version"] = {}, "2"
    with pytest.raises(RunError):
        Run.from_json(data)


def test_each_build_keeps_the_version_that_scored_it():
    run = run_with(1000, 900, 800)
    for c in run.concepts:
        assert c.attempts[0].engine_version == tuning.__version__
        c.attempts[0].engine_version = "0.1.0"  # started before an update
    run.close_first_pass()
    run.record_round("c1", att(1100))
    again = Run.from_json(json.loads(json.dumps(run.to_json())))
    assert [a.engine_version for a in again.concept("c1").attempts] == ["0.1.0", tuning.__version__]
    assert again.concept("c2").attempts[0].engine_version == "0.1.0"  # another concept's round doesn't change it
    data = run.to_json()
    data["concepts"][0]["attempts"][0].pop("engine_version")
    assert Run.from_json(data).concept("c1").attempts[0].engine_version == ""  # saved before it was kept


def test_a_leader_that_loses_its_round_gets_one_more_try():
    # An Eviscerate build: its only round (a crit version) came out 3.7% lower, and it stopped with rounds unused
    run = run_with(1000, 900)
    close(run)
    v = run.record_round("c1", att(963))
    assert v["verdict"].startswith("keep going") and "change direction" in v["verdict"]
    assert run.concept("c1").status == KEPT and run.concept("c1").best.score == 1000
    v = run.record_round("c1", att(1100))  # the other direction paid off: the count starts again
    assert v["verdict"].startswith("keep going (+10.0%") and run.concept("c1").flat_streak == 0
    # a concept that doesn't lead stops at its first round without a real gain
    v = run.record_round("c2", att(890))
    assert v["verdict"].startswith("stop: gain under 5%") and "one more try" not in v["verdict"]


def test_the_extra_try_stays_within_the_concepts_rounds():
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(1100))
    run.record_round("c1", att(1200))
    v = run.record_round("c1", att(1190))  # its third round: no extra try past the limit
    assert v["verdict"].startswith("stop") and run.concept("c1").status == STOPPED


def test_extra_try_wording_and_limits():
    run = run_with(1000, 900)
    close(run)
    v = run.record_round("c1", att(1030))  # +3%: a small gain is the new best, not "unchanged"
    assert v["verdict"].startswith("keep going: gain under 5%") and "unchanged" not in v["verdict"]
    assert v["best_so_far"] == 1030
    v = run.record_round("c1", att(1040))
    assert v["verdict"].startswith("stop") and "(2 rounds in a row without a real gain)" in v["verdict"]


def test_no_extra_try_when_the_run_has_no_rounds_left():
    run = run_with(1000, 900)
    close(run)
    run.budget_left = 1
    v = run.record_round("c1", att(963))
    assert "one more try" not in v["verdict"] and run.phase == FINISHED


def test_third_round_says_its_rounds_are_used():
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(1100))
    run.record_round("c1", att(1200))
    v = run.record_round("c1", att(1190))
    assert v["verdict"].endswith("its 3 rounds are used") and "1 rounds" not in v["verdict"]


def test_a_broken_round_counts_as_a_round_without_a_gain():
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(0, broken="unknown gem"))
    v = run.record_round("c1", att(990))  # broken then flat: two rounds in a row without a gain
    assert v["verdict"].startswith("stop") and run.concept("c1").status == STOPPED


def test_the_original_doesnt_block_the_best_variations_extra_try():
    run = Run.new({"class": "Sorceress", "mode": "refine-meta"})
    run.add_concept("original", "idea", SKILLS, att(2000), baseline=True)
    run.add_concept("v1", "idea", SKILLS, att(1500))
    run.add_concept("v2", "idea", SKILLS, att(1400))
    close(run)
    assert run.leader().id == "c2"
    v = run.record_round("c2", att(1480))
    assert "one more try" in v["verdict"]


def test_damaged_round_counts_are_refused(tmp_path):
    store = RunStore(tmp_path)
    run = run_with(1000, 900)
    close(run)
    run.record_round("c1", att(963))
    store.save(run)
    path = store.dir / f"{run.id}.json"
    data = json.loads(path.read_text())
    data["concepts"][0]["flat_streak"] = "1"
    path.write_text(json.dumps(data))
    with pytest.raises(RunError, match="round counts"):
        store.load(run.id)
    del data["concepts"][0]["flat_streak"]  # files from before this field load as 0
    path.write_text(json.dumps(data))
    assert store.load(run.id).concept("c1").flat_streak == 0


def test_a_likely_understated_concept_goes_to_reserve_not_dropped():
    # A test run: a Worldcutter concept at 38% was cut, though PoB left out part of its own damage
    understated = {"gem": "Ground Slam", "lines": ["50% more Damage per Aftershock"]}
    run = Run.new({"class": "Duelist"})
    run.add_concept("leader", "idea", {"boss": "Perforate", "clear": None}, att(1000))
    run.add_concept("second", "idea", {"boss": "Perforate", "clear": None}, att(900))
    run.add_concept("low", "idea", {"boss": "Ground Slam", "clear": None}, att(380, main_not_modelled=understated))
    run.add_concept("weak", "idea", {"boss": "Spark", "clear": None}, att(300))
    run.add_concept("same", "idea", {"boss": "Perforate", "clear": None}, att(350, main_not_modelled={
        "gem": "Perforate", "lines": ["50% more Damage per stage"]}))
    close(run)
    status = {c.name: c.status for c in run.concepts}
    assert status == {"leader": KEPT, "second": KEPT, "low": RESERVE, "weak": DROPPED, "same": DROPPED}
    low = next(c for c in run.concepts if c.name == "low")
    assert "likely understated" in low.reason and "38%" in low.reason
    # (the leader's own skill leaves the same out: half of it is a fair bar, so "same" is dropped)
    # an unverified number isn't understated, and a line that lowers damage doesn't count
    assert tuning.understated_lines(att(1, main_not_modelled=understated, unverified="x")) == []
    assert tuning.understated_lines(att(1, main_not_modelled={"lines": ["50% less Damage"]})) == []


# --- builds whose mana may not sustain ----------------------------------------------------------------------


def over(strongest, paid):
    """The most damaging version, first because paying for its mana costs more than the limit."""
    return att(strongest, unverified=tuning.CANT_SUSTAIN + ": its main skill costs 500 mana a second",
               sustain_fix={"over_limit": True, "damage_before": strongest, "damage_after": paid})


def _run_of(*attempts):
    run = Run.new({"class": "Sorceress"})
    for i, a in enumerate(attempts):
        run.add_concept(f"concept {i + 1}", "idea", SKILLS, a)
    return run


def test_a_build_over_the_mana_limit_is_ranked_by_the_version_that_pays():
    run = _run_of(over(10_000, 6000), att(3000), att(5900))
    assert run.best()[0].id == "c1"
    run = _run_of(over(10_000, 6000), att(6100))
    assert run.best()[0].id == "c2"  # never beaten by a number whose mana may not last
    assert [c.id for c, _ in run.unverified_rivals()] == ["c1"]


def test_only_a_fully_counted_paying_version_ranks_a_build():
    # the version that pays is unverified for another reason: it's no better than any unverified number
    odd = over(10_000, 6000)
    odd.sustain_fix["other_unverified"] = "its charges aren't counted"
    assert tuning.by_mana(odd) == (None, 10_000) and _run_of(odd, att(3000)).best()[0].id == "c2"
    # the strongest version is, but the one that pays is fully counted
    odd = over(10_000, 6000)
    odd.unverified += "; also, its charges aren't counted"
    assert tuning.by_mana(odd) == (6000, None) and _run_of(odd, att(3000)).best()[0].id == "c1"
    assert tuning.by_mana(att(5, unverified="its charges aren't counted")) == (None, None)


def test_a_mana_fix_that_gained_damage_is_the_most_damaging_version():
    assert tuning.by_mana(att(2100, sustain_fix={"damage_before": 2000, "damage_after": 2100})) == (2100, 2100)


def test_a_share_with_mana_paid_for_says_so():
    a, b = over(12_000, 3000), over(10_000, 6000)
    assert tuning.ratio(a, b) == 0.5 and tuning.ratio_note(a, b) == " with the mana of both paid for"
    assert tuning.ratio_note(att(5), att(6)) == ""


def test_the_first_pass_drops_by_the_paid_number_but_keeps_a_strong_build_in_reserve():
    run = _run_of(over(10_000, 1000), att(3000), att(2900), over(1400, 900))
    close(run)
    by_id = {c.id: c for c in run.concepts}
    assert by_id["c1"].status == RESERVE and "10,000, but 1,000 with its mana paid for" in by_id["c1"].reason
    assert by_id["c4"].status == DROPPED and "900 is under half" in by_id["c4"].reason


def test_a_round_whose_paid_version_is_better_is_progress():
    run = _run_of(att(800), att(700), att(600))
    close(run)
    out = run.record_round("c1", over(2000, 1300))
    assert out["gain"] == pytest.approx(1300 / 800 - 1) and out["verdict"].startswith("keep going")
    assert run.concepts[0].best.score == 2000
    out = run.record_round("c1", over(9000, 1200))  # more damage, but less once its mana is paid for
    assert out["gain"] < 0 and run.concepts[0].best.score == 2000
