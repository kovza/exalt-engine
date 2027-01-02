"""The tuning-run tools end to end through an MCP client, with a fake optimizer (no PoB needed).

The fake reads the score a build should get from its `why` field, so each test controls the numbers.
"""

import asyncio
import dataclasses
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from exalt_engine import metagame, pobcode, server, tuning
from exalt_engine.build_format import CandidateBuild

BASE = {
    "class": "Sorceress",
    "ascendancy": "Stormweaver",
    "main_skill": {"name": "Spark"},
    "other_skills": [{"gems": ["Frost Bomb"]}],
}
CALLS = []
REAL_OPTIMIZED = server._optimized  # the autouse fixture replaces it
REAL_BENCHMARK = server._benchmark  # and this
REAL_KNOWN_NODES = server._known_nodes  # this one too: imports keep every node unless a test asks for the real list


def build(name, score, **kw):
    return {**BASE, "name": name, "why": str(score), **kw}


async def fake_optimized(b: CandidateBuild, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True,
                         own_code=None, totems=None):
    CALLS.append({"label": label, "constraints": constraints, "name": b.name, "locked_mods": locked_mods,
                  "own_code": own_code})
    if b.why == "crash":
        raise ToolError("PoB exploded")
    score = float(b.why)
    life = 1000.0
    if constraints:
        score, life = score * 0.8, 3000.0
    stats = {"combined_dps": score, "life": life, "energy_shield": 0, "fire_res": 75 if constraints else 20,
             "chaos_res": -20}
    choices = ({"choices": ["Defensive Styles: Bait and Switch"],
                "choice_passives": ["Formative Years has Path of Building's first option, Blackguard Training, as no "
                                    "option was asked for (ask for one as 'Formative Years: <option>')"]}
               if b.name == "Bait" else {})
    return {
        "build": b, "summary": {"stats": stats, "warnings": [], "pob_warnings": [], **choices}, "score": score,
        "pob_code": f"code-{b.name}", "changes": [f"tuned {b.name}"],
        "runners_up": [{"score": score * 0.9, "differs_from_best": ["other support"], "stats": {}}],
        "conditions": [{"key": "conditionEnemyShocked", "label": "Is the enemy Shocked?", "value": True,
                        "used": True, "sources": [], "source_check": "none"}],
        "constraint_report": {"fire_resistance": {"value": 75, "target": 75, "met": True},
                              "life": {"value": 3000, "target": (constraints or {}).get("min_life") or 0,
                                       "met": 3000 >= ((constraints or {}).get("min_life") or 0)}}
        if constraints else None,
        "constraints_met": True if constraints else None,
        "search": {"evaluations": 10, "seconds": 0.1, "stopped_early": False},
    }


def fake_plain_result(b: CandidateBuild) -> dict:
    """What the driver returns for the build as written. A `why` of "over:147:114" is a passive tree over
    its budget ("over:81:114" a thin one), "noweapon" a main skill without its weapon, "unreachable" a passive no
    path leads to, "unequipped" a second weapon left out; anything else is playable."""
    used, available, readout = 110, 113, {}
    if b.why.startswith("over:"):
        used, available = (int(x) for x in b.why.split(":")[1:3])
    if b.why == "noweapon":
        readout = {"mainSkillDisabled": "Main Hand weapon is not usable with this skill",
                   "mainSkillWeapons": ["Two Hand Sword"], "mainHand": "None"}
    warnings = (["passive 'The Storm Lord' cannot be reached from this ascendancy's start (no path of passives "
                 "leads to it)", "unknown gem 'Nope'"] if b.why == "unreachable" else [])
    if b.why == "unequipped":
        warnings = ["item 'Exalt Engine Target, Greatsword' cannot go in slot 'Weapon 2'",
                    "item 'Exalt Engine Target, Greatsword' is not equipped (slot taken or not valid)"]
    return {"level": b.level, "mainSkill": b.main_skill.name, "stats": {}, "passivePointsUsed": used,
            "passivePointsAvailable": available, "ascendancyPointsUsed": 4, "playability": readout,
            "warnings": warnings}


async def fake_plain_summary(b: CandidateBuild, goal_key=None):
    return server._summarise(fake_plain_result(b))


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("EXALT_VIEWER_URL", raising=False)
    monkeypatch.setattr(server, "_optimized", fake_optimized)
    monkeypatch.setattr(server, "_plain_summary", fake_plain_summary)
    # no meta snapshot unless a test asks for the sample one
    monkeypatch.setattr(server, "_meta_availability",
                        lambda: metagame.Availability(None, "no meta snapshot", "missing"))
    monkeypatch.setattr(server, "_benchmark", lambda: None)
    monkeypatch.setattr(server, "_known_nodes", lambda: None)
    CALLS.clear()


def call(name, args, error=False):
    async def go():
        async with Client(server.mcp) as client:
            return await client.call_tool(name, args)

    result = anyio.run(go)
    if error:
        assert result.is_error, result.content[0].text
        return result.content[0].text
    assert not result.is_error, result.content[0].text
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


def close_pass(args, error=False):
    """close_first_pass, going on past a top-up offer (fewer than 3 working concepts)."""
    out = call("close_first_pass", args, error)
    if not error and out.get("closed") is False:
        out = call("close_first_pass", args)
    return out


def code_of(out):
    """The PoB code behind a result's build_id (results carry an id and a link, never the code)."""
    assert "pob_code" not in out and out["viewer_url"].endswith("/b/" + out["build_id"])
    return call("get_pob_code", {"build_id": out["build_id"]})["pob_code"]


def run_best(run_id):
    return call("tuning_report", {"run_id": run_id})["result"]["build"]


def start(**kw):
    return call("start_tuning_run", {"class_name": "sorceress", "ascendancy": "stormweaver", **kw})["run_id"]


def test_full_run():
    run_id = start(notes="spark that breaks bosses")
    scores = {"A": 1000, "B": 900, "C": 400, "D": 800}
    for name, score in scores.items():
        v = call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
        assert v["verdict"].startswith("scored") and v["conditions_flagged"][0]["key"] == "conditionEnemyShocked"
    closed = close_pass({"run_id": run_id})
    status = {r["name"]: r["status"] for r in closed["standings"]}
    assert status == {"A": "kept", "B": "kept", "C": "dropped", "D": "reserve"}

    v = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1200), "what_changed": "x"})
    assert v["verdict"].startswith("keep going") and v["best_build"]["why"] == "1200"
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1000), "what_changed": "w"})
    # the worse round didn't win, and the leader gets one more try in another direction
    assert v["verdict"].startswith("keep going") and "one more try" in v["verdict"] and run_best(run_id)["why"] == "1200"
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1100), "what_changed": "v"})
    assert v["verdict"].startswith("stop") and "2 rounds in a row" in v["verdict"]
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1100), "what_changed": "y"},
               error=True)
    assert "not being tuned" in err
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c2", "build": build("B", 920), "what_changed": "z"})
    assert v["verdict"].startswith("stop") and v["phase"] == "finished"

    report = call("tuning_report", {"run_id": run_id})
    result = report["result"]
    assert result["concept"] == "A" and result["score"] == 1200 and result["round"] == 1
    assert "score_note" not in report
    assert result["viewer_url"].endswith("/b/" + result["build_id"]) and "pob_code" not in result
    assert call("get_pob_code", {"build_id": result["build_id"]})["pob_code"] == "code-A"
    assert [r["concept"] for r in report["runners_up"]] == ["B", "D"]  # C was dropped
    assert report["calls_used"] == 8 and report["rounds_left"] == 2
    assert all(r["name"].startswith("Spark: ") for r in report["concepts"])  # the card's rows say the skill first
    rows = {r["name"].removeprefix("Spark: "): r for r in report["concepts"]}
    assert [r["score"] for r in rows["A"]["rounds"]] == [1000, 1200, 1000, 1100]
    assert "under half" in rows["C"]["reason"]
    assert "note" not in report


def test_rules_are_enforced_before_any_optimizing():
    run_id = start()
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1), "what_changed": "x"},
               error=True)
    assert "close the first pass" in err
    err = call("add_concept", {"run_id": run_id, "name": "W", "idea": "i",
                               "build": {**build("W", 5), "class": "Warrior", "ascendancy": "Titan"}}, error=True)
    assert "for a Sorceress" in err
    err = call("add_concept", {"run_id": run_id, "name": "X", "idea": "i", "build": build("X", 5),
                               "clear_skill": "Fireball"}, error=True)
    assert "clear_skill" in err
    assert CALLS == []  # nothing was optimized for refused requests
    assert "unknown run id" in close_pass({"run_id": "../../x"}, error=True)
    assert "unknown class" in call("start_tuning_run", {"class_name": "Necromancer"}, error=True)
    assert "not a Sorceress ascendancy" in call(
        "start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Titan"}, error=True)


def test_skill_request_and_clear_skill():
    run_id = start(skill="Frost Bomb")
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 5)}, error=True)
    assert "built around Frost Bomb" in err
    v = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 5),
                             "clear_skill": "frost bomb"})
    report = call("tuning_report", {"run_id": run_id})
    assert report["concepts"][0]["skills"] == {"boss": "Spark", "clear": "frost bomb"}
    assert report["concepts"][0]["alternative"] is True and v["verdict"].startswith("scored as an alternative")
    # an alternative alone can't close the first pass: the requested skill must be scored somewhere
    assert "add at least one that scores it" in close_pass({"run_id": run_id}, error=True)


def _alt(name, score, boss="Arc", clear="Spark"):
    return build(name, score, main_skill={"name": boss}, other_skills=[{"gems": [clear]}])


def test_the_requested_skill_is_scored_and_alternatives_are_offered():
    run_id = start(skill="Spark")
    rules = call("tuning_report", {"run_id": run_id})["request"]
    assert rules["skill_role"] == "boss"
    for name, b, clear in (("A", build("A", 1000), None), ("B", build("B", 900), None),
                           ("Arc boss", _alt("Arc boss", 2000), "Spark"),
                           ("Comet boss", _alt("Comet boss", 1100, boss="Comet"), "Spark")):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": b, "clear_skill": clear})
    err = call("add_concept", {"run_id": run_id, "name": "E", "idea": "i", "build": _alt("E", 5000, boss="Ball Lightning"),
                               "clear_skill": "Spark"}, error=True)
    assert "at most 2" in err
    closed = close_pass({"run_id": run_id})
    status = {r["name"]: r["status"] for r in closed["standings"]}
    assert status == {"A": "kept", "B": "kept", "Arc boss": "alternative", "Comet boss": "alternative"}
    assert "not being tuned" in call("tune_concept", {"run_id": run_id, "concept_id": "c3", "build": _alt("x", 3000),
                                                      "what_changed": "x"}, error=True)
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["concept"] == "A"  # the alternative scores more but isn't the answer
    assert [r["concept"] for r in report["runners_up"]] == ["B"]
    arc, comet = report["alternatives"]
    assert arc["offered"] and arc["offer"] == "Spark for clearing with Arc for bosses: 2x the boss damage of the best Spark build"
    assert not comet["offered"] and "under 1.25x" in comet["note"] and "offer_note" in report
    assert "build_id" in arc and "viewer_url" in arc and "build_id" not in comet and "pob_code" not in arc
    picked = call("tuning_report", {"run_id": run_id, "concept_id": "c3"})["result"]
    assert picked["concept"] == "Arc boss" and picked["alternative"] is True
    surv = call("make_survivable", {"run_id": run_id, "concept_id": "c3"})
    assert surv["from_concept"] == "c3" and surv["glass_cannon"]["score"] == 2000


def test_offer_threshold_is_not_rounded_away():
    run_id = start(skill="  spark ")
    assert call("tuning_report", {"run_id": run_id})["request"]["skill"] == "Spark"
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    call("add_concept", {"run_id": run_id, "name": "Alt", "idea": "i", "build": _alt("Alt", 1250),
                         "clear_skill": "SPARK"})
    close_pass({"run_id": run_id})
    (alt,) = call("tuning_report", {"run_id": run_id})["alternatives"]
    assert alt["offered"] and alt["vs_result"] == "1.25x" and "1.25x the boss damage of the best Spark build" in alt["offer"]


def test_alternatives_are_offered_when_no_build_with_the_skill_works():
    run_id = start(skill="Spark")
    for _ in range(2):  # setup mistakes are free twice
        call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 0)}, error=True)
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 0)})
    call("add_concept", {"run_id": run_id, "name": "Arc boss", "idea": "i", "build": _alt("Arc boss", 2000),
                         "clear_skill": "Spark"})
    closed = close_pass({"run_id": run_id})
    assert closed["phase"] == "finished" and "alternatives" in closed["next"]
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"] is None
    (alt,) = report["alternatives"]
    assert alt["offered"] and "no build that scores Spark worked" in alt["offer"]


def test_skill_for_clearing_when_the_user_says_so():
    run_id = start(skill="Spark", skill_role="clear")
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": _alt("A", 1000)}, error=True)
    assert "wants Spark for clearing" in err
    v = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": _alt("A", 1000), "clear_skill": "Spark"})
    assert v["verdict"] == "scored; waiting for the first pass to close"  # a normal concept, not an alternative
    v = call("add_concept", {"run_id": run_id, "name": "B", "idea": "i", "build": build("B", 900)})
    assert v["verdict"].startswith("scored;")  # Spark doing everything is fine too
    closed = close_pass({"run_id": run_id})
    assert [r["status"] for r in closed["standings"]] == ["kept", "kept"]


def test_without_a_skill_any_skills_are_fine():
    run_id = start()
    v = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": _alt("A", 1000), "clear_skill": "Spark"})
    assert v["verdict"].startswith("scored;")
    assert "skill_role" not in call("tuning_report", {"run_id": run_id})["request"]


def test_a_crashing_concept_is_dropped_with_the_reason():
    run_id = start()
    for left in (2, 1):
        err = call("add_concept", {"run_id": run_id, "name": "Bad", "idea": "i", "build": build("Bad", "crash")},
                   error=True)
        assert "PoB exploded" in err and f"({left} tr" in err and "no concept slot was used" in err
    assert call("tuning_report", {"run_id": run_id})["concepts"] == []
    v = call("add_concept", {"run_id": run_id, "name": "Bad", "idea": "i", "build": build("Bad", "crash")})
    assert v["verdict"].startswith("dropped: setup error, still after 3 tries") and "PoB exploded" in v["verdict"]
    assert len(v["standings"][0]["setup_errors"]) == 2
    call("add_concept", {"run_id": run_id, "name": "Good", "idea": "i", "build": build("Good", 100)})
    closed = close_pass({"run_id": run_id})
    assert [r["status"] for r in closed["standings"]] == ["dropped", "kept"]


def test_progress_labels_and_drop_tool():
    run_id = start()
    for name, score in (("A", 1000), ("B", 900), ("C", 800)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    out = call("drop_concept", {"run_id": run_id, "concept_id": "c1", "reason": "uses a PoB bug"})
    assert "c3" in out["promoted"]
    assert [c["label"] for c in CALLS] == ["first pass: A", "first pass: B", "first pass: C"]
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["concept"] == "B"  # the dropped concept can't be the answer
    assert "no working build" in call("tuning_report", {"run_id": run_id, "concept_id": "c9"}, error=True)
    assert call("tuning_report", {"run_id": run_id, "concept_id": "c3"})["result"]["concept"] == "C"


def test_make_survivable_shows_the_trade():
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    close_pass({"run_id": run_id})
    out = call("make_survivable", {"run_id": run_id})
    assert CALLS[-1]["constraints"] == {"cap_elemental_res": True, "min_life": 3000, "min_es": None}
    assert CALLS[-1]["locked_mods"] == {}  # every rare mod may be traded for defense
    assert out["trade"]["summary"] == "-20% DPS, +2,000 life"
    assert out["trade"]["fire_res"] == "20% -> 75%" and "chaos_note" in out
    assert out["glass_cannon"]["score"] == 1000 and code_of(out) == "code-A"
    report = call("tuning_report", {"run_id": run_id})
    assert report["survivable"]["trade"]["dps_change_pct"] == -20.0
    assert "not_reached" not in out
    out = call("make_survivable", {"run_id": run_id, "min_life": 9000})
    assert "life 3,000 of 9,000" in out["not_reached"]
    call("make_survivable", {"run_id": run_id, "min_energy_shield": 5000})
    assert CALLS[-1]["constraints"] == {"cap_elemental_res": True, "min_life": None, "min_es": 5000}


def test_optimize_build_tool():
    out = call("optimize_build", {"build": build("Solo", 500)})
    assert out["score"] == 500 and out["changes"] == ["tuned Solo"] and code_of(out) == "code-Solo"
    assert out["build"]["name"] == "Solo" and len(out["runners_up"]) == 1


def test_runs_are_saved_in_the_data_folder(tmp_path):
    run_id = start()
    assert (tmp_path / "data" / "runs" / f"{run_id}.json").is_file()


def test_rounds_lock_only_the_mods_the_ai_added():
    ring = {"base": "Sapphire Ring", "slot": "Ring 1", "mods": ["+30% to Fire Resistance", "+20 to Intelligence"]}
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000, items=[ring])})
    close_pass({"run_id": run_id})
    assert CALLS[0]["locked_mods"] is None  # first pass: everything the AI wrote is kept
    changed = {**ring, "mods": ["+30% to Fire Resistance", "+25% to Cold Resistance"]}
    call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1200, items=[changed]),
                          "what_changed": "cold res"})
    assert CALLS[-1]["locked_mods"] == {"Ring 1": ["+25% to Cold Resistance"]}
    unslotted = {**changed, "slot": None, "mods": changed["mods"] + ["+10 to Strength"]}
    call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1500, items=[unslotted]),
                          "what_changed": "x"})
    assert CALLS[-1]["locked_mods"] == {"Ring 1": ["+10 to Strength"]}  # matched to Ring 1 by its base


def test_round_locks_give_up_when_a_base_is_ambiguous():
    prev = {"items": [{"base": "Sapphire Ring", "slot": "Ring 1", "mods": []},
                      {"base": "Sapphire Ring", "slot": "Ring 2", "mods": []}]}
    new = CandidateBuild.model_validate(build("A", 1, items=[{"base": "Sapphire Ring", "mods": ["+1 to Strength"]}]))
    assert server._round_locks(prev, new) is None
    assert server._round_locks(None, new) is None


def test_a_round_cannot_swap_in_another_concept():
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    close_pass({"run_id": run_id})
    arc = {**build("B", 9000), "main_skill": {"name": "Arc"}}
    assert "Spark concept" in call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": arc,
                                                    "what_changed": "x"}, error=True)
    lvl = build("A", 9000, level=100)
    assert "level 90" in call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": lvl,
                                               "what_changed": "x"}, error=True)
    asc = build("A", 9000, ascendancy="Chronomancer")
    assert "Stormweaver" in call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": asc,
                                                  "what_changed": "x"}, error=True)
    assert len(CALLS) == 1  # none of these were optimized or counted


def test_a_round_must_keep_the_clear_skill():
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000),
                         "clear_skill": "Frost Bomb"})
    close_pass({"run_id": run_id})
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 2000, other_skills=[]),
                                "what_changed": "x"}, error=True)
    assert "clear_skill" in err


@pytest.mark.parametrize("change,expect", [
    ({"main_skill": {"name": "Spark", "level": 40}}, "level 40"),
    ({"main_skill": {"name": "Spark", "quality": 30}}, "30% quality"),
    ({"other_skills": [{"gems": [{"name": "Frost Bomb", "level": 25}]}]}, "level 25"),
    ({"config": {"enemyIsBoss": "None"}}, "enemyIsBoss"),
    ({"config": {"enemyLevel": 1}}, "enemyLevel"),
])
def test_unrealistic_builds_are_refused_before_optimizing(change, expect):
    run_id = start()
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": {**build("A", 1000), **change}},
               error=True)
    assert "not a realistic build" in err and expect in err and CALLS == []
    assert expect in call("optimize_build", {"build": {**build("A", 1000), **change}}, error=True)


def test_the_goals_own_enemy_setting_is_allowed():
    run_id = start()
    v = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i",
                             "build": {**build("A", 1000), "config": {"enemyIsBoss": "Pinnacle"}}})
    assert v["verdict"].startswith("scored")


def test_engine_failures_record_nothing(monkeypatch):
    async def crash(*a, **k):
        raise server.EngineFailure("Path of Building stopped working (timed out); nothing was recorded")

    run_id = start()
    monkeypatch.setattr(server, "_optimized", crash)
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)}, error=True)
    assert "nothing was recorded" in err
    assert call("tuning_report", {"run_id": run_id})["concepts"] == []


def test_over_allocated_passives_are_broken():
    b = CandidateBuild.model_validate(build("A", 1))
    summary = server._summarise({"level": 90, "passivePointsUsed": 150, "passivePointsAvailable": 113})
    assert "uses 150 points" in server._broken_reason(summary, b, 1000.0) and "remove 37 (36 with" in server._broken_reason(
        summary, b, 1000.0)
    summary = server._summarise({"passivePointsUsed": 10, "passivePointsAvailable": 113, "ascendancyPointsUsed": 12})
    assert "12 ascendancy points" in server._broken_reason(summary, b, 1000.0)
    summary = server._summarise({"passivePointsUsed": 113, "passivePointsAvailable": 113, "ascendancyPointsUsed": 8})
    assert server._broken_reason(summary, b, 1000.0) is None


def test_a_build_on_the_leagues_bonus_point_is_accepted_and_says_so():
    note = server.playability.LEAGUE_POINT_NOTE
    b = CandidateBuild.model_validate(build("A", 1))
    over = server._summarise({"level": 90, "passivePointsUsed": 114, "passivePointsAvailable": 113})
    assert over["playability"]["playable"] and note in over["warnings"] and server._broken_reason(over, b, 1.0) is None
    assert over["passive_points_available"] == 113  # what a new build is designed to stays without it
    assert server._summary_notes(over)["assumptions"] == [note]
    for used in (113, 115):
        other = server._summarise({"level": 90, "passivePointsUsed": used, "passivePointsAvailable": 113})
        assert note not in other["warnings"] and "assumptions" not in server._summary_notes(other)


def test_every_result_of_a_build_on_the_bonus_point_says_so(monkeypatch):
    note = server.playability.LEAGUE_POINT_NOTE

    async def optimized(b, *args, **kw):
        o = await fake_optimized(b, *args, **kw)
        o["summary"]["warnings"] = [note]
        return o

    shared = []
    monkeypatch.setattr(server, "_optimized", optimized)
    monkeypatch.setattr(server, "_attempt_notes", lambda a, *x, _real=server._attempt_notes, **kw: (
        shared.append(_real(a, *x, **kw)) or shared[-1]))
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    close_pass({"run_id": run_id})
    assert note in call("tuning_report", {"run_id": run_id})["result"]["assumptions"]
    assert note in call("make_survivable", {"run_id": run_id})["assumptions"]
    assert shared and all(note in n["assumptions"] for n in shared)  # what the viewer shows


def test_an_over_budget_tree_is_refused_before_scoring():
    run_id = start()
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", "over:147:114")},
               error=True)
    assert "uses 147 points" in err and "has 114: remove 33 (32 with the league's bonus point)" in err
    assert "no concept slot was used" in err
    assert CALLS == []  # never optimized
    assert call("tuning_report", {"run_id": run_id})["concepts"] == []  # no slot used
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    close_pass({"run_id": run_id})
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", "over:128:114"),
                                "what_changed": "more nodes"}, error=True)
    assert "remove 14 (13 with" in err and "251" not in err
    report = call("tuning_report", {"run_id": run_id})
    assert report["rounds_left"] == 6 and report["concepts"][0]["rounds_used"] == 0  # the round wasn't spent


def test_a_passive_that_cannot_be_allocated_is_refused_with_the_reason():
    # A Charged Slash concept was scored without The Storm Lord and friends, which it was built around.
    run_id = start()
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", "unreachable")},
               error=True)
    assert "passives it asks for can't be allocated: passive 'The Storm Lord' cannot be reached" in err
    assert "unknown gem" not in err and "no concept slot was used" in err
    assert CALLS == [] and call("tuning_report", {"run_id": run_id})["concepts"] == []


def test_a_skill_without_its_weapon_is_refused():
    run_id = start()
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", "noweapon")},
               error=True)
    assert "Spark needs Two Hand Sword, and the main hand holds nothing" in err


WAND = {"base": "Withered Wand", "slot": "Weapon 1"}
FOCUS = {"base": "Crystal Focus", "slot": "Weapon 2"}
HELM = {"base": "Hood", "slot": "Helmet"}


def _weapon_run():
    run_id = start()
    for name, score in {"A": 1000, "B": 900, "C": 800}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i",
                             "build": build(name, score, items=[WAND, FOCUS, HELM])})
    close_pass({"run_id": run_id})
    return run_id


def test_a_try_that_drops_the_weapon_is_refused_without_using_a_round():
    run_id = _weapon_run()
    tune = {"run_id": run_id, "concept_id": "c1", "what_changed": "more crit"}
    err = call("tune_concept", {**tune, "build": build("A", 1200, items=[FOCUS, HELM])}, error=True)
    assert "the try has no weapon, but the build it tunes has Withered Wand in Weapon 1" in err
    assert "no round was used" in err and "no_weapon=true" in err
    # the same weapon without its off-hand
    err = call("tune_concept", {**tune, "build": build("A", 1200, items=[WAND, HELM])}, error=True)
    assert "no off-hand, but the build it tunes has Crystal Focus in Weapon 2" in err
    report = call("tuning_report", {"run_id": run_id})
    assert next(r for r in report["concepts"] if r["concept_id"] == "c1")["rounds_used"] == 0
    # another weapon (a two-hander has no off-hand), or leaving it out on purpose, is a round
    v = call("tune_concept", {**tune, "build": build("A", 1100, items=[{"base": "Ashen Staff", "slot": "Weapon 1"}])})
    assert "refused" not in v and v["round"] == 1
    v = call("tune_concept", {**tune, "build": build("A", 1150, items=[HELM]), "no_weapon": True})
    assert "refused" not in v


def test_the_weapon_guard_only_judges_what_it_can_see():
    # the best build had no weapon: nothing to lose
    run_id = start()
    for name, score in {"A": 1000, "B": 900, "C": 800}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score, items=[HELM])})
    close_pass({"run_id": run_id})
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "what_changed": "x",
                              "build": build("A", 1100, items=[HELM])})
    assert "refused" not in v
    # items without a slot: which slot they take isn't known, so it isn't judged (as for filling from the best)
    best = {"items": [WAND, HELM]}
    assert server._lost_weapon(best, CandidateBuild.model_validate(build("A", 1, items=[{"base": "Hood"}]))) is None
    assert server._lost_weapon(best, CandidateBuild.model_validate(build("A", 1, items=[HELM]))).startswith("the try has no weapon")
    assert server._lost_weapon(None, CandidateBuild.model_validate(build("A", 1, items=[HELM]))) is None


def test_three_tries_without_the_weapon_stop_the_concept_like_any_refusal():
    run_id = _weapon_run()
    tune = {"run_id": run_id, "concept_id": "c1", "what_changed": "x", "build": build("A", 1200, items=[HELM])}
    call("tune_concept", tune, error=True)
    call("tune_concept", tune, error=True)
    out = call("tune_concept", tune)
    assert out["tries_left"] == 0 and "Weapon 1" in out["refused"]


def test_an_unplayable_optimized_build_gets_no_damage(monkeypatch):
    async def short_of_mana(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
        o = await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods)
        o["summary"] = server._summarise({"level": 90, "mainSkill": "Spark", "stats": {"CombinedDPS": o["score"], "Life": 1000},
                                          "passivePointsUsed": 60, "passivePointsAvailable": 113,
                                          "playability": {"costShort": [{"pool": "mana", "cost": 495,
                                                                         "available": 449}]}})
        return o

    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    monkeypatch.setattr(server, "_optimized", short_of_mana)
    err = call("add_concept", {"run_id": run_id, "name": "B", "idea": "i", "build": build("B", 165787)}, error=True)
    assert "Spark costs 495 mana per use, but only 449 mana is free to pay it: add 46 mana" in err
    assert "165" not in err  # no damage number for it
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["concept"] == "A" and not report.get("runners_up") and len(report["concepts"]) == 1


def _mana_short(o):
    o["summary"] = server._summarise({"level": 90, "mainSkill": "Spark", "stats": {"CombinedDPS": o["score"]},
                                      "passivePointsUsed": 60, "passivePointsAvailable": 113,
                                      "playability": {"costShort": [{"pool": "mana", "cost": 495, "available": 449}]}})
    return o


def test_an_unplayable_survivable_version_is_not_kept(monkeypatch):
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})

    async def survivable_short(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
        return _mana_short(await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods))

    monkeypatch.setattr(server, "_optimized", survivable_short)
    err = call("make_survivable", {"run_id": run_id}, error=True)
    assert "isn't usable" in err and "costs 495 mana" in err
    assert "survivable" not in call("tuning_report", {"run_id": run_id})


def test_optimize_build_shows_no_damage_for_an_unplayable_result(monkeypatch):
    async def short(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True, **kw):
        return _mana_short(await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods))

    monkeypatch.setattr(server, "_optimized", short)
    out = call("optimize_build", {"build": build("A", 5000)})
    assert out["score"] == 0 and "costs 495 mana" in out["broken"] and "combined_dps" not in out["stats"]
    assert out["runners_up"] == [] and "viewer_url" not in out


def test_none_enemy_value_is_not_treated_as_off():
    flagged = server._flagged_conditions([{"key": "x", "value": "None", "source_check": "none"}])
    assert flagged and flagged[0]["key"] == "x"


def test_a_round_cannot_borrow_another_concepts_build():
    run_id = start(skill="Spark")
    a = build("A", 1000, passives=["Chaos Inoculation"], items=[{"unique": "Adonia's Ego"}])
    b = build("B", 900, passives=["Lightning Rod", "Heavy Snows"], main_skill={"name": "Spark", "supports": ["Arcane Tempo"]})
    c = build("C", 800, passives=["Arcane Surge"])
    for name, bld in (("A", a), ("B", b), ("C", c)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": bld})
    close_pass({"run_id": run_id})
    call("drop_concept", {"run_id": run_id, "concept_id": "c2", "reason": "relies on a PoB bug"})
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": {**b, "why": "5000"},
                                "what_changed": "x"}, error=True)
    assert "closer to c2" in err
    # a genuine change to c1 is fine, even when it adds something c2 also has
    ok = {**a, "passives": ["Chaos Inoculation", "Lightning Rod"], "why": "1100"}
    assert call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": ok,
                                 "what_changed": "add Lightning Rod"})["verdict"].startswith("keep going")


def test_a_round_cannot_add_an_ascendancy_the_first_pass_lacked():
    run_id = call("start_tuning_run", {"class_name": "Sorceress"})["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": {**build("A", 1000), "ascendancy": None}})
    close_pass({"run_id": run_id})
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 2000),
                                "what_changed": "x"}, error=True)
    assert "ascendancy none" in err


def test_enemy_conditions_are_allowed():
    run_id = start()
    v = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i",
                             "build": {**build("A", 1000), "config": {"enemyConditionHitByFireDamage": True}}})
    assert v["verdict"].startswith("scored")


def _two_spark_concepts(a_passives, b_passives):
    run_id = start(skill="Spark")
    a = build("A", 1000, passives=a_passives, main_skill={"name": "Spark", "supports": ["Pierce"]})
    b = build("B", 900, passives=b_passives, main_skill={"name": "Spark", "supports": ["Fork"]},
              items=[{"unique": "Bluetongue"}])
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": a})
    call("add_concept", {"run_id": run_id, "name": "B", "idea": "i", "build": b})
    close_pass({"run_id": run_id})
    return run_id, a, b


def test_node_ids_cannot_hide_another_concepts_tree():
    run_id, a, b = _two_spark_concepts(["Arcane Surge"], ["Chaos Inoculation", "Heavy Snows", "Lightning Rod"])
    disguised = {**b, "passives": [56349, 61985, 44566], "main_skill": {"name": "Spark", "supports": ["Pierce", "Fork"]},
                 "why": "5000"}
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": disguised, "what_changed": "x"}, error=True)
    assert "closer to c2" in err
    # writing its own passives as ids is still its own concept
    own = {**a, "passives": ["Arcane Surge", 56349], "why": "1100"}
    assert call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": own, "what_changed": "add CI"})["verdict"]


def test_a_build_holding_all_of_another_concept_is_refused():
    run_id, a, b = _two_spark_concepts(["Arcane Surge"], ["Heavy Snows"])
    merged = {**b, "passives": ["Arcane Surge", "Heavy Snows"], "main_skill": {"name": "Spark", "supports": ["Pierce", "Fork"]},
              "why": "5000"}
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": merged, "what_changed": "x"}, error=True)
    assert "closer to c2" in err


def test_concepts_with_another_boss_skill_are_not_compared():
    run_id = start()
    a = build("A", 1000, passives=["Arcane Surge"])
    b = build("B", 900, passives=["Heavy Snows"], main_skill={"name": "Arc"})
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": a})
    call("add_concept", {"run_id": run_id, "name": "B", "idea": "i", "build": b})
    close_pass({"run_id": run_id})
    moved = {**a, "passives": ["Heavy Snows", "Lightning Rod"], "why": "1100"}
    assert call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": moved, "what_changed": "x"})["verdict"]


def test_level_hint_follows_the_level_problems():
    run_id = start()
    bad = {**build("A", 1000), "main_skill": {"name": "Spark", "level": 21, "quality": 25}}
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": bad}, error=True)
    assert err.index("level 21") < err.index("+# to Level") < err.index("25% quality")


# --- meta data (poe.ninja snapshot; the made-up sample file) -------------------------

SAMPLE = Path(__file__).resolve().parent / "fixtures" / "ninja_sample.json"


@pytest.fixture
def meta(monkeypatch):
    avail = metagame.availability(env={"EXALT_META_SNAPSHOT": str(SAMPLE)},
                                  now=datetime(2026, 12, 16, tzinfo=timezone.utc), patch=None)
    assert avail.usable, avail.reason
    monkeypatch.setattr(server, "_meta_availability", lambda: avail)
    return avail


def test_without_meta_data_runs_are_open_and_say_why():
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "off-meta"})
    note = ("You asked for an off-meta build, but this ran as an open build: no meta data (the poe.ninja snapshot) "
            "is installed, so it wasn't steered away from popular builds.")
    assert out["mode"] == {"mode": "open", "note": note,
                           "tell_user": f"Before you start, tell the user in plain words: {note}"}
    assert out["request"]["requested_mode"] == "off-meta" and out["request"]["fallback_reason"] == "missing"
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["mode"] == "open" and result["mode_note"] == note
    assert result["mode_fallback"] == {"requested": "off-meta", "ran_as": "open", "reason": "missing"}
    # asking for open (the default) is not a fallback: nothing to tell
    out = call("start_tuning_run", {"class_name": "Sorceress"})
    assert out["mode"] == {"mode": "open"} and "requested_mode" not in out["request"]
    assert result["meta"] == {"label": "unknown", "reason": "no meta snapshot"} and "untested_in_play" not in result


def test_off_meta_runs_refuse_meta_builds_and_hide_popularity(meta):
    out = call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver", "mode": "off-meta"})
    assert out["mode"]["mode"] == "off-meta" and "refuses" in out["mode"]["rule"]
    ideas = out["ideas"]
    assert ideas["skills"] and all(isinstance(x, str) for x in ideas["skills"] + ideas["uniques"])
    assert "share" not in json.dumps(ideas) and "Spark" not in ideas["skills"]
    run_id = out["run_id"]
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)}, error=True)
    assert "off-meta run" in err and not CALLS  # refused before any optimizing
    arc = build("Arc", 900, main_skill={"name": "Arc"})
    call("add_concept", {"run_id": run_id, "name": "Arc", "idea": "i", "build": arc})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["meta"]["label"] == "off-meta" and "untested" in result["untested_in_play"]
    assert result["verify"] and "flagged" in result["verify"][0]  # the fake flags a Shocked condition


def test_an_unusual_unique_makes_a_meta_pair_off_meta(meta):
    run_id = call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver"})["run_id"]
    odd = build("A", 1000, items=[{"unique": "Thunderfist"}])
    assert call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": odd})["verdict"].startswith("scored")


def test_a_unique_flask_or_charm_does_not_make_a_meta_pair_off_meta(meta):
    run_id = call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver",
                                       "mode": "off-meta"})["run_id"]
    charm = build("A", 1000, items=[{"unique": "Thunderfist", "slot": "Charm 1"}])
    assert "off-meta run" in call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": charm},
                                  error=True)


def test_off_meta_is_checked_every_round(meta):
    run_id = call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver",
                                       "mode": "off-meta"})["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i",
                         "build": build("A", 1000, items=[{"unique": "Thunderfist"}])})
    close_pass({"run_id": run_id})
    text = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1200),
                                 "what_changed": "dropped Thunderfist"}, error=True)
    assert "off-meta run" in text
    assert len(CALLS) == 1  # refused before any optimizing


def test_open_runs_allow_meta_builds_and_label_them(meta):
    run_id = call("start_tuning_run", {"class_name": "Sorceress", "mode": "open"})["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["mode"] == "open" and result["meta"]["label"] == "meta" and "untested_in_play" not in result


def test_a_cheaper_build_within_five_percent_is_the_answer(meta):
    run_id = call("start_tuning_run", {"class_name": "Sorceress", "mode": "open"})["run_id"]
    pricey = build("Pricey", 1000, items=[{"unique": "Astramentis"}])
    cheap = build("Cheap", 970, items=[{"unique": "Adonia's Ego"}])
    far = build("Far", 900, items=[{"unique": "Thunderfist"}])
    for name, b in (("Pricey", pricey), ("Cheap", cheap), ("Far", far)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": b})
    report = call("tuning_report", {"run_id": run_id})
    result = report["result"]
    assert result["concept"] == "Cheap" and "chosen over Pricey" in result["chosen_for_cost"]
    assert {x["unique"]: x["price"] for x in result["unique_prices"]["bands"]} == {"Adonia's Ego": "1–10 exalted"}
    assert "uniques only" in result["unique_prices"]["note"]
    assert call("make_survivable", {"run_id": run_id})["from_concept"] == "c2"


def _var(starter, why, *supports):
    """A variation of the starter: its main skill with these supports."""
    return {**starter, "why": why, "main_skill": {**starter["main_skill"], "supports": list(supports)}}


def _starter_run(**kw):
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "refine-meta", **kw})
    starter = out["starter"]["build"]
    return out, starter


def test_refine_meta_starts_from_a_popular_build_and_reports_the_gain(meta):
    out, starter = _starter_run(ascendancy="Stormweaver", skill="Spark")
    assert out["mode"] == {"mode": "refine-meta"} and out["starter"]["skill"] == "Spark"
    assert "original=true" in out["next"] and starter["main_skill"]["name"] == "Spark"
    run_id = out["run_id"]
    # the original must be the starter unchanged
    changed = _var(starter, "1000", "Controlled Destruction")
    text = call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": changed,
                                "original": True}, error=True)
    assert "unchanged" in text
    call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": {**starter, "why": "1000"},
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i",
                         "build": _var(starter, "1200", "Controlled Destruction")})
    call("add_concept", {"run_id": run_id, "name": "Other", "idea": "i",
                         "build": _var(starter, "1100", "Lightning Attunement")})
    closed = close_pass({"run_id": run_id})
    assert [r["status"] for r in closed["standings"]] == ["baseline", "kept", "kept"]
    text = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": {**starter, "why": "2000"},
                                 "what_changed": "x"}, error=True)
    assert "not being tuned" in text
    # variations may combine, but a round can't just copy another concept's build
    text = call("tune_concept", {"run_id": run_id, "concept_id": "c2", "build": {**starter, "why": "1300"},
                                 "what_changed": "back to the original"}, error=True)
    assert "the same as one of c1" in text
    text = call("tune_concept", {"run_id": run_id, "concept_id": "c2", "what_changed": "x",
                                 "build": _var(starter, "1300", "Lightning Attunement")}, error=True)
    assert "the same as one of c3" in text
    # combining two variations is fine in refine-meta
    call("tune_concept", {"run_id": run_id, "concept_id": "c2", "what_changed": "both supports",
                          "build": _var(starter, "1300", "Controlled Destruction", "Lightning Attunement")})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_original"]["gain"] == "+30%" and result["vs_original"]["original_score"] == 1000


def test_refine_meta_without_variations_that_win_keeps_the_original(meta):
    out, starter = _starter_run(skill="Spark")
    assert out["request"]["ascendancy"] == "Stormweaver"  # filled in from the starter
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": {**starter, "why": "1000"},
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "Worse", "idea": "i",
                         "build": _var(starter, "900", "Controlled Destruction")})
    close_pass({"run_id": run_id})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_original"]["gain"] == "+0%" and "no variation beat" in result["vs_original"]["note"]


def test_original_is_only_for_refine_meta():
    run_id = call("start_tuning_run", {"class_name": "Sorceress"})["run_id"]
    text = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000),
                                "original": True}, error=True)
    assert "only for the starter build of a refine-meta or improve run" in text


def test_refine_meta_starters_fit_the_request(meta):
    # no Arc starter: never a Spark one instead (the run would refuse it)
    out = call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver", "skill": "Arc",
                                    "mode": "refine-meta"})
    assert out["mode"]["mode"] == "open" and out["mode"]["note"] == (
        "You asked for an improved popular build, but this ran as an open build: no popular build matches this "
        "class, ascendancy and skill, so there was no popular build to start from.")
    assert out["request"]["requested_mode"] == "refine-meta"
    assert out["request"]["fallback_reason"] == "no_starter" and "tell_user" in out["mode"]
    out = call("start_tuning_run", {"class_name": "Ranger", "skill": "Spark", "mode": "refine-meta"})
    assert out["mode"]["mode"] == "open"
    out = call("start_tuning_run", {"class_name": "Ranger", "mode": "refine-meta"})  # "check the meta"
    assert out["mode"]["mode"] == "refine-meta" and out["starter"]["build"]["class"] == "Ranger"


def test_results_compare_with_the_benchmark_and_flag_far_above(monkeypatch):
    bench = {"stale": False, "builds": [
        {"slug": "s", "name": "Guide Spark", "class": "Sorceress", "ascendancy": "Stormweaver", "main_skill": "Spark",
         "as_played": 3000.0, "re_tuned": 400.0, "source": "x"}]}
    monkeypatch.setattr(server, "_benchmark", lambda: bench)
    run_id = call("start_tuning_run", {"class_name": "Sorceress"})["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_meta"].startswith("250% of the best Stormweaver meta build, Guide Spark")
    assert "as played: 33.3%" in result["vs_meta"]
    assert any(v.startswith("verify: 2.5x the best re-tuned Stormweaver build") for v in result["verify"])


def test_without_a_benchmark_the_result_says_so():
    run_id = call("start_tuning_run", {"class_name": "Sorceress"})["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_meta"] is None and "no benchmark" in result["vs_meta_note"]


EXAMPLE_CODE = (Path(__file__).resolve().parent.parent / "examples" / "candidate-build.pob.txt").read_text()


def test_import_pob_code_gives_a_build_the_run_accepts():
    out = call("import_pob_code", {"code": EXAMPLE_CODE})
    assert isinstance(out["warnings"], list) and "quality" in out["note"]
    imported = out["build"]
    CandidateBuild.model_validate(imported)
    run_id = call("start_tuning_run", {"class_name": imported["class"]})["run_id"]
    concept = call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i",
                                   "build": {**imported, "why": "1000"}})
    assert concept["verdict"].startswith("scored")


def test_import_pob_code_leaves_out_nodes_the_engines_path_of_building_lacks(monkeypatch):
    from exalt_engine import pobcode

    xml = pobcode.decode(EXAMPLE_CODE)
    newer = re.sub(r'(<Spec [^>]*nodes=")', r"\g<1>99901,", xml, count=1)
    if not (server._engine.pob_dir / "src").is_dir():
        pytest.skip("Path of Building isn't set up")
    monkeypatch.setattr(server, "_known_nodes", REAL_KNOWN_NODES)
    out = call("import_pob_code", {"code": pobcode.encode(newer)})
    assert 99901 not in out["build"]["passives"]
    assert any(w.startswith("1 passive node isn't in Exalt Engine's Path of Building") for w in out["warnings"])


def test_import_pob_code_keeps_every_node_when_the_engine_cant_list_them(monkeypatch):
    from exalt_engine import pobcode

    def broken():
        raise server.PobError("no tree")

    monkeypatch.setattr(server._engine, "tree_node_ids", broken)
    monkeypatch.setattr(server, "_known_nodes", REAL_KNOWN_NODES)
    xml = pobcode.decode(EXAMPLE_CODE)
    newer = re.sub(r'(<Spec [^>]*nodes=")', r"\g<1>99901,", xml, count=1)
    out = call("import_pob_code", {"code": pobcode.encode(newer)})
    assert 99901 in out["build"]["passives"]


def test_a_link_is_refused_without_asking_path_of_building_for_its_nodes(monkeypatch):
    asked = []
    monkeypatch.setattr(server._engine, "tree_node_ids", lambda: asked.append(1) or frozenset({1}))
    monkeypatch.setattr(server, "_known_nodes", REAL_KNOWN_NODES)
    call("import_pob_code", {"code": "https://pobb.in/abc"}, error=True)
    assert not asked


def test_import_pob_code_refuses_a_link():
    text = call("import_pob_code", {"code": "https://pobb.in/abc"}, error=True)
    assert "could not import" in text and "paste the PoB code itself" in text


def test_the_benchmark_is_checked_against_the_current_test_set(tmp_path, monkeypatch):
    from exalt_engine import benchmark

    seen = []
    monkeypatch.setattr(benchmark, "load_benchmark", lambda base, goal, testset=None: seen.append(testset))
    REAL_BENCHMARK()  # no test set folder: compared without it
    folder = benchmark.testset_dir(server._saved().dir.parent)
    folder.mkdir(parents=True)
    (folder / "testset.json").write_text(json.dumps({"builds": [{"slug": "guide-spark", "name": "Guide Spark"}]}))
    (folder / "guide-spark.txt").write_text("code")
    REAL_BENCHMARK()
    assert seen[0] is None and [e["slug"] for e in seen[1]] == ["guide-spark"]


def test_refine_meta_trusts_the_starter_code_over_the_snapshot_names(meta, monkeypatch):
    from types import SimpleNamespace

    async def arc_build(code):  # poe.ninja says Spark, but the code's active group is Arc
        return SimpleNamespace(build={**BASE, "name": "x", "why": "y", "main_skill": {"name": "Arc"}}, warnings=[])

    monkeypatch.setattr(server, "_import_starter", arc_build)
    out = call("start_tuning_run", {"class_name": "Sorceress", "skill": "Spark", "mode": "refine-meta"})
    assert out["mode"]["mode"] == "open"
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "refine-meta"})
    assert out["mode"]["mode"] == "refine-meta" and out["request"]["skill"] == "Arc"


def test_a_variation_that_matches_the_original_keeps_its_own_rounds(meta):
    out, starter = _starter_run(skill="Spark")
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": {**starter, "why": "1000"},
                         "original": True})
    # c2 ends up with the original's fingerprint (e.g. only its rares differ)
    call("add_concept", {"run_id": run_id, "name": "Rares", "idea": "i", "build": {**starter, "why": "1100"}})
    close_pass({"run_id": run_id})
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c2", "build": {**starter, "why": "1300"},
                              "what_changed": "rares"})
    assert v["verdict"].startswith("keep going")
    call("drop_concept", {"run_id": run_id, "concept_id": "c1", "reason": "test"})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_original"] is None and "dropped" in result["vs_original_note"]


def test_refine_meta_without_meta_data_says_so_and_old_runs_still_report():
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "refine-meta"})
    assert out["mode"]["note"].startswith("You asked for an improved popular build, but this ran as an open build: "
                                          "no meta data")
    assert out["request"]["requested_mode"] == "refine-meta" and out["request"]["fallback_reason"] == "missing"
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    assert call("tuning_report", {"run_id": run_id})["result"]["mode_fallback"]["requested"] == "refine-meta"
    # a run saved before the requested mode was recorded: the note, but no half-empty fallback block
    store = server._runs()
    run = store.load(run_id)
    del run.request["requested_mode"], run.request["fallback_reason"]
    store.save(run)
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["mode_note"].startswith("You asked for") and "mode_fallback" not in result


def test_refine_meta_says_when_the_popular_build_cannot_be_loaded(meta, monkeypatch):
    async def unreadable(code):
        return None

    monkeypatch.setattr(server, "_import_starter", unreadable)
    out = call("start_tuning_run", {"class_name": "Ranger", "mode": "refine-meta"})
    assert out["mode"]["mode"] == "open" and out["request"]["fallback_reason"] == "starter_unreadable"
    assert "the popular build's Path of Building code couldn't be loaded" in out["mode"]["note"]
    out = call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver", "skill": "Arc",
                                    "mode": "refine-meta"})
    assert "no popular build matches this class, ascendancy and skill" in out["mode"]["note"]


def test_engine_faults_are_retried_once_and_never_charged(monkeypatch):
    run_id = start()
    fails = {"n": 1}

    async def flaky(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
        if fails["n"]:
            fails["n"] -= 1
            raise server.EngineFailure("Path of Building stopped working (timed out); nothing was recorded")
        return await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods)

    monkeypatch.setattr(server, "_optimized", flaky)
    v = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    assert v["score"] == 1000  # the retry worked
    fails["n"] = 2
    err = call("add_concept", {"run_id": run_id, "name": "B", "idea": "i", "build": build("B", 900)}, error=True)
    assert "nothing was recorded" in err
    report = call("tuning_report", {"run_id": run_id})
    assert len(report["concepts"]) == 1 and "setup_errors" not in report["concepts"][0]


def test_a_thin_run_is_reported(monkeypatch):
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    out = call("close_first_pass", {"run_id": run_id})
    assert out["closed"] is False and "Only 1 concept produced a playable build" in out["next"]
    close_pass({"run_id": run_id})
    thin = call("tuning_report", {"run_id": run_id})["thin"]
    assert thin["working_concepts"] == 1 and "fewer ideas" in thin["note"] and "offer a top-up" in thin["next"]
    assert "Tell the user" not in thin["note"]  # the card shows the note: no instructions to the AI in it


def test_at_most_two_optimizer_runs_per_try(monkeypatch):
    run_id = start()
    calls = []

    async def engine_then_pob(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
        calls.append(label)
        if len(calls) == 1:
            raise server.EngineFailure("Path of Building stopped working (crashed)")
        raise ToolError("Path of Building failed to load a module file")

    monkeypatch.setattr(server, "_optimized", engine_then_pob)
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)}, error=True)
    assert len(calls) == 2 and "failed to load a module file" in err and "no concept slot was used" in err


def test_harmless_warnings_do_not_refuse_a_build(monkeypatch):
    async def noisy(b, goal_key=None):
        r = fake_plain_result(b)
        r["warnings"] = ["unknown gem 'Nope'", "config 'x' is unknown"]
        r["unmodelled"] = [{"gem": "Herald of Blood", "lines": ["Buff grants 26% increased Magnitude of Bleeding"]}]
        return server._summarise(r)

    monkeypatch.setattr(server, "_plain_summary", noisy)
    run_id = start()
    out = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    assert out["verdict"].startswith("scored") and CALLS  # optimized and scored, not refused


def test_concept_outcomes_in_plain_words():
    # A Duelist test run, as the report lists it.
    rows = [
        {"concept_id": "c1", "status": "dropped", "reason": "dropped: it doesn't work (PoB failed)", "best_so_far": 0.0,
         "skills": {"boss": "Worldcutter"}, "rounds_used": 0},
        {"concept_id": "c2", "status": "dropped", "reason": "dropped: it doesn't work (no damage)", "best_so_far": 0.0,
         "skills": {"boss": "Perforate"}, "rounds_used": 0},
        {"concept_id": "c3", "status": "collapsed", "reason": "dropped: collapsed after 2 broken rounds",
         "best_so_far": 165787.0, "skills": {"boss": "Worldcutter"}, "rounds_used": 2},
        {"concept_id": "c4", "status": "stopped", "reason": "stop: gain under 5%", "best_so_far": 151124.0,
         "skills": {"boss": "Perforate"}, "rounds_used": 2},
        {"concept_id": "c5", "status": "dropped", "best_so_far": 57238.0, "skills": {"boss": "Charged Slash"},
         "reason": "dropped: first pass 57,238 is under half of the best concept's 165,787 (35%)", "rounds_used": 0},
        {"concept_id": "c6", "status": "stopped", "reason": "stop: run budget used", "best_so_far": 1.0,
         "skills": {"boss": "Spark"}, "rounds_used": 0},
    ]
    out = {r["concept_id"]: r for r in server._with_outcomes(rows, "c3", answer_tuned=False)}
    assert [out[c]["outcome_text"] for c in ("c1", "c3", "c4", "c5", "c6")] == [
        "setup error: it never produced a working build", "the answer, no round beat its first pass", "tuned",
        "too weak (35% of the best)", "not tuned"]
    assert out["c1"]["merged_into"] == "c3" and out["c2"]["merged_into"] == "c4"
    assert out["c3"]["earlier_failed_attempts"] == 1 and out["c4"]["earlier_failed_attempts"] == 1
    alone = {"concept_id": "c1", "status": "dropped", "best_so_far": 0.0, "skills": {"boss": "Worldcutter"}}
    assert "merged_into" not in server._with_outcomes([alone], None, False)[0]  # nothing to fold it into


def test_retries_merge_only_with_the_same_idea_when_the_run_names_a_skill():
    def row(cid, name, best, status="stopped"):
        return {"concept_id": cid, "name": name, "status": status, "reason": "", "best_so_far": best,
                "skills": {"boss": "Spark"}, "rounds_used": 1}

    rows = [row("c1", "Spark totems", 0.0, "dropped"), row("c2", "Spark crit conduit", 900.0),
            row("c3", "Spark Totems (fixed)", 800.0), row("c4", "Ball lightning spark", 0.0, "dropped")]
    out = {r["concept_id"]: r for r in server._with_outcomes(rows, "c2", True, named_skill=True)}
    assert out["c1"]["merged_into"] == "c3" and "earlier_failed_attempts" not in out["c2"]
    assert "merged_into" not in out["c4"]  # nothing later retries it: its own row, with no bar
    # Without a named skill, the same boss skill is enough (that Duelist run).
    out = {r["concept_id"]: r for r in server._with_outcomes([dict(r) for r in rows], "c2", True)}
    assert out["c1"]["merged_into"] == "c2"


def test_refused_tries_are_not_broken_rounds():
    base = {"status": "collapsed", "best_so_far": 1000.0, "skills": {"boss": "Spark"}}
    stop = "stop: 3 tries in a row couldn't be used (x); no round was charged and its best build still counts"
    rows = [{**base, "concept_id": "c1", "reason": stop, "rounds_used": 2},
            {**base, "concept_id": "c2", "reason": stop, "rounds_used": 0},
            {**base, "concept_id": "c3", "reason": "dropped: collapsed after 2 broken rounds in a row", "rounds_used": 2},
            {**base, "concept_id": "c4", "status": "dropped", "reason": "dropped: the AI: same as c1", "rounds_used": 0},
            {**base, "concept_id": "c5", "status": "reserve", "reason": "in reserve", "rounds_used": 0}]
    out = [r["outcome_text"] for r in server._with_outcomes(rows, None, None)]
    assert out == ["tuned, then stopped: its next changes couldn't be set up",
                   "not tuned: the changes tried on it couldn't be set up",
                   "stopped: its tuning rounds broke the build", "dropped: the AI: same as c1", "in reserve, not tuned"]


def test_untuned_notes():
    run = tuning.Run(id="r", created_at="", updated_at="", goal="pinnacle_boss", request={})
    c = tuning.Concept(id="c1", name="A", idea="i", skills={})
    a = tuning.Attempt(round=0, score=1.0, stats={})
    run.phase, c.status = tuning.TUNING, tuning.KEPT
    assert server._untuned_note(run, c, a).startswith("Not tuned yet")
    run.phase, c.status = tuning.FINISHED, tuning.COLLAPSED
    c.setup_errors = [{"round": 1, "reason": "x"}]
    assert "refused as a setup error" in server._untuned_note(run, c, a)
    c.rounds_used = 2
    assert server._untuned_note(run, c, a).startswith("Untuned: none of its 2 tuning rounds")
    c.baseline = True
    assert server._untuned_note(run, c, a) == ""  # the original isn't tuned by design


def test_report_for_another_concept_keeps_the_real_answer():
    run_id = start()
    for name, score in {"A": 1000, "B": 900, "C": 800}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    report = call("tuning_report", {"run_id": run_id, "concept_id": "c2"})
    assert report["result"]["concept_id"] == "c2"
    out = {c["concept_id"]: c for c in report["concepts"]}
    assert out["c1"]["outcome"] == "answer" and out["c2"]["outcome_text"].endswith("(shown)")
    assert out["c1"]["outcome_text"] == "leading so far, not tuned yet"  # the run is still tuning


def test_the_report_says_untuned_and_what_the_number_assumes(monkeypatch):
    async def with_gaps(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
        o = await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods)
        o["summary"]["main_skill_not_modelled"] = {"gem": "Spark", "lines": ["Hits the same target once per second"]}
        o["summary"]["not_modelled"] = [{"gem": "Herald of Blood", "lines": ["26% increased Magnitude of Bleeding"]}]
        return o

    monkeypatch.setattr(server, "_optimized", with_gaps)
    run_id = start()
    for name, score in {"A": 1000, "B": 900, "C": 800}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    report = call("tuning_report", {"run_id": run_id})
    r = report["result"]
    assert "tuned" not in r and r["untuned_note"].startswith("Not tuned yet")  # still tuning: no Untuned tag
    assert r["assumptions"] == [
        "Assumes: Is the enemy Shocked? yes",
        "Path of Building doesn't count part of Spark, so Boss DPS leaves it out: Hits the same target once per second"]
    assert r["not_modelled"] == [{"gem": "Herald of Blood", "lines": ["26% increased Magnitude of Bleeding"]}]
    assert {c["concept_id"]: c["outcome"] for c in report["concepts"]}["c1"] == "answer"
    call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 1200), "what_changed": "x"})
    r = call("tuning_report", {"run_id": run_id})["result"]
    assert r["tuned"] is True and "untuned_note" not in r


UNVERIFIED = ("Path of Building doesn't count Eviscerate's Frenzy Charge cost (it scores it as if used nonstop), "
              "and this build has no way to gain Frenzy Charges")


async def fake_with_unverified(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True, totems=None):
    """A `why` ending in "u" is a build whose main skill spends a charge it has no way to get."""
    spends = b.why.endswith("u")
    o = await fake_optimized(b.model_copy(update={"why": b.why.removesuffix("u")}), ctx, label, constraints,
                             goal_key, locked_mods)
    o["build"] = b
    if spends:
        o["summary"]["unverified"] = UNVERIFIED
    return o


def test_an_unverified_number_never_wins_or_sets_the_bar(monkeypatch):
    # A Duelist test run: Eviscerate 347,214 won, but it spends a Frenzy Charge per use that PoB doesn't count.
    monkeypatch.setattr(server, "_optimized", fake_with_unverified)
    run_id = start()
    v = call("add_concept", {"run_id": run_id, "name": "Eviscerate", "idea": "i", "build": build("E", "3472u")})
    assert "can't be the answer" in v["unverified"] and "Frenzy Charge" in v["unverified"]
    for name, score in {"Worldcutter": 2212, "Perforate": 1200}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name[0], score)})
    closed = close_pass({"run_id": run_id})
    status = {r["name"]: r["status"] for r in closed["standings"]}
    assert status["Perforate"] != "dropped"  # under half of 3,472, but over half of the best counted 2,212
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["concept"] == "Worldcutter"
    rival = report["unverified_rivals"][0]
    assert rival["concept"] == "Eviscerate" and rival["score"] == 3472 and rival["unverified"] == UNVERIFIED
    assert rival["build_id"].startswith("b") and "beside the result" in report["unverified_note"]
    outcomes = {c["name"].split(": ")[-1]: c["outcome"] for c in report["concepts"]}  # rows lead with the skill
    assert outcomes["Eviscerate"] == "unverified" and outcomes["Worldcutter"] == "answer"
    assert next(r for r in report["runners_up"] if r["concept"] == "Eviscerate")["unverified"] == UNVERIFIED


def test_a_round_that_makes_it_counted_is_progress(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_unverified)
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "Eviscerate", "idea": "i", "build": build("E", "3000u")})
    for name in ("B", "C"):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, 1000)})
    close_pass({"run_id": run_id})
    # adding a charge source costs damage on paper, but the number is now real: keep going, and it's the best
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("E", 2500), "what_changed": "x"})
    assert v["verdict"].startswith("keep going") and "unverified" not in v
    # a bigger unverified number later is no gain over the counted one
    v = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("E", "4000u"), "what_changed": "y"})
    assert v["best_so_far"] == 2500 and "unverified" in v
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["score"] == 2500 and "unverified" not in report["result"]


def test_only_unverified_builds_still_give_a_result_that_says_so(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_unverified)
    run_id = start()
    for name, score in {"A": "3000u", "B": "2000u", "C": "1800u"}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["concept"] == "A" and "No fully counted build" in report["result"]["unverified"]
    assert "unverified_rivals" not in report


def test_resource_verdicts():
    need = {"skill": "Eviscerate", "neededBy": "Eviscerate", "resource": "frenzy charge", "amount": 1, "sources": []}
    why, note = server._resource_verdict(need)
    assert why.startswith("Path of Building doesn't count Eviscerate's Frenzy Charge cost") and note is None
    why, note = server._resource_verdict({**need, "sources": ["Combat Frenzy"]})
    assert why is None and note == ("Assumes: Eviscerate always has a Frenzy Charge to spend (from Combat Frenzy); "
                                    "Path of Building doesn't count the cost")
    why, _ = server._resource_verdict({**need, "skill": "Spell Totem", "neededBy": "Spell Totem",
                                       "resource": "power charge or endurance charge"})
    assert "Power or Endurance Charge cost" in why
    why, _ = server._resource_verdict({"skill": "Hammer of the Gods", "glory": True, "resource": "Glory",
                                       "sources": []})
    assert "Glory" in why
    assert server._resource_verdict(None) == (None, None)
    summary = server._summarise({"stats": {}, "resourceNeed": need})
    assert summary["unverified"] == server._resource_verdict(need)[0]
    assert f"Unverified: {summary['unverified']}" in summary["warnings"]
    assert server._summarise({"stats": {}, "resourceNeed": {**need, "sources": ["X"]}})["resource_note"].startswith("Assumes:")


def test_unverified_concepts_dont_take_every_kept_slot(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_unverified)
    run_id = start()
    for name, score in {"A": "3000u", "B": "2900u", "C": 2000}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    status = {r["name"]: r["status"] for r in close_pass({"run_id": run_id})["standings"]}
    assert status == {"A": "kept", "B": "reserve", "C": "kept"}


def test_unverified_in_reports_for_a_concept_and_the_survivable_version(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_unverified)
    run_id = start()
    for name, score in {"A": "3000u", "B": 2000, "C": 1900}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    r = call("tuning_report", {"run_id": run_id, "concept_id": "c1"})["result"]
    assert r["unverified"].startswith("Unverified:") and "No fully counted build" not in r["unverified"]
    out = call("make_survivable", {"run_id": run_id, "concept_id": "c1"})
    assert out["unverified"].startswith("Unverified:")


def test_glory_gets_its_own_hint():
    hint = server._unverified_hint("Path of Building doesn't count Hammer of the Gods' Glory cost")
    assert "choose another main skill" in hint and "a skill in its own group" not in hint


def test_a_leader_whose_round_lost_is_still_tuning_not_untuned():
    # An Eviscerate case: its first round came out lower, so its best is still the first pass
    run_id = start()
    for name, score in {"A": 1000, "B": 900, "C": 800}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", 963), "what_changed": "crit"})
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["untuned_note"].startswith("Still tuning: none of its 1 round so far")
    assert "tuned" not in report["result"]
    row = next(c for c in report["concepts"] if c["concept_id"] == "c1")
    assert row["outcome_text"] == "leading so far, no round has beaten its first pass yet"


def test_report_rows_have_tags_why_picked_and_the_damage_split(monkeypatch):
    async def detailed(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
        o = await fake_with_unverified(b, ctx, label, constraints, goal_key, locked_mods)
        if b.name == "W":
            o["summary"]["main_skill_not_modelled"] = {"gem": "Worldcutter",
                                                       "lines": ["150% more Damage per additional Stage"]}
            o["summary"]["damage_split"] = {"parts": [{"part": "Hit", "dps": 2000.0}, {"part": "Bleeding", "dps": 212.0}]}
        return o

    monkeypatch.setattr(server, "_optimized", detailed)
    run_id = start()
    for name, score in {"E": "3472u", "W": 2212, "P": 1500}.items():
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    report = call("tuning_report", {"run_id": run_id})
    rows = {r["name"].removeprefix("Spark: "): r for r in report["concepts"]}  # rows lead with the skill
    assert [t["label"] for t in rows["E"]["tags"]] == ["Unverified"] and rows["E"]["tags"][0]["kind"] == "warn"
    assert [t["label"] for t in rows["W"]["tags"]] == ["Likely understated"]
    assert rows["W"]["picked_because"] == "best fully counted build" and "tags" not in rows["P"]
    assert report["result"]["damage_split"]["parts"][1] == {"part": "Bleeding", "dps": 212.0}
    # the local viewer shows the same, beside the build it opens by id
    notes = server._builds().get_notes(report["result"]["build_id"])
    assert notes["picked_because"] == "Best fully counted build"
    assert notes.get("verify") == report["result"].get("verify")
    assert [t["label"] for t in notes["tags"]] == ["Likely understated"]
    assert notes["damage_split"] == report["result"]["damage_split"]
    rival = report["unverified_rivals"][0]
    assert server._builds().get_notes(rival["build_id"])["unverified"].startswith("Unverified:")
    # asking for one concept doesn't drop the answer's reason
    one = call("tuning_report", {"run_id": run_id, "concept_id": report["result"]["concept_id"]})
    assert server._builds().get_notes(one["result"]["build_id"])["picked_because"] == "Best fully counted build"


def test_damage_split_from_the_driver():
    split = server._damage_split({"hit": 233564, "bleed": 82085.04, "skillDot": 0, "cullMultiplier": 1.1,
                                  "reservationMultiplier": 1, "hitIsAverage": None})
    assert split == {"parts": [{"part": "Hit", "dps": 233564.0}, {"part": "Bleeding", "dps": 82085.0}],
                     "culling_multiplier": 1.1}
    assert server._damage_split({"hit": 0}) is None and server._damage_split(None) is None
    # a skill PoB shows per use: hit and impale only, flagged, whatever damage over time the driver sends
    per_use = server._damage_split({"hit": 5, "impale": 2, "bleed": 99, "hitIsAverage": True})
    assert per_use["parts"] == [{"part": "Hit", "dps": 5.0}, {"part": "Impale", "dps": 2.0}] and per_use["per_use"] is True
    assert "per use" in per_use["note"]
    capped = server._damage_split({"hit": 5, "bleed": 99, "dotCapped": True})
    assert "add up to more than Boss DPS" in capped["note"] and "per_use" not in capped


def _tagged(unverified=None, lines=(), resource_note=None):
    from types import SimpleNamespace

    return [t["label"] for t in server._tags(SimpleNamespace(
        unverified=unverified, resource_note=resource_note,
        main_not_modelled={"gem": "G", "lines": list(lines)} if lines else None))]


def test_tags_only_say_understated_for_damage_pob_leaves_out():
    assert _tagged(lines=["150% more Damage per additional Stage"]) == ["Likely understated"]
    assert _tagged(lines=["Contagion spreads: 20% increased Damage per Contagion"]) == ["Likely understated"]
    for line in ("Wall length is 6.9 metres", "Limit 1 Solar Orb", "Hits the same target no more than once per second",
                 "20% less Damage per Stage", "You take 10% increased Damage", "Damage Penetrates 5% per Stage",
                 "Take 400 Fire Damage per Sacrificial Flame",
                 "Projectiles fire 2 additional Projectiles, each dealing 40% less Damage"):
        assert _tagged(lines=[line]) == [], line  # listed in the assumptions, but no tag
    # an unverified number may be far too high: never also "understated"
    assert _tagged("needs charges", ["5% more Damage per previous Strike"]) == ["Unverified"]
    assert _tagged(resource_note="Assumes: charges") == ["Assumes charges"]


def test_why_the_answer_was_picked():
    from types import SimpleNamespace

    class R:
        concepts = []

        def __init__(self, rivals):
            self.rivals = rivals

        def unverified_rivals(self, answer):
            return self.rivals

        def totem_rivals(self, answer):
            return []

        def short_of_given(self):
            return False

        def order(self, a):
            return True, tuning.counted(a) is not None, 0.0

        def baseline(self):
            return None

        def over_lasting(self, a):
            return False

    counted, unverified = SimpleNamespace(unverified=None), SimpleNamespace(unverified="x")
    assert server._picked_because(R([]), (None, counted, "cheaper")) == "cheaper uniques, within 5% of the best"
    assert server._picked_because(R([]), (None, unverified, None)).startswith("best of the unverified builds")
    assert server._picked_because(R([1]), (None, counted, None)) == "best fully counted build"
    assert server._picked_because(R([]), (None, counted, None)) == "highest Boss DPS"


def test_an_unplayable_build_gives_no_damage_split():
    summary = {"stats": {"CombinedDPS": 5}, "damage_split": {"parts": [{"part": "Hit", "dps": 5.0}]},
               "playability": {"playable": False, "problems": [{"text": "too many points"}]}}
    out = server._no_damage_if_unplayable(summary)
    assert "damage_split" not in out


def test_a_run_from_before_per_second_scoring_says_so():
    run_id = start()
    old = server._runs().load(run_id)
    old.score_version = 1
    server._runs().save(old)
    assert "per use" in call("tuning_report", {"run_id": run_id})["score_note"]
    # new numbers would be compared with per-use ones: it can be read, not added to
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)}, error=True)
    assert "start a new run" in err


def test_an_old_runs_report_shows_a_build_todays_rules_refuse():
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    old = server._runs().load(run_id)
    old.score_version = 6
    line = "{range:1}+(10-20) to Strength"  # taken before, refused now
    for attempt in old.concepts[0].attempts:
        attempt.build["items"] = [{"base": "Gold Ring", "slot": "Ring 1", "mods": [line]}]
    server._runs().save(old)
    report = call("tuning_report", {"run_id": run_id})
    assert "20% quality" in report["score_note"] and report["result"]["build"]["items"][0]["mods"] == [line]


CONVERTED = {"hit": 2.58, "bleed": 15.14, "cullMultiplier": 1, "reservationMultiplier": 1,
             "perUse": {"damage": 6.878, "rate": 0.375, "source": "own attack time", "ownAttackTime": 2.666}}


def test_a_converted_skill_shows_its_per_use_number_and_the_math():
    from types import SimpleNamespace

    split = server._damage_split(CONVERTED)
    assert [p["part"] for p in split["parts"]] == ["Hit", "Bleeding"] and "per_use" not in split
    assert split["converted"] == {"per_use": 6.9, "uses_per_second": 0.375, "rate_from": "own attack time",
                                  "own_attack_time": 2.666}
    assert split["note"] == "made per second from 7 damage per use x 0.38 uses a second"
    capped = server._damage_split({**CONVERTED, "dotCapped": True})
    assert capped["note"].startswith("made per second") and "Path of Building's cap" in capped["note"]
    tags = server._tags(SimpleNamespace(unverified=None, resource_note=None, main_not_modelled=None, damage_split=split))
    assert [t["label"] for t in tags] == ["Converted"]
    assert tags[0]["text"] == ("Path of Building shows this skill per use. Boss DPS here is per second: 7 damage per "
                               "use x 0.38 uses a second (from its own 2.666 s attack time, sped up by attack speed), "
                               "plus damage over time.")
    two = server._damage_split({**CONVERTED, "perUse": {**CONVERTED["perUse"], "multiplier": 2}})
    assert two["converted"]["hits_per_use"] == 2 and two["note"].endswith("x 2 (hits per use Path of Building counts)")
    tag = server._tags(SimpleNamespace(unverified=None, resource_note=None, main_not_modelled=None, damage_split=two))
    assert "x 0.38 uses a second (from its own 2.666 s attack time, sped up by attack speed) x 2 (hits per use" in tag[0]["text"]
    # a rate that isn't a number is no conversion
    for bad in ({"damage": 5, "rate": 0}, {"damage": 5, "rate": float("nan")}, {"damage": float("inf"), "rate": 1},
                "x", None):
        assert "converted" not in server._damage_split({**CONVERTED, "perUse": bad})


def test_a_per_use_skill_without_a_rate_is_unverified():
    assert server._per_use_verdict({"name": "Incinerate", "reason": "it is Channelled"}) == (
        "Path of Building shows Incinerate's damage per use, not per second, and its use rate isn't known (it is "
        "Channelled), so its Boss DPS is damage per use and can't be compared with damage per second")
    assert server._per_use_verdict({"name": "Leap Slam", "converted": 8.0}) is None
    assert server._per_use_verdict(None) is None and server._per_use_verdict({"name": "x"}) is None


def test_the_options_chosen_and_defaulted_are_said_in_the_report():
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "Bait", "idea": "i", "build": build("Bait", 1000)})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["choices"] == ["Defensive Styles: Bait and Switch"]
    assert result["choice_passives"] == ["Formative Years has Path of Building's first option, Blackguard Training, "
                                         "as no option was asked for (ask for one as 'Formative Years: <option>')"]
    notes = server._builds().get_notes(result["build_id"])
    assert notes["choice_passives"] == result["choice_passives"]  # the local viewer says it too
    assert notes["choices"] == result["choices"]
    # not only its name: whose passive it is, and what it does
    assert notes["choice_notes"] == result["choice_notes"] == [
        "Bait and Switch is one of the 3 options of Defensive Styles, a Master at Arms ascendancy passive. What it "
        "does: Deflect Hits you take if you haven't Deflected Recently; Deflecting grants a Frenzy Charge if you "
        "haven't Deflected Recently."]
    assert "choice_notes says what each option is" in server.INSTRUCTIONS


def test_a_concept_that_isnt_a_fair_test_is_refused_for_free():
    # A Perforate build was scored without its second sword, and Eviscerate with 81 of 114 points: neither tested
    # what it was designed as, so both are refused like a setup mistake (nothing recorded, no slot used)
    run_id = start()
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", "unequipped")},
               error=True)
    assert "invalid test: Exalt Engine Target, Greatsword isn't equipped" in err and "no concept slot was used" in err
    err = call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", "over:81:114")},
               error=True)
    assert "invalid test: its tree uses 81 of 114 passive points; add passives for the other 33" in err
    assert CALLS == [] and call("tuning_report", {"run_id": run_id})["concepts"] == []
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})  # 110 of 113
    close_pass({"run_id": run_id})
    err = call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("A", "over:90:114"),
                                "what_changed": "fewer nodes"}, error=True)
    assert "uses 90 of 114" in err and "no round was used" in err
    assert server._unfair_test({"warnings": [], "passive_points_used": 106, "passive_points_available": 114}) == []


def test_a_round_gets_the_best_builds_gear_for_slots_it_leaves_empty():
    # A Fangs build's rounds were sent with the first pass's bare gear and lost to the tuned gear, not to the idea
    best = {**build("A", 1000), "items": [{"base": "Sapphire Ring", "slot": "Ring 1", "mods": ["+30 to maximum Mana"]},
                                         {"base": "Wrapped Quarterstaff", "slot": "Weapon 1"}]}
    sent = CandidateBuild.model_validate({**build("A", 1100), "items": [{"base": "Long Quarterstaff", "slot": "Weapon 1"}]})
    filled, slots = server._with_best_gear(best, sent)
    assert slots == ["Ring 1"]  # the round's own weapon stays
    assert [(i.base, i.slot) for i in filled.items] == [("Long Quarterstaff", "Weapon 1"), ("Sapphire Ring", "Ring 1")]
    # not a weapon or off-hand (a two-hander takes none), nor a unique the round already wears elsewhere
    best["items"] += [{"base": "Leather Buckler", "slot": "Weapon 2"},
                      {"unique": "Polcirkeln", "slot": "Ring 2"}]
    moved = CandidateBuild.model_validate({**build("A", 1100), "items": [
        {"base": "Long Quarterstaff", "slot": "Weapon 1"}, {"unique": "Polcirkeln", "slot": "Ring 1"}]})
    assert server._with_best_gear(best, moved) == (moved, [])
    unslotted = CandidateBuild.model_validate({**build("A", 1100), "items": [{"unique": "Adonia's Ego"}]})
    assert server._with_best_gear(best, unslotted) == (unslotted, [])  # which slot it takes isn't known
    assert server._with_best_gear(None, sent) == (sent, [])


def test_concept_names_lead_with_the_main_skill():
    assert server._lead_with_skill("Slicing Winds crit", "Worldcutter") == "Worldcutter: Slicing Winds crit"
    assert server._lead_with_skill("Big worldcutter slam", "Worldcutter") == "Big worldcutter slam"
    assert len(server._lead_with_skill("x" * 100, "Worldcutter")) == 100


# -- mana sustain -------------------------------------------------------------------

FIX = {"damage_before": 5871.0, "damage_after": 4720.0, "cost_pct": 19.6, "shortfall_before": 452.6,
       "changes": ["Ring 1 (Pearl Ring): + '64% increased Mana Regeneration Rate'"],
       "summary": "The most damaging build found was 452.6 a second short of paying its main skill's cost; paying "
                  "for it cost 19.6% of Boss DPS (5,871 -> 4,720)"}


async def fake_with_fix(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True, totems=None):
    """A build named "Fix" needed the optimizer to pay for its mana cost."""
    o = await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods)
    if b.name == "Fix":
        o["sustain_fix"] = FIX
    return o


def test_what_the_sustain_fix_cost_is_shown_with_the_build(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_fix)
    out = call("optimize_build", {"build": build("Fix", 4720)})
    assert out["sustain_fix"] == FIX
    assert "sustain_fix" not in call("optimize_build", {"build": build("Plain", 4720)})
    run_id = start()
    for name, score in (("Fix", 4720), ("B", 3000), ("C", 2500)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["sustain_fix"] == FIX["summary"]
    row = next(r for r in report["concepts"] if r["concept_id"] == report["result"]["concept_id"])
    assert {"label": "Mana fix", "kind": "info", "text": FIX["summary"] + "."} in row["tags"]


def test_what_paying_for_mana_cost_shows_whichever_sustaining_build_won():
    def summarise(result):
        return {"cannot_sustain": "Mana may not sustain: x"} if result.get("short") else {}

    top = {"role": "max damage", "result": {"short": True}}
    fix = {"role": "sustain fix", "result": {}}
    other = {"result": {}}  # another of the search's support sets, which happens to sustain
    assert server._paid_for_mana([fix, top], {}, summarise) == (top, {"cannot_sustain": "Mana may not sustain: x"})
    assert server._paid_for_mana([other, fix, top], {}, summarise)[1] is not None
    # the winner can't sustain either, or the most damaging one won, or it sustains: nothing was paid
    assert server._paid_for_mana([other, top], {"cannot_sustain": "y"}, summarise)[1] is None
    assert server._paid_for_mana([top, other], {"cannot_sustain": "y"}, summarise)[1] is None
    assert server._paid_for_mana([other, {"role": "max damage", "result": {}}], {}, summarise)[1] is None


def test_an_unverified_number_says_whether_it_cant_pay_its_mana():
    from exalt_engine import tuning

    sustain = "Mana may not sustain by Path of Building's numbers: its main skill costs 10.0 mana a second"
    assert tuning.unverified_reason(sustain) == "its mana may not sustain"
    # a run saved before the wording changed
    assert tuning.unverified_reason("Can't sustain: its main skill costs 10.0 mana") == "its mana may not sustain"
    assert tuning.unverified_reason("Path of Building doesn't count x") == "Path of Building doesn't fully count its skill"
    assert tuning.unverified_reason("x; also, " + sustain) == (
        "Path of Building doesn't fully count its skill and its mana may not sustain")
    hint = server._unverified_hint(sustain)
    assert "pay its skill's cost" in hint and "without kills" not in hint
    assert "without kills" in server._unverified_hint("Path of Building doesn't count x")
    both = server._unverified_hint("its skill needs Glory, which can't be gained fast enough; also, " + sustain)
    assert "choose another main skill" in both and "pay its skill's cost" in both


def test_the_sustain_fix_says_what_it_cost():
    fix = server._sustain_fix(5871.0, 4720.0, {"life": 3000, "energy_shield": 0}, {"life": 2000, "energy_shield": 0},
                              ["Main skill support: Electromagnetism -> Efficiency II"],
                              {"needed": True, "fixed": True, "deficit_before": 452.61})
    assert fix["summary"] == ("The most damaging build found got back 452.6 a second less than its main skill "
                              "costs; paying for it cost 19.6% of Boss DPS (5,871 -> 4,720), life 3,000 -> 2,000")
    assert fix["cost_pct"] == 19.6 and fix["life_before"] == 3000 and fix["life_after"] == 2000
    assert fix["changes"] == ["Main skill support: Electromagnetism -> Efficiency II"]
    free = server._sustain_fix(2170.0, 2170.0, {"life": 3000}, {"life": 2990}, [], None)
    assert free["summary"] == ("The most damaging build found couldn't pay its main skill's cost; paying for it "
                               "cost no Boss DPS (2,170)")
    # one that alone reaches the targets: this version's numbers come first
    beside = server._sustain_fix(1050.0, 973.0, {"life": 4200}, {"life": 3965}, [], {"deficit_before": 80}, reaches=True)
    assert beside["summary"].endswith("973 Boss DPS, against 1,050 for that one; life 3,965, against 4,200")
    # re-tuning around the fix can find more damage than the first search did
    gained = server._sustain_fix(2000.0, 2100.0, {}, {}, [], None)
    assert gained["cost_pct"] == -5.0 and gained["summary"].endswith("cost no Boss DPS: it even gained 5% (2,000 -> 2,100)")


def test_a_mana_fix_over_the_limit_says_what_it_would_have_cost():
    fix = server._over_limit_fix(3721729.0, 32874.0, {"deficit_before": 2167.8, "max_loss": 0.3}, [])
    assert fix["summary"] == (
        "Paying for its mana would cost 99.1% of Boss DPS (3,721,729 -> 32,874), more than the 30% limit, so this is "
        "the stronger version: its mana may not sustain by Path of Building's numbers")
    assert fix["over_limit"] is True and fix["cost_pct"] == 99.1 and fix["limit_pct"] == 30


def test_the_other_version_is_shown_with_its_loss_and_never_its_code():
    b = build("Other", 3000)
    variant = {"build": b.model_dump(by_alias=True, mode="json") if hasattr(b, "model_dump") else b,
               "xml": "<PathOfBuilding2><Notes></Notes></PathOfBuilding2>"}
    other = server._other_version(variant, 3000.0, 4000.0, sustains=True)
    assert other["vs_this"] == "-25.0%" and other["sustains"] is True and other["pob_code"]
    row = server._show_other_version({"other_version": other})
    assert row["build_id"] and row["score"] == 3000 and "pob_code" not in row
    assert "pays for its mana" in row["what"]
    assert server._show_other_version({"cost_pct": 4}) is None and server._show_other_version(None) is None


def test_builds_are_compared_like_for_like_when_mana_may_not_sustain():
    from exalt_engine import tuning

    def attempt(score, short=False, fix=None, why=None):
        why = why or ("Mana may not sustain by Path of Building's numbers: x" if short else None)
        return tuning.Attempt(round=0, score=score, stats={}, unverified=why, sustain_fix=fix)

    capped = attempt(1000, True, {"over_limit": True, "damage_before": 1000, "damage_after": 100})
    paid = attempt(800, fix={"damage_before": 1000, "damage_after": 800})
    plain, short = attempt(500), attempt(2000, True)
    assert server._like_for_like(plain, attempt(400)) == (500, 400, None)
    # both can pay: the capped original is taken at the damage it has once its mana is paid for
    this, that, what = server._like_for_like(paid, capped)
    assert (this, that) == (800, 100) and "pay for their mana" in what
    # the original has no version that pays: both at their most damaging
    this, that, what = server._like_for_like(paid, short)
    assert (this, that) == (1000, 2000) and "most damaging version of each" in what
    # a number unverified for another reason compares with nothing
    assert server._like_for_like(plain, attempt(900, why="its skill needs Glory")) is None
    assert server._like_for_like(plain, attempt(900, why="its skill needs Glory; also, " + short.unverified)) is None


def test_an_imported_build_is_set_against_the_version_with_the_same_mana():
    fix = {"damage_before": 1000.0, "damage_after": 800.0}
    assert "Under engine rules: 800 (tuned" in server._as_imported_text(700, 800, fix)
    assert "Under engine rules: 800 (tuned" in server._as_imported_text(700, 800, {**fix, "imported_sustains": True})
    text = server._as_imported_text(700, 800, {**fix, "imported_sustains": False})
    assert "1,000 for the version whose mana may not sustain, like the imported build's, and 800" in text
    over = {**fix, "over_limit": True}
    same = server._as_imported_text(700, 1000, {**over, "imported_sustains": False})
    assert "Under engine rules: 1,000 (tuned" in same
    text = server._as_imported_text(700, 1000, {**over, "imported_sustains": True})
    assert "800 for the version that pays for its mana, as the imported build does, and 1,000" in text


# -- runes --------------------------------------------------------------------

RUNED = {"Weapon 1": ["Perfect Iron Rune"], "Body Armour": ["Perfect Body Rune", "Perfect Desert Rune"]}


async def fake_with_runes(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True, totems=None):
    """The optimizer filled every socket by the rule. A build named "Own" came with its own runes (imported)
    and scored 1.5x as it came; one named "Holes" has a socket the rule left empty."""
    o = await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods)
    o["build"] = b.model_copy(update={"runes": RUNED})
    o["summary"]["sockets"] = [{"slot": "Weapon 1", "item": "Sword", "sockets": 1, "runes": RUNED["Weapon 1"],
                                "rule": True}]
    if b.name == "Own" and own_runes:  # a tuning round's build is the engine's: no number as imported
        o["as_imported"] = o["score"] * 1.5
    if b.name == "Holes":
        o["socket_problems"] = ["Body Armour (Silk Robe): 1 rune(s) in 2 socket(s) (Perfect Body Rune)"]
    return o


def test_every_concept_has_its_sockets_filled_by_the_same_rule(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_runes)
    run_id = start()
    holes = call("add_concept", {"run_id": run_id, "name": "Holes", "idea": "i", "build": build("Holes", 900)},
                 error=True)
    assert "invalid test: sockets not filled the same way" in holes and "Body Armour (Silk Robe)" in holes
    assert "nothing was recorded and no try was used" in holes  # the engine's fault, not the build's
    status = call("tuning_report", {"run_id": run_id})
    assert not status.get("concepts")  # Holes wasn't recorded, not even as dropped
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    out = call("optimize_build", {"build": build("A", 1000)})
    assert out["runes_note"] == server.RUNES_NOTE and "as_imported" not in out
    assert server.RUNES_NOTE.startswith("Runes: common runes at the best tier, filled by the same rule for every "
                                        "concept. Not counted: soul cores, named runes")


def test_an_imported_build_shows_its_number_as_imported_and_under_engine_rules(monkeypatch):
    monkeypatch.setattr(server, "_optimized", fake_with_runes)
    out = call("optimize_build", {"build": build("Own", 1000)})
    assert out["as_imported"]["score"] == 1500.0
    assert out["as_imported"]["text"] == ("As imported: 1,500 Boss DPS. Under engine rules: 1,000 (tuned, with every "
                                          "socket filled by the rule). Your runes and soul cores were replaced for a "
                                          "fair comparison.")
    assert out["score"] == 1000.0  # compared under the rule
    run_id = start()
    for name, score in (("Own", 1000), ("B", 900), ("C", 400)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["as_imported"].startswith("As imported: 1,500 Boss DPS. Under engine rules: 1,000 ")
    assert report["result"]["runes_note"] == server.RUNES_NOTE
    # a tuning round's build is the engine's own (its runes are the rule's): nothing was replaced
    call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": build("Own", 1200), "what_changed": "x"})
    report = call("tuning_report", {"run_id": run_id})
    assert report["result"]["score"] == 1200.0 and "as_imported" not in report["result"]


def test_socket_problems_name_the_items_the_rule_left_short():
    summary = {"sockets": server._sockets([
        {"slot": "Weapon 1", "item": "Sword", "sockets": 2, "runes": ["Perfect Iron Rune"], "rule": False},
        {"slot": "Body Armour", "item": "Atziri's Splendour", "sockets": 0, "runes": [], "rule": True,
         "note": "soul cores only"},
        {"slot": "Helmet", "item": "Cap", "sockets": 1, "runes": ["Soul Core of Ticaba"], "rule": False},
        "junk", {"item": "no slot"}])}
    assert [s["slot"] for s in summary["sockets"]] == ["Weapon 1", "Body Armour", "Helmet"]
    assert server._socket_problems(summary) == [
        "Weapon 1 (Sword): 1 rune(s) in 2 socket(s) (Perfect Iron Rune)",
        "Helmet (Cap): 1 rune(s) in 1 socket(s) (Soul Core of Ticaba)"]


# --- improve: the user's own build ------------------------------------------------------------------------

SAMPLE_CODE = (Path(__file__).resolve().parent.parent / "examples" / "sample-pob-code.txt").read_text()


def _own_run(**kw):
    out = call("start_tuning_run", {"mode": "improve", "pob_code": SAMPLE_CODE, **kw})
    return out, out["starter"]["build"]


def test_improve_leaves_out_nodes_the_engines_path_of_building_lacks(monkeypatch):
    from exalt_engine import pobcode

    if not (server._engine.pob_dir / "src").is_dir():
        pytest.skip("Path of Building isn't set up")
    monkeypatch.setattr(server, "_known_nodes", REAL_KNOWN_NODES)
    newer = re.sub(r'(<Spec [^>]*nodes=")', r"\g<1>99901,99902,", pobcode.decode(SAMPLE_CODE), count=1)
    out = call("start_tuning_run", {"mode": "improve", "pob_code": pobcode.encode(newer)})
    own = out["starter"]["build"]
    assert not {99901, 99902} & set(own["passives"])
    assert any(w.startswith("2 passive nodes aren't in") for w in out["starter"]["import_warnings"])
    verdict = call("add_concept", {"run_id": out["run_id"], "name": "Mine", "idea": "the user's build",
                                   "build": {**own, "why": "1000"}, "original": True})["verdict"]
    assert verdict.startswith("scored")


def _swapped(score, lasts=True):
    return {**_made(score, lasts, name="mine"), "xml": f"<swapped{score}/>",
            "swaps": [{"from": "Fork", "to": "Elemental Focus", "did": "Projectiles Fork", "no_damage": True,
                       "gives": "Supported Skills cannot inflict Elemental Ailments"}]}


@pytest.mark.parametrize("retuned, own, tried, score, swapped, beside", [
    # (score, mana lasts) of the re-tuned build, theirs, and theirs with other supports -> the answer
    ((900, True), (1000, True), [(1200, True)], 1200, True, None),
    ((1300, True), (1000, True), [(1200, True)], 1300, False, None),
    # theirs lasts: a much stronger build whose mana may not is shown beside it, never instead
    ((5000, False), (1000, True), [], 1000, False, 5000),
    ((5000, False), (1000, True), [(1200, True)], 1200, True, 5000),
    # theirs doesn't last: the 30% rule, over every version
    ((500, True), (1000, False), [(1500, False), (900, True)], 1500, True, 900),
    ((500, True), (1000, False), [(1200, False), (900, True)], 900, True, 1200),
    ((1100, True), (1000, False), [(1500, False), (900, True)], 1100, False, 1500),
    ((500, True), (1000, False), [(1200, False)], 1200, True, 500),
    ((500, False), (1000, False), [], 1000, False, None),
])
def test_improve_ranks_their_build_with_other_supports_as_theirs(monkeypatch, retuned, own, tried, score, swapped, beside):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    out = server._with_own_build(_made(*retuned), _made(*own, name="mine"), [_swapped(*t) for t in tried])
    assert out["score"] == score and bool((out.get("kept_own") or {}).get("swaps")) is swapped
    assert (out["sustain_fix"]["other_version"]["score"] if beside else out["sustain_fix"]) == beside
    # their own number is always there when the answer is anything else
    assert (out.get("as_given") or {}).get("score") == (None if score == own[0] else own[0])
    attempt = server._attempt(out)
    assert tuning.own_words(attempt) == ("with other supports" if swapped else "as you gave it" if score == own[0] else None)
    if swapped:
        text = server._kept_own_text(attempt)
        assert f"As you gave it: {own[0]:,} Boss DPS" in text and "Fork -> Elemental Focus (Fork: Projectiles Fork" in text
        assert "isn't lower without Fork" in text and "cannot inflict Elemental Ailments" in text and "one boss only" in text
        assert out["pob_code"] == server.pobcode.encode(f"<swapped{score}/>")
    if own[1] and beside:
        assert "yours comes first as its mana lasts" in out["sustain_fix"]["summary"]


def test_a_weaker_variation_whose_mana_lasts_never_replaces_their_build_with_other_supports(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    base = server._attempt(server._with_own_build(_made(50), _made(100, False, name="mine"),
                                                  [_swapped(150, False), _swapped(90)]))
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Spark"}, base, baseline=True)
    make = lambda score, why=None: tuning.Attempt(round=0, score=score, stats={}, unverified=why)  # noqa: E731
    assert not run.may_replace_own(make(95)) and run.may_replace_own(make(110))
    assert run.may_replace_own(make(160, f"{tuning.CANT_SUSTAIN}: x"))


def test_a_re_tuned_build_that_can_last_and_beat_theirs_comes_first_as_a_variation_does(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    fix = {"damage_before": 5000, "damage_after": 3000, "over_limit": True, "cost_pct": 40,
           "other_version": {"score": 3000, "sustains": True, "pob_code": "code-paid", "build": None}}
    made = _made(5000, False, fix=fix)
    first = server._with_own_build(made, _made(1000, name="mine"), [_swapped(1200)])
    assert {k: v for k, v in first.items() if k not in ("as_given", "own_supports")} == made and first["as_given"]["score"] == 1000
    base = server._attempt(first)
    # a gain is counted between versions whose mana lasts
    assert server._like_for_like(base, tuning.as_given(base))[:2] == (3000, 1000)
    # a variation with the same numbers ranks the same, and one that beats only the pasted build doesn't replace it
    run = tuning.Run.new({"mode": "improve", "original": {"source": "code", "skill": "Spark", "ascendancy": "Stormweaver"}})
    run.add_concept("Mine", "i", {"boss": "Spark"}, base, baseline=True)
    twin = tuning.Attempt(round=0, score=5000, stats={}, unverified=base.unverified, sustain_fix=dict(fix))
    assert run.order(twin) == run.order(base) > run.order(tuning.Attempt(round=0, score=2000, stats={}))
    # it can last, but not beat theirs (or theirs with other supports): theirs stays first
    for own, tried in ((3000, []), (4000, []), (1000, [_swapped(3500)])):
        kept = server._with_own_build(made, _made(own, name="mine"), tried)
        assert "kept_own" in kept and kept["sustain_fix"]["other_version"]["score"] == 5000
    # the re-tuned build's own number can't be compared, but its version that lasts can: that one is shown beside theirs
    unsure = _made(5000, False, fix=fix)
    unsure["summary"]["unverified"] = "it spends charges"
    out = server._with_own_build(unsure, _made(1000, name="mine"))
    assert out["score"] == 1000 and out["sustain_fix"]["other_version"]["pob_code"] == "code-paid"
    assert "3,000 with mana that lasts" in out["sustain_fix"]["summary"] and "own number is unverified" in out["sustain_fix"]["summary"]
    # the report says that their own build's mana lasts, beside an answer whose mana may not
    result = {}
    server._annotate_result(result, run, run.concepts[0], base, server._meta_availability())
    assert result["vs_original"]["gain"] == "+200%" and result["vs_original"]["original_score"] == 1000
    assert "Your build as you gave it deals 1,000, and its mana lasts." in result["vs_original"]["original_note"]
    # a variation's gain is counted from theirs, not from the re-tuned build beside it
    first = tuning.as_given(server._attempt(out))
    more = tuning.Attempt(round=0, score=6000, stats={}, unverified=f"{tuning.CANT_SUSTAIN}: x")
    assert server._like_for_like(more, first)[:2] == (6000, 1000)


@pytest.mark.parametrize("own, tried, picked", [
    ((1000, True), [(1200, True)], (1200, "still lasts")),
    ((1000, True), [(1012, True)], (1012, "still lasts")),  # (any better set, however small its gain)
    # theirs doesn't last: the 30% rule between the versions of theirs
    ((1000, False), [(1500, False), (900, True)], (900, "which it may not")),  # (the answer's mana lasts)
    ((1000, False), [(1500, False), (600, True)], (1500, "may not last, as")),
    ((1000, False), [(800, True)], (800, "which it may not")),
    ((1000, False), [(600, True)], None),
    ((1000, True), [], None),
])
def test_better_supports_for_their_own_build_are_told_beside_another_answer(monkeypatch, own, tried, picked):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    base = server._attempt(server._with_own_build(_made(9000), _made(*own, name="mine"), [_swapped(*t) for t in tried]))
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Spark"}, base, baseline=True)
    run = tuning.Run.from_json(json.loads(json.dumps(run.to_json())))
    base, variation = run.baseline().attempts[0], tuning.Attempt(round=0, score=9900, stats={})
    assert base.score == 9000 and not base.kept_own
    for answer in (base, variation):
        note = server._show_own_supports(run, answer)
        if picked is None:
            assert note is None
            continue
        assert note["score"] == picked[0] and note["original_score"] == 1000 and picked[1] in note["summary"]
        assert f"deals {picked[0]:,} Boss DPS instead of 1,000" in note["summary"] and "the two don't add up" in note["summary"]
        assert "number isn't lower without Fork, so" in note["summary"] and "on its main skill, " in note["summary"]
        assert ("while the mana of the build shown here does" in note["summary"]) is (picked[0] == 1500)
        assert "Fork -> Elemental Focus" in note["summary"] and "isn't lower without Fork" in note["details"]
        assert "one boss only" in note["details"] and note["build_id"] and "pob_code" not in note


def test_better_supports_beside_an_answer_whose_mana_may_not_last_follow_the_30_percent_rule(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    why = f"{tuning.CANT_SUSTAIN}: x"
    answer = tuning.Attempt(round=0, score=9900, stats={}, unverified=why, cannot_sustain=why)
    for lasting, shown in ((1050, 1050), (1000, 1500)):
        base = server._attempt(server._with_own_build(
            _made(9000), _made(1000, False, name="mine"), [_swapped(1500, False), _swapped(lasting)]))
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, base, baseline=True)
        assert server._show_own_supports(run, answer)["score"] == shown


def test_better_supports_are_not_told_twice(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    variation = tuning.Attempt(round=0, score=9900, stats={})
    for retuned, own, tried in (((900, True), (1000, True), [(1200, True)]),  # the answer is their build with them
                                ((1100, True), (1000, False), [(1500, False)])):  # it's beside the re-tuned build
        base = server._attempt(server._with_own_build(_made(*retuned), _made(*own, name="mine"), [_swapped(*t) for t in tried]))
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, base, baseline=True)
        assert server._show_own_supports(run, base) is None
        assert server._show_own_supports(run, variation)["score"] == tried[0][0]  # a variation has neither
    # another set than the one beside it is told: this one fixes their mana
    base = server._attempt(server._with_own_build(
        _made(1100), _made(1000, False, name="mine"), [_swapped(1500, False), _swapped(900)]))
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Spark"}, base, baseline=True)
    assert base.sustain_fix["other_version"]["score"] == 1500 and server._show_own_supports(run, base)["score"] == 900


def test_a_swap_that_only_costs_damage_elsewhere_says_what_the_number_counts(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    swapped = _swapped(1200)
    swapped["swaps"][0].pop("no_damage")
    swapped["swaps"] += [{"from": "Mobility", "to": "Deliberation"}]
    def summary():
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(
            server._with_own_build(_made(9000), _made(1000, name="mine"), [swapped])), baseline=True)
        return server._show_own_supports(run, run.baseline().attempts[0])["summary"]
    assert "one boss only" in summary() and "credit" not in summary()
    for x in swapped["swaps"]:
        x["no_damage"] = True
    assert "without Fork or Mobility" in summary() and "keep any you need" in summary()
    # a set whose mana may not last is never told for a build whose mana lasts
    assert server._better_supports({**_made(1000), "swaps": None}, [_swapped(2000, False)]) == []


def test_a_weak_variation_never_replaces_a_re_tuned_build_of_theirs_by_lasting(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(
        server._with_own_build(_made(1100, False), _made(1000, False, name="mine"))), baseline=True)
    make = lambda score: tuning.Attempt(round=0, score=score, stats={})  # noqa: E731
    assert not run.may_replace_own(make(50)) and run.may_replace_own(make(800))
    run.add_concept("Weak", "i", {"boss": "Spark"}, make(50))
    assert "than your own build as re-tuned here" in server._none_counted(run)


@pytest.mark.parametrize("retuned, own, tried, score", [
    # (score, mana lasts) of the re-tuned build, theirs, and theirs with other supports -> the answer
    ((1010, True), (1000, True), [], 1000),  # over 1%, not 1%
    ((1011, True), (1000, True), [], 1011),
    ((1205, True), (1000, True), [(1200, True)], 1200),  # the best of theirs, not the one they gave
    ((1213, True), (1000, True), [(1200, True)], 1213),
    ((1005, False), (1000, False), [], 1000),
    ((1011, False), (1000, False), [], 1011),
    # paying for its mana is another matter: no margin over a build whose mana may not last
    ((1001, True), (1000, False), [], 1001),
    ((800, True), (1000, False), [], 800),
    ((800, True), (1000, False), [(795, True)], 795),  # (theirs lasts too, and is as good)
    ((1205, True), (1000, True), [(1200, True)], 1200),
])
def test_a_re_tuned_build_goes_first_only_when_its_over_1_percent_stronger(monkeypatch, retuned, own, tried, score):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    out = server._with_own_build(_made(*retuned), _made(*own, name="mine"), [_swapped(*t) for t in tried])
    assert out["score"] == score and bool(out.get("kept_own")) is (score != retuned[0])
    if retuned == (1010, True):
        assert "scored 1,010, under 1% more than yours: too little" in server._kept_own_text(server._attempt(out))
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(out), baseline=True)
        assert "highest" not in (why := server._picked_because(run, (*run.best(), None))) and "by under 1%" in why
    if score == 1200:
        assert "under 1% more than with this change" in server._kept_own_text(server._attempt(out))


def test_a_re_tuned_build_that_isnt_enough_better_doesnt_lead_by_its_other_version(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    fix = {"other_version": {"score": 1290, "sustains": False, "pob_code": "code-most", "build": None}}
    out = server._with_own_build(_made(905, fix=fix), _made(1000, False, name="mine"), [_swapped(900)])
    assert out["score"] == 900 and out["kept_own"]["swaps"]
    # it's still beside theirs where theirs leads anyway
    for most in (1200, 1290):
        fix["other_version"]["score"] = most
        out = server._with_own_build(_made(905, fix=fix), _made(900, name="mine"))
        assert out["score"] == 900 and out["sustain_fix"]["other_version"]["score"] == most


def test_a_re_tuned_version_that_lasts_must_beat_theirs_by_over_1_percent_too(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    for lasting, first in ((1005, 1000), (1011, 5000)):
        fix = {"damage_before": 5000, "damage_after": lasting, "over_limit": True, "cost_pct": 80,
               "other_version": {"score": lasting, "sustains": True, "pob_code": "code-paid", "build": None}}
        out = server._with_own_build(_made(5000, False, fix=fix), _made(1000, name="mine"))
        assert out["score"] == first and out["sustain_fix"]["other_version"]["score"] == (5000 if first == 1000 else lasting)


def test_a_variation_must_beat_the_users_own_build_by_over_1_percent(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    why = f"{tuning.CANT_SUSTAIN}: x"

    def run_with(base, *variations):
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for i, (score, lasts) in enumerate(variations):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, tuning.Attempt(
                round=0, score=score, stats={}, unverified=None if lasts else why))
        return run

    own = lambda lasts=True, tried=(): server._with_own_build(  # noqa: E731
        _made(500), _made(1000, lasts, name="mine"), [_swapped(*t) for t in tried])
    run = run_with(own(), (1010, True))
    assert run.best()[0].name == "Mine"
    assert "stronger, but by under 1%" in server._picked_because(run, (*run.best(), None))
    assert "under 1% more than your own build" in server._standing(run, run.concepts[1], run.concepts[1].best, run.best())
    assert run_with(own(), (1011, True)).best()[0].name == "V0"
    assert run_with(own(), (1010, True), (1300, True)).best()[0].name == "V1"
    assert run_with(own(tried=[(1200, True)]), (1205, True)).best()[0].name == "Mine"
    assert run_with(own(tried=[(1200, True)]), (1213, True)).best()[0].name == "V0"
    # neither lasts
    assert run_with(own(False), (1010, False)).best()[0].name == "Mine"
    assert run_with(own(False), (1011, False)).best()[0].name == "V0"
    # theirs doesn't last: one that does may cost up to 30%, and must beat a version of theirs that lasts as well
    assert run_with(own(False), (700, True)).best()[0].name == "V0"
    kept = server._with_own_build(_made(500), _made(1000, False, name="mine"), [_swapped(695, True)])
    kept_run = run_with(kept, (701, True))
    assert kept["score"] == 1000 and kept_run.best()[0].name == "Mine"
    assert run_with(kept, (703, True)).best()[0].name == "V0"
    assert "over 30% less, or isn't over 1% stronger" in server._why_unverified_won(kept_run.concepts[0].best, kept_run)
    # theirs is beside the re-tuned build: a variation must beat it by over 1% all the same
    beside = server._with_own_build(_made(5000, False), _made(1000, False, name="mine"), [_swapped(900)])
    assert beside["score"] == 5000 and beside["sustain_fix"]["other_version"]["score"] == 900
    led = run_with(beside, (905, True))
    assert led.best()[0].name == "Mine"
    alone = run_with(beside)
    assert "your own version whose mana lasts, shown beside" in server._picked_because(alone, (*alone.best(), None))
    assert "is your own build with other supports (900 Boss DPS), for over 30% less" in server._why_unverified_won(alone.best()[1], alone)
    assert "no build whose mana lasts is over 1% stronger" in server._picked_because(led, (*led.best(), None))
    # (also a stronger one judged by its version that lasts)
    led = run_with(beside, (4000, False))
    led.concepts[1].attempts[0].sustain_fix = {"over_limit": True, "damage_before": 4000, "damage_after": 905}
    assert led.best()[0].name == "Mine"
    # (one that lasts and beats theirs is shown beside the re-tuned build instead, unless it's within 30% of it)
    assert run_with(beside, (915, True)).best()[0].name == "Mine"
    assert server._lasting_beside(ahead := run_with(beside, (915, True)), ahead.best()[1])["damage_after"] == 915
    assert run_with(beside, (3400, True)).best()[0].name == "Mine"
    assert run_with(beside, (3600, True)).best()[0].name == "V0"
    # a re-tuned build that is far stronger, by a version of its own that lasts, is never described by theirs
    fix = {"damage_before": 5000, "damage_after": 3000, "over_limit": True, "cost_pct": 40,
           "other_version": {"score": 3000, "sustains": True, "pob_code": "code-paid", "build": None}}
    for made, says in ((_made(5000, False, fix=fix), "highest Boss DPS with its mana paid for"),
                       (_made(1300), "best fully counted build")):
        far = run_with(server._with_own_build(made, _made(1000, name="mine")), (1005, True), (9000, False))
        answer = (*far.best(), None)
        assert answer[1].score == made["score"] and not server._any_too_close(far, answer)
        if not answer[1].unverified:
            assert server._picked_because(far, answer) == says
        else:
            far = run_with(server._with_own_build(made, _made(1000, name="mine")), (1005, True))
            assert server._picked_because(far, (*far.best(), None)) == says
    # a re-tuned build just over theirs is never passed over in silence, whether its mana lasts or not
    for lasts in (True, False):
        alone = run_with(server._with_own_build(_made(1005, lasts), _made(1000, name="mine")))
        assert "stronger, but by under 1%" in server._picked_because(alone, (*alone.best(), None))
    # ...and one within the 30% that isn't better than theirs that lasts isn't called over 30% weaker
    paid = {"damage_before": 1005, "damage_after": 700, "over_limit": True, "cost_pct": 30.3,
            "other_version": {"score": 700, "sustains": True, "pob_code": "code-paid", "build": None}}
    for made in (_made(700), _made(1005, False, fix=paid)):
        near = run_with(server._with_own_build(made, _made(1000, False, name="mine"), [_swapped(695)]))
        assert near.best()[1].score == 1000
        assert "or isn't over 1% stronger" in server._why_unverified_won(near.best()[1], near)
    # no margin between two builds made here
    retuned = server._with_own_build(_made(2000), _made(1000, name="mine"))
    assert run_with(retuned, (2001, True)).best()[0].name == "V0"


def test_a_cheaper_variation_needs_the_margin_too(monkeypatch, meta):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    monkeypatch.setattr(server.metagame, "cost_tiebreak", lambda a, b, s: {"cheaper": "b", "note": "x"})
    for cheap, name in ((1005, "V"), (1015, "Cheap")):
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(
            server._with_own_build(_made(500), _made(1000, name="mine"))), baseline=True)
        for n, score in (("V", 1040), ("Cheap", cheap)):
            run.add_concept(n, "i", {"boss": "Spark"}, tuning.Attempt(round=0, score=score, stats={}, build=build(n, score)))
        assert server._answer(run, server._meta_availability())[0].name == name


def test_a_stat_over_two_lines_reads_as_one():
    assert server._support_line("Fork").endswith("Supported Skills deal 30% less Damage after Forking")


def test_supports_whose_bonus_needs_something_are_known():
    names = server._conditional_supports()
    assert {"Vorana's Siege", "Zenith II", "Exploit Weakness", "Dauntless", "Rising Tempest", "Burgeon II", "Haemocrystals",
            "Minion Instability", "Rage III"} <= set(names)
    assert not {"Fork", "Rapid Attacks II", "Concentrated Area", "Elemental Armament II"} & set(names)


def test_a_gain_is_counted_from_the_build_as_they_gave_it(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    pick = lambda *a: server._attempt(server._with_own_build(*a))  # noqa: E731
    for a, gain in ((pick(_made(900), _made(1000, name="mine"), [_swapped(1200)]), (1200, 1000)),
                    (pick(_made(1300), _made(1000, name="mine")), (1300, 1000)),
                    # theirs doesn't last: both at their most damaging
                    (pick(_made(500), _made(1000, False, name="mine"), [_swapped(1200, False), _swapped(900)]), (900, 1000))):
        assert server._like_for_like(a, tuning.as_given(a))[:2] == gain
        assert tuning.Attempt(**json.loads(json.dumps(dataclasses.asdict(a)))) == a


@pytest.mark.parametrize("found, warning, count", [
    (server.EngineFailure("stopped"), "Other supports couldn't be tried", 0),
    ({"sets": [], "timed_out": True}, "ran out of time", 0),
    ({"sets": [{"role": "most damage", "xml": "<a/>", "swaps": [{"from": "Fork", "to": "Deliberation"}]},
               {"role": "lasts", "xml": "<b/>", "swaps": [{"from": "Fork", "to": "Efficiency II"}]}]}, None, 1),
])
def test_other_supports_are_scored_again_and_a_failed_search_changes_nothing(monkeypatch, found, warning, count):
    async def run(fn):
        if isinstance(found, Exception):
            raise found
        return found

    async def again(code, b, goal):
        return _made(1200, False, name="mine")  # (the "lasts" one doesn't, scored the usual way)

    monkeypatch.setattr(server, "_run", run)
    monkeypatch.setattr(server, "_as_given", again)
    own = {**_made(1000, False, name="mine"), "source": "<x/>"}
    tried = asyncio.run(server._own_supports(own, server.get_goal(), None))
    assert len(tried) == count and any(warning in w for w in own["notes"]) if warning else len(tried) == count
    if tried:
        assert tried[0]["swaps"][0]["did"].startswith("Projectiles from Supported Skills Fork")
    elif warning:  # said with the answer, whichever build that is
        for retuned in (900, 1100):
            assert any(warning in w for w in server._with_own_build(_made(retuned), {**own, "score": 1000})["summary"]["warnings"])
    # theirs can't be compared: nothing is tried
    assert asyncio.run(server._own_supports("its code couldn't be scored", server.get_goal(), None)) == []


def test_improve_starts_from_the_users_code_and_shows_it_beside_the_best():
    # no meta data needed: the user's build is the starting point (this test has none)
    out, own = _own_run()
    assert out["mode"] == {"mode": "improve"} and out["starter"]["keep_skill"] is True
    assert out["request"]["class"] == "Sorceress" and out["request"]["ascendancy"] == "Stormweaver"
    assert out["request"]["skill"] == "Spark" and out["request"]["original"] == {
        "source": "code", "skill": "Spark", "ascendancy": "Stormweaver", "keep_skill": True}
    assert "original=true" in out["next"] and "stays the answer" in out["next"]
    run_id = out["run_id"]
    text = call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "original": True,
                                "build": _var(own, "1000", "Lightning Attunement")}, error=True)
    assert "unchanged" in text
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "1000"},
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i",
                         "build": {**_var(own, "1200", "Lightning Attunement"), "name": "Better"}})
    # Keep my main skill: every concept scores Spark
    arc = {**own, "why": "5000", "main_skill": {"name": "Arc"}}
    assert "built around Spark" in call("add_concept", {"run_id": run_id, "name": "Arc", "idea": "i", "build": arc},
                                        error=True)
    close_pass({"run_id": run_id})
    result = call("tuning_report", {"run_id": run_id})["result"]
    vo = result["vs_original"]
    assert vo["original"] == "your Spark Stormweaver build (re-tuned like-for-like)" and vo["gain"] == "+20%"
    assert vo["original_score"] == 1000 and vo["original_stats"]["combined_dps"] == 1000
    # the original by id, for the card's compare view
    assert call("get_pob_code", {"build_id": vo["original_build_id"]})["pob_code"] == f"code-{own['name']}"
    assert vo["original_build_id"] != result["build_id"]
    links = call("card_build_links", {"build_id": result["build_id"], "compare_with": vo["original_build_id"]})
    assert links["compare_url"].endswith(f"/c/{result['build_id']}/{vo['original_build_id']}")


def test_improve_never_replaces_the_users_build_with_a_worse_one():
    out, own = _own_run()
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "1000"},
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "Worse", "idea": "i",
                         "build": _var(own, "900", "Lightning Attunement")})
    close_pass({"run_id": run_id})
    call("tune_concept", {"run_id": run_id, "concept_id": "c2", "what_changed": "x",
                          "build": _var(own, "950", "Lightning Attunement", "Arcane Surge")})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Mine" and result["score"] == 1000  # the user's build stays the answer
    assert result["vs_original"]["note"] == "no variation beat the original"
    assert "original_build_id" not in result["vs_original"]  # nothing to compare it with


def _made(score, lasts=True, fix=None, name="tuned"):
    """What _optimized has made: a build with its number, whose mana lasts or not."""
    why = None if lasts else f"{tuning.CANT_SUSTAIN}: short"
    summary = {"stats": {"combined_dps": score}, "warnings": [], "playability": {"problems": []},
               **({} if lasts else {"cannot_sustain": why, "unverified": why})}
    return {"build": CandidateBuild.model_validate(build(name, score)), "summary": summary, "score": score,
            "pob_code": f"code-{name}", "changes": ["x"], "runners_up": [], "conditions": [], "sustain_fix": fix,
            "as_imported": 1.0, "xml": f"<{name}/>"}


@pytest.mark.parametrize("own, tried", [
    ((1000, False), [(900, True)]), ((1000, False), [(1200, True)]), ((1000, False), [(1500, False), (1200, True)]),
    ((1000, False), [(1500, False), (900, True)]), ((1000, False), []), ((1000, True), [(1200, True)]), ((1000, True), []),
])
def test_a_variation_replaces_the_users_own_build_when_the_same_retune_would(monkeypatch, own, tried):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)

    def made(most, last, kept=False):
        if kept:  # (the optimizer's second roll: the one that lasts stays first though it costs over the limit)
            return _made(last, fix={"damage_before": most, "damage_after": last, "cost_pct": 1, "changes": [],
                                    "other_version": {"score": most, "sustains": False, "pob_code": "code-most", "build": None}})
        if last is None or (last < most and round(1 - last / most, 3) > tuning.MANA_LOSS_LIMIT):
            return _made(most, False, fix=last and {
                "damage_before": most, "damage_after": last, "over_limit": True, "cost_pct": 1, "changes": [],
                "other_version": {"score": last, "sustains": True, "pob_code": "code-last", "build": None}})
        return _made(last)

    def answer(retuned, *variations):
        run = tuning.Run.new({"mode": "improve"})
        base = server._with_own_build(retuned, _made(*own, name="mine"), [_swapped(*x) for x in tried])
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for v in variations:
            run.add_concept("V", "i", {"boss": "Spark"}, server._attempt(v))
        return run.best()

    for most in (690, 905, 1005, 1210, 1285, 1290, 1400, 1700, 1720, 5000):
        for last in (None, 500, 905, 950, 1300):
            if last and last > most:
                continue
            a = answer(made(most, last))[1]
            c, b = answer(_made(1), made(most, last))
            assert (not a.kept_own, a.score) == (c.name == "V", b.score), (most, last)
            if last and round(1 - last / most, 3) > tuning.MANA_LOSS_LIMIT:
                a = answer(made(most, last, kept=True))[1]
                c, b = answer(_made(1), made(most, last, kept=True))
                assert (not a.kept_own, a.score) == (c.name == "V", b.score), (most, last, "kept")


def test_a_retune_kept_for_its_mana_isnt_put_before_a_build_far_stronger_than_it(monkeypatch):
    # theirs deals 730,000 and its mana doesn't last; the re-tune shown lasts at 505,608, 30.7% under it. The 748,969 beside
    # that one doesn't put it before theirs
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    fix = {"damage_before": 748_969, "damage_after": 505_608, "cost_pct": 32.5, "changes": [],
           "other_version": {"score": 748_969, "sustains": False, "pob_code": "code-most", "build": None}}
    out = server._with_own_build(_made(505_608, fix=fix), _made(730_000, False, name="mine"))
    assert out["kept_own"] and out["score"] == 730_000 and out["sustain_fix"]["other_version"]["score"] == 505_608
    # when theirs lasts, theirs goes before both, and the stronger one is shown beside it
    fix = {"damage_before": 1400, "damage_after": 480, "cost_pct": 65.7, "changes": [],
           "other_version": {"score": 1400, "sustains": False, "pob_code": "code-most", "build": None}}
    out = server._with_own_build(_made(480, fix=fix), _made(500, name="mine"))
    assert out["score"] == 500 and out["sustain_fix"]["other_version"]["score"] == 1400


def test_a_retune_kept_for_its_mana_goes_first_within_the_limit_of_theirs(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    fix = {"damage_before": 748_969, "damage_after": 505_608, "cost_pct": 32.5, "changes": [],
           "other_version": {"score": 748_969, "sustains": False, "pob_code": "code-most", "build": None}}
    assert server._with_own_build(_made(505_608, fix=fix), _made(720_000, False, name="mine"))["score"] == 505_608


def test_a_much_stronger_variation_has_the_users_lasting_version_beside_it(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)

    def report(*variations, retuned=None, tried=((900, True),)):
        run = tuning.Run.new({"mode": "improve"})
        base = server._with_own_build(retuned or _made(500), _made(1000, False, name="mine"), [_swapped(*x) for x in tried])
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for i, v in enumerate(variations):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, server._attempt(v))
        server._runs().save(run)
        return call("tuning_report", {"run_id": run.id})

    out = report(_made(5000, False))
    r = out["result"]
    assert r["score"] == 5000 and r["other_version"]["score"] == 900 and r["other_version"]["sustains"]
    assert r["other_version"]["what"].startswith("your own build with other supports")
    assert "82% less Boss DPS (900)" in r["sustain_fix"] and "your own build with other supports (900" in r["unverified"]
    assert "own_supports" not in r  # (that's the version beside it)
    row = next(c for c in out["concepts"] if c["outcome"] == "answer")
    assert row["picked_because"] == "your own version whose mana lasts, shown beside this one, deals over 30% less"
    assert not any("can't win" in x["text"] for x in row["tags"])
    # theirs that lasts is beside a stronger one of theirs: it goes beside the variation that beats both
    for tried, lasting in (([(1500, False), (900, True)], 900), ([(695, True)], 695)):
        r = report(_made(5000, False), tried=tried)["result"]
        assert r["score"] == 5000 and r["other_version"]["score"] == lasting and f"({lasting} Boss DPS)" in r["unverified"]
        assert server.pobcode.decode(server.Path(r["other_version"]["code_file"]).expanduser().read_text().strip()) == f"<swapped{lasting}/>"
    # over the re-tuned build that leads theirs, too: theirs stays beside it
    r = report(_made(6000, False), retuned=_made(5000, False))["result"]
    assert r["score"] == 6000 and r["other_version"]["score"] == 900
    # within 30%, theirs stays first
    assert report(_made(1285, False))["result"]["score"] == 900
    # the strongest whose mana lasts is what's beside it, from over 1% above theirs
    assert report(_made(5000, False), _made(905))["result"]["other_version"]["score"] == 900
    for rows in ([_made(5000, False), _made(912)], [_made(912), _made(5000, False)]):
        out = report(*rows)
        r, name = out["result"], next(c["name"] for c in out["concepts"] if c["best_so_far"] == 912).split(": ")[-1]
        assert r["score"] == 5000 and r["other_version"]["score"] == 912
        assert r["other_version"]["what"] == f"{name} (another build here), which pays for its mana"
        assert "81.8% less Boss DPS (912)" in r["sustain_fix"] and f"{name} (another build here), has mana" in r["unverified"]
        row = next(c for c in out["concepts"] if c["outcome"] == "answer")
        assert row["picked_because"] == ("the strongest build here whose mana lasts, shown beside this one, deals over 30% less")
        assert not out.get("unverified_rivals")
    # it goes first itself when it's at most 30% behind
    r = report(_made(5000, False), _made(3500))
    assert r["result"]["score"] == 3500 and [x["score"] for x in r["unverified_rivals"]] == [5000]
    assert report(_made(5000, False), _made(3490))["result"]["score"] == 5000
    # the same whichever of theirs leads, and for a stronger build with a version of its own that lasts
    for tried in ([(1500, False), (900, True)], [(695, True)], []):
        r = report(_made(5000, False), _made(1300), tried=tried)["result"]
        assert r["score"] == 5000 and r["other_version"]["score"] == 1300
    fix = {"damage_before": 5000, "damage_after": 950, "over_limit": True, "cost_pct": 81, "changes": [], "summary": "s",
           "other_version": {"what": "x", "score": 950, "sustains": True, "pob_code": "code-paid", "build": None}}
    r = report(_made(5000, False, fix=fix), _made(1300))["result"]
    assert r["score"] == 5000 and r["other_version"]["score"] == 1300
    assert report(_made(5000, False, fix=fix), _made(930))["result"]["other_version"]["score"] == 950
    # the re-tuned version of theirs that lasts is beside it too
    r = report(_made(5000, False), retuned=_made(880), tried=[(1500, False), (690, True)])["result"]
    assert r["score"] == 5000 and r["other_version"]["score"] == 880 and "as re-tuned here" in r["other_version"]["what"]


def test_the_users_own_version_that_lasts_stays_in_reach_when_another_build_is_beside_the_answer(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)

    def report(tried, *variations):
        run = tuning.Run.new({"mode": "improve"})
        base = server._with_own_build(_made(500), _made(1000, False, name="mine"), [_swapped(*x) for x in tried])
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for i, v in enumerate(variations):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, server._attempt(v))
        server._runs().save(run)
        return call("tuning_report", {"run_id": run.id})["result"]

    both, code = [(1500, False), (900, True)], lambda r: server.pobcode.decode(server.Path(r["code_file"]).expanduser().read_text().strip())
    # their own build is the answer, or a variation, with another build beside it
    for r, first, lasting in ((report(both, _made(1007)), 1500, 900), (report([(600, True)], _made(657)), 1000, 600),
                              (report(both, _made(5000, False), _made(917)), 5000, 900)):
        assert r["score"] == first and r["other_version"]["score"] > lasting
        assert r["own_lasting"]["score"] == lasting and code(r["own_lasting"]) == f"<swapped{lasting}/>"
        assert f"change Fork -> Elemental Focus on its main skill, Spark. It then deals {lasting} Boss DPS" in r["own_lasting"]["summary"]
        assert "on your build as you gave it" in r["own_lasting"]["summary"]
    # never twice: it's beside the answer, in the note on better supports, or the answer itself
    assert "own_lasting" not in report(both, _made(5000, False))
    r = report([(900, True)], _made(5000, False), _made(917))
    assert r["own_supports"]["score"] == 900 and "own_lasting" not in r
    assert "own_lasting" not in report([(900, True)])
    # a re-tuned build that lasts, beside theirs that doesn't, is never taken for theirs
    for tried in ([], [(1100, False)]):
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(
            server._with_own_build(_made(880), _made(1000, False, name="mine"), [_swapped(*x) for x in tried])), baseline=True)
        assert run.baseline().best.score == 880 and run.own_lasting() is None
        run.add_concept("V", "i", {"boss": "Spark"}, server._attempt(_made(5000, False)))
        beside = server._lasting_beside(run, run.best()[1])
        assert beside["whose"] == "your build as re-tuned here" and beside["other_version"]["pob_code"] == "code-tuned"
        run.concepts[1].attempts[0] = server._attempt(_made(885))
        assert run.best()[1].score == 885  # (no margin between two builds made here)
    # a run saved before the number of theirs was kept still knows it
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(
        server._with_own_build(_made(5000, False), _made(1000, False, name="mine"), [_swapped(900)])), baseline=True)
    for k in ("lasting", "most", "lasting_set"):
        run.baseline().best.as_given.pop(k)
    assert run.own_lasting() == 900


def test_rounds_and_prices_follow_the_number_a_build_is_picked_by(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)

    def paid(most, last):
        return _made(most, False, fix={"damage_before": most, "damage_after": last, "over_limit": True, "cost_pct": 50,
                                       "changes": [], "summary": "s", "other_version": {
                                           "what": "x", "score": last, "sustains": True, "pob_code": f"c{last}", "build": None}})

    def run_with(*variations, theirs=900, retuned=None):
        run = tuning.Run.new({"mode": "improve"})
        base = server._with_own_build(retuned or _made(500), _made(1000, False, name="mine"), [_swapped(theirs)])
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for i, v in enumerate(variations):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, server._attempt(v))
        return run

    for then, best, gain in ((paid(20000, 980), 20000, 3.0), (paid(4000, 2000), 5000, -0.2), (_made(3400), 5000, None)):
        run = run_with(paid(5000, 950), _made(600), _made(610))
        run.close_first_pass()
        run.concepts[1].status = tuning.KEPT
        out = run.record_round("c2", server._attempt(then))
        assert out["best_so_far"] == best and (gain is None or out["gain"] == pytest.approx(gain))
        assert out["verdict"].startswith("keep going (+") == (best == 20000)
    # a fraction in their number changes nothing
    for theirs in (900, 900.04, 900.06):
        run = run_with(theirs=theirs, retuned=_made(4500, False))
        assert run.best()[1].score == 4500 and "your own version whose mana lasts" in server._picked_because(run, (*run.best(), None))
    monkeypatch.setattr(metagame, "cost_tiebreak", lambda a, b, snapshot: {"cheaper": "b", "note": "cheaper"})
    usable = metagame.Availability(object(), "", "ok")
    for rows in ((_made(5000, False), paid(4900, 800)), (paid(5000, 950), _made(4900, False))):
        assert server._answer(run_with(*rows), usable)[1].score == 4900
    # (one whose mana may not last isn't picked for its price over a build that lasts and is within 30% of it)
    assert server._answer(run_with(_made(1000), paid(1400, 960)), usable)[1].score == 1000
    # one that leads by the 30% rule says so, whatever its own version that lasts
    run = run_with(paid(5000, 905))
    assert "its own version whose mana lasts, shown beside this one, deals over 30% less" == server._picked_because(run, (*run.best(), None))
    assert "The version beside it, its own, has mana that lasts (905 Boss DPS)" in server._why_unverified_won(run.best()[1], run)


def test_a_build_that_lasts_still_goes_first_when_the_pasted_ones_mana_does(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    for retuned, lasting in ((_made(500), 1300), (_made(1200), 1300), (_made(500), None)):
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(
            server._with_own_build(retuned, _made(1000, name="mine"))), baseline=True)
        for x in (_made(5000, False), *([_made(lasting)] if lasting else [])):
            run.add_concept("V", "i", {"boss": "Spark"}, server._attempt(x))
        assert run.best()[1].score == (lasting or 1000) and server._lasting_beside(run, run.best()[1]) is None


def test_a_cheaper_build_never_goes_first_where_it_may_not(monkeypatch):
    # its price can't make up for a number that isn't comparable, or for losing to the user's own build
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    monkeypatch.setattr(metagame, "cost_tiebreak", lambda a, b, snapshot: {"cheaper": "b", "note": "cheaper"})
    usable = metagame.Availability(object(), "", "ok")
    odd = _made(4900)
    odd["summary"]["unverified"] = "part of its cost isn't counted"
    for retuned, rows, wins in ((_made(500), [_made(5000, False), odd], 5000),
                                (_made(4950, False), [_made(5000, False), _made(4900, False)], 5000),
                                (_made(500), [_made(1300, False), _made(1280, False)], 1300),
                                (_made(500), [_made(5000, False), _made(3550), _made(3450)], 3550),
                                (_made(500), [_made(5000, False), _made(4900, False)], 4900)):
        run = tuning.Run.new({"mode": "improve"})
        base = server._with_own_build(retuned, _made(1000, False, name="mine"), [_swapped(900)])
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for i, v in enumerate(rows):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, server._attempt(v))
        assert server._answer(run, usable)[1].score == wins


def test_tuning_rounds_are_judged_by_what_may_go_before_the_users_own_build(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)

    def rounds(first, second):
        run = tuning.Run.new({"mode": "improve"})
        base = server._with_own_build(_made(500), _made(1000, False, name="mine"), [_swapped(900)])
        run.add_concept("Mine", "i", {"boss": "Spark"}, server._attempt(base), baseline=True)
        for i, v in enumerate((first, _made(600), _made(610))):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, server._attempt(v))
        run.close_first_pass()
        run.concepts[1].status = tuning.KEPT
        return run.record_round("c2", server._attempt(second)), run.best_of(run.concepts[1]).score

    odd = lambda score: {**(m := _made(score)), "summary": {**m["summary"], "unverified": "its cost isn't counted"}}  # noqa: E731
    out, best = rounds(odd(8000), _made(5000, False))
    assert best == 5000 and out["verdict"].startswith("keep going") and "unchanged" not in out["verdict"]
    out, best = rounds(_made(1700, False), odd(5200))
    assert best == 1700 and "best so far unchanged" in out["verdict"] and out["gain"] <= 0


def test_improve_keeps_the_users_own_build_when_the_retune_is_weaker(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    own = lambda *a: _made(*a, name="mine")  # noqa: E731
    pick = server._with_own_build
    # weaker or equal: theirs, unchanged, and what the re-tune scored
    for retuned in (900, 1000):
        out = pick(_made(retuned), own(1000))
        assert (out["build"].name, out["score"], out["changes"]) == ("mine", 1000, [])
        assert out["kept_own"]["re_tuned"] == retuned and out["kept_own"]["stats"] == {"combined_dps": retuned} and out["as_imported"] is None and out["sustain_fix"] is None
        attempt = server._attempt(out)
        assert "your own build, its gear, gems and tree unchanged, scored against this run's boss: 1,000" in server._kept_own_text(attempt)
    better = _made(1100)
    won = pick(better, own(1000))
    # the re-tuned one, with theirs as they gave it beside it: what the gain is counted from
    assert {k: v for k, v in won.items() if k != "as_given"} == better
    assert (won["as_given"]["score"], won["as_given"]["pob_code"]) == (1000, server.pobcode.encode("<mine/>"))
    # the mana rule is the optimizer's: a version that pays for its mana wins unless that costs over 30%
    paid = pick(_made(750), own(1000, False))
    assert paid["build"].name == "tuned" and "kept_own" not in paid
    assert paid["sustain_fix"]["cost_pct"] == 25 and paid["sustain_fix"]["other_version"]["score"] == 1000
    assert "your own build, as it came" in paid["sustain_fix"]["other_version"]["what"]
    kept = pick(_made(650), own(1000, False))
    assert kept["build"].name == "mine" and kept["sustain_fix"]["over_limit"] is True
    assert kept["sustain_fix"]["other_version"]["pob_code"] == "code-tuned"
    # neither lasts: the stronger one
    assert pick(_made(900, False), own(1000, False))["build"].name == "mine"
    # theirs lasts and the re-tune doesn't
    lasting = server._attempt(pick(_made(1200, False), own(1000)))
    assert lasting.build["name"] == "mine" and "scored 1,200, but its mana may not last" in server._kept_own_text(lasting)
    # only Spirit may be short on theirs: any other playability problem and it isn't used, which is said
    unplayable = own(1000)
    unplayable["summary"]["playability"]["problems"] = [{"kind": "attributes", "text": "it needs 157 intelligence"}]
    out = pick(_made(900), unplayable)
    assert out["build"].name == "tuned" and "157 intelligence" in out["summary"]["warnings"][-1]
    # a number of theirs that isn't comparable never replaces a comparable one
    unsure = own(1000)
    unsure["summary"]["unverified"] = "it spends charges"
    assert pick(_made(900), unsure)["build"].name == "tuned"
    lua = (Path(server.__file__).parent / "lua" / "optimizer.lua").read_text()
    assert f"M.SUSTAIN_MAX_LOSS = {server.MANA_LOSS_LIMIT}\n" in lua
    assert f"M.SWAP_WORTH = {tuning.WORTH_CHANGING}\n" in lua


def test_improve_scores_the_code_as_the_user_gave_it():
    out, own = _own_run()
    call("add_concept", {"run_id": out["run_id"], "name": "Mine", "idea": "i", "build": {**own, "why": "1000"},
                         "original": True})
    call("add_concept", {"run_id": out["run_id"], "name": "B", "idea": "i",
                         "build": _var(own, "900", "Lightning Attunement")})
    assert [c["own_code"] for c in CALLS] == [SAMPLE_CODE.strip(), None]
    assert "original_code" not in json.dumps(out)


def test_improve_from_a_stored_code_scores_that_code_too():
    # the Start wizard passes the user's code by its id
    bid = server._builds().put(EXAMPLE_CODE)
    out = call("start_tuning_run", {"mode": "improve", "build_id": bid})
    assert server._runs().load(out["run_id"]).original_code == EXAMPLE_CODE.strip()


def test_a_kept_original_doesnt_raise_the_first_pass_cut():
    # its own gear is outside the engine's gear rules: a variation is cut against the re-tuned original
    run = tuning.Run.new({"mode": "improve"})
    attempt = lambda s, **kw: tuning.Attempt(round=0, score=s, stats={}, **kw)  # noqa: E731
    run.add_concept("Mine", "i", {"boss": "Spark"}, attempt(5000, kept_own={"re_tuned": 1000}), baseline=True)
    for name in ("A", "B"):
        run.add_concept(name, "i", {"boss": "Spark"}, attempt(900))
    run.close_first_pass()
    assert [c.status for c in run.concepts] == ["baseline", "kept", "kept"]
    assert run.best()[0].name == "Mine"
    assert tuning.Run.from_json(run.to_json()).concepts[0].attempts[0].kept_own == {"re_tuned": 1000}


def test_a_much_weaker_variation_never_replaces_the_users_own_build():
    # theirs (13.5M) can't pay for its mana; variations that can must be within the mana rule's 30% of it
    def run_with(*scores, retuned_fix=None):
        run = tuning.Run.new({"mode": "improve"})
        why = f"{tuning.CANT_SUSTAIN}: short"
        run.add_concept("Mine", "i", {"boss": "Spark"}, tuning.Attempt(
            round=0, score=13_500_000, stats={}, unverified=why, kept_own={"re_tuned": 6_090_000},
            sustain_fix=retuned_fix), baseline=True)
        for i, (s, lasts) in enumerate(scores):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, tuning.Attempt(
                round=0, score=s, stats={}, unverified=None if lasts else why))
        run.close_first_pass()
        return run

    fix = {"over_limit": True, "damage_before": 13_500_000, "damage_after": 6_090_000}
    for f in (None, fix):
        run = run_with((6_500_000, True), retuned_fix=f)
        assert run.best()[0].name == "Mine"
        assert run_with((10_000_000, True), retuned_fix=f).best()[0].name == "V0"
        assert run_with((14_000_000, False), retuned_fix=f).best()[0].name == "V0"
        assert run_with((13_000_000, False), retuned_fix=f).best()[0].name == "Mine"
        # a weak version whose mana lasts doesn't hide a stronger one
        hidden = run_with((6_500_000, True), (14_000_000, False), retuned_fix=f)
        assert hidden.best()[0].name == "V1"
        assert "whose mana lasts, shown beside this one, deals over 30% less" in server._picked_because(
            hidden, (*hidden.best(), None))
        # a number that isn't comparable for another reason never replaces theirs
        hidden.concepts[2].attempts[0].unverified = "it spends charges"
        assert hidden.best()[0].name == "Mine"
    # nor does a stronger one lose for having a weak version that pays for its mana
    both = run_with((15_000_000, False))
    both.concepts[1].attempts[0].sustain_fix = {"over_limit": True, "damage_before": 15e6, "damage_after": 9e6}
    assert both.best()[0].name == "V0"
    assert "your own build" in server._picked_because(run, (*run.best(), None))
    # and the gain is against their build, never against its re-tuned copy
    this, that, compared = server._like_for_like(run.concepts[1].best, run.concepts[0].best)
    assert (this, that) == (6_500_000, 13_500_000) and "most damaging" in compared


def test_a_weaker_round_never_hides_a_concepts_stronger_one_behind_the_users_build():
    why = f"{tuning.CANT_SUSTAIN}: short"

    def made(score, lasts):
        return tuning.Attempt(round=0, score=score, stats={}, unverified=None if lasts else why)

    def run_with(score, lasts):
        run = tuning.Run.new({"mode": "improve"})
        mine = made(13_500_000, False)
        mine.kept_own = {"re_tuned": 6_090_000}
        run.add_concept("Mine", "i", {"boss": "Spark"}, mine, baseline=True)
        run.add_concept("V", "i", {"boss": "Spark"}, made(score, lasts))
        run.add_concept("W", "i", {"boss": "Spark"}, made(6_400_000, True))
        run.close_first_pass()
        run.concepts[1].status = tuning.KEPT
        return run

    # a round whose mana lasts, but that's too weak to replace theirs: the stronger first pass stays the answer
    run = run_with(14_500_000, False)
    assert run.leader().name == "V"  # not W, which can't be the answer
    out = run.record_round("c2", made(6_500_000, True))
    assert out["best_so_far"] == 14_500_000 and out["gain"] < 0 and "best so far unchanged" in out["verdict"]
    concept, best = run.best()
    assert (concept.name, best.score) == ("V", 14_500_000)
    assert next(r for r in run.standings() if r["concept_id"] == "c2")["best_so_far"] == 14_500_000
    assert "over 30% less" in server._none_counted(run)
    # one that costs at most 30% of the strongest does replace it: progress, whatever the number
    out = run.record_round("c2", made(10_200_000, True))
    assert out["best_so_far"] == 10_200_000 and out["gain"] is None and run.best()[1].score == 10_200_000
    # and a first pass that can't be the answer gives way to a round that can
    run = run_with(6_500_000, True)
    assert run.best()[0].name == "Mine"
    out = run.record_round("c2", made(14_500_000, False))
    assert out["best_so_far"] == 14_500_000 and out["gain"] is None and out["verdict"] == "keep going"
    assert run.best()[1].score == 14_500_000

    # a build whose version that pays for its mana is too weak counts by its most damaging one
    def over(score, paid):
        a = made(score, False)
        a.sustain_fix = {"over_limit": True, "damage_before": score, "damage_after": paid}
        return a

    run = run_with(9_000_000, True)
    out = run.record_round("c2", over(14_500_000, 6_000_000))
    assert out["verdict"] == "keep going" and out["best_so_far"] == run.best()[1].score == 14_500_000
    out = run.record_round("c2", made(8_000_000, True))  # more than the 6M, but it can't be the answer
    assert out["gain"] == 0 or out["gain"] < 0
    assert "can't replace your own build" in out["verdict"] and out["best_so_far"] == 14_500_000
    out = run.record_round("c2", made(20_000_000, False))  # not hidden by the 6M
    assert out["best_so_far"] == run.best()[1].score == 20_000_000 and out["gain"] > 0.3
    run = run_with(14_000_000, False)
    run.concepts[1].attempts[0] = over(14_000_000, 3_000_000)
    run.concepts[2].attempts[0] = made(20_000_000, False)
    assert run.best()[0].name == "W"
    run.concepts[2].attempts[0] = made(1_000, False)
    answer = (*run.best(), None)
    assert answer[0].name == "V" and "over 30% less" in server._picked_because(run, answer)
    assert "was picked by" not in server._why_unverified_won(answer[1], run)
    # what the report says beside it goes by the same numbers
    spends = made(20_000_000, False)
    spends.unverified = "it spends charges"
    run.concepts[2].attempts[0] = spends
    assert run.best()[0].name == "V" and run.unverified_rivals() == []
    assert "isn't comparable" in server._run_hint(run, spends)
    assert "can't replace" not in server._run_hint(run, spends) and "replaces the user's own" not in server._run_hint(run, spends)
    run.concepts[2].attempts[0] = over(13_600_000, 9_000_000)
    assert server._standing(run, run.concepts[2], run.concepts[2].attempts[0], answer) == (
        "Runner-up: 97% of the answer's Boss DPS")
    assert "at most 30% less" in server._run_hint(run, run.concepts[2].attempts[0])
    # an alternative isn't offered on a number whose mana isn't paid for
    run.concepts[1].attempts[0] = made(10_000_000, True)
    run.concepts[2].alternative, run.concepts[2].attempts[0] = True, over(20_000_000, 3_000_000)
    row = run.alternatives()[0]
    assert not row["offered"] and "its mana may not sustain" in row["note"]
    run.concepts[2].attempts[0] = made(20_000_000, True)
    assert run.alternatives()[0]["offered"]
    # a stronger round that isn't comparable for another reason is told that reason
    run = run_with(14_500_000, False)
    verdict = run.record_round("c2", spends)["verdict"]
    assert "it spends charges" in verdict and "can't replace" not in verdict
    # theirs beside a re-tuned version whose mana lasts: never "none has mana that lasts"
    run = run_with(6_500_000, False)
    run.concepts[2].attempts[0] = made(1_000, False)
    mine = run.concepts[0].attempts[0]
    assert "none has mana that lasts" in server._why_unverified_won(mine, run)
    mine.sustain_fix = {"over_limit": True, "damage_before": 13_500_000, "damage_after": 6_090_000}
    assert "over 30% less" in server._why_unverified_won(mine, run)


def test_improve_keeps_a_playable_own_build_over_an_unplayable_retune(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    # stronger, or weaker with mana that lasts: neither can be used, nor can its other version
    fix = {"damage_before": 3000, "damage_after": 2000, "other_version": {"score": 3000, "sustains": True}}
    for score, own in ((2000, _made(1000, name="mine")), (750, _made(1000, False, name="mine"))):
        retuned = _made(score, fix=fix)
        retuned["summary"]["playability"]["problems"] = [{"kind": "attributes", "text": "it needs 157 intelligence"}]
        attempt = server._attempt(server._with_own_build(retuned, own))
        assert attempt.broken is None and attempt.build["name"] == "mine" and attempt.score == 1000
        assert "it wasn't playable (" in server._kept_own_text(attempt) and "157" in server._kept_own_text(attempt)
        # it sets no bar for the variations, and its row doesn't say it was re-tuned
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, attempt, baseline=True)
        run.add_concept("V", "i", {"boss": "Spark"}, tuning.Attempt(round=0, score=100, stats={}))
        run.close_first_pass()  # offers a top-up first
        run.close_first_pass()
        assert run.concepts[1].status == tuning.KEPT
        assert run.concepts[0].reason.startswith("the original: scored once (as you gave it)")


def test_the_users_own_build_never_sets_the_first_pass_bar_with_its_own_gear():
    why = f"{tuning.CANT_SUSTAIN}: short"
    fix = {"over_limit": True, "damage_before": 12e6, "damage_after": 5e6}

    def closed(mine, *scores):
        run = tuning.Run.new({"mode": "improve"})
        run.add_concept("Mine", "i", {"boss": "Spark"}, mine, baseline=True)
        for i, s in enumerate(scores):
            run.add_concept(f"V{i}", "i", {"boss": "Spark"}, tuning.Attempt(round=0, score=s, stats={}))
        run.close_first_pass()
        return run

    # theirs lasts; the re-tuned copy's mana doesn't, and its version that pays for it is the bar
    kept = tuning.Attempt(round=0, score=10e6, stats={}, kept_own={"re_tuned": 12e6, "unverified": why, "sustain_fix": fix})
    run = closed(kept, 4.9e6, 4.5e6, 2.4e6)
    assert [c.status for c in run.concepts[1:3]] == [tuning.KEPT] * 2
    # the drop says whose number the bar is
    assert run.concepts[3].status == tuning.DROPPED and "your own build's re-tuned 5,000,000" in run.concepts[3].reason
    # the same when theirs is only shown beside the re-tuned one
    beside = tuning.Attempt(round=0, score=20e6, stats={}, unverified=why, sustain_fix={
        "over_limit": True, "damage_before": 20e6, "damage_after": 10e6,
        "re_tuned_fix": {"over_limit": True, "damage_before": 20e6, "damage_after": 9e6}})
    assert closed(beside, 4.9e6, 4.8e6).concepts[1].status == tuning.KEPT


def test_the_users_own_build_beside_the_answer_has_one_number(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    out = server._with_own_build(_made(750), _made(1000, False, name="mine"))
    assert out["as_imported"] is None and out["sustain_fix"]["re_tuned_fix"] is None
    same = server._with_own_build(_made(1000), _made(1000, False, name="mine"))["sustain_fix"]["summary"]
    assert "deals as much (1,000)" in same and "less Boss DPS" not in same
    # the 30% limit is rounded the same way for a variation as for the re-tuned build
    run = tuning.Run.new({"mode": "improve"})
    mine = server._attempt(server._with_own_build(_made(500), _made(100_000, False, name="mine")))
    run.add_concept("Mine", "i", {"boss": "Spark"}, mine, baseline=True)
    for score, may in ((69_960, True), (69_900, False)):
        assert run.may_replace_own(tuning.Attempt(round=0, score=score, stats={})) is may
        assert ("kept_own" not in server._with_own_build(_made(score), _made(100_000, False, name="mine"))) is may
    hint = server._run_hint(run, mine)
    assert "another replaces it only if it's over 1% stronger" in hint and "can't be the answer" not in hint


def test_a_full_channel_says_what_it_assumes():
    raw = {**CONVERTED, "perUse": {"damage": 100, "rate": 0.4, "source": "full channel", "fullChannel": {
        "stages": 10, "release": 0.6, "channelTime": 1.9, "oneStage": 12.0, "shortest": 15.0, "shortestStages": 2, "pobPerUse": 20.0, "pobStages": 1}}}
    split = server._damage_split(raw)
    assert split["full_channel"]["one_stage"] == 12 and split["full_channel"]["path_of_building"] == {
        "damage_per_use": 20.0, "stages": 1}
    tags = server._tags(SimpleNamespace(unverified=None, resource_note=None, main_not_modelled=None, damage_split=split))
    assert [t["label"] for t in tags] == ["Converted", "Full channels"]
    assert tags[1]["text"] == (
        "Assumes full 10-stage Channels back to back (1.90 s each), never interrupted, and 0.6 s for each release, "
        "which is our assumption (Path of Building doesn't count it). We also assume the release costs no mana. "
        "Releasing at one stage every time: 12 a second; at the 2 stages Path of Building's shortest Channel "
        "already reaches: 15 a second; Path of Building's own number: 20 a use at 1 stage, without its burning (the build's code is saved at full stages).")
    # what grows while channelling (Burgeon) says the seconds it counts, and which setting that replaced
    channel = raw["perUse"]["fullChannel"]
    grown = server._full_channel({**channel, "countedSeconds": 1, "settingSeconds": 0})
    assert grown["channelling_seconds_counted"] == 1 and "in whole seconds as Path of Building does (1 second). " in grown["text"]
    assert "(1 second, in place of the 4 set in the build)" in server._full_channel(
        {**channel, "countedSeconds": 1, "settingSeconds": 4})["text"]
    assert server._full_channel(None) is None and server._full_channel({"stages": 10}) is None


def test_improve_with_change_anything_lets_the_main_skill_change():
    out, own = _own_run(keep_skill=False)
    assert out["request"]["skill"] is None and out["request"]["original"]["keep_skill"] is False
    assert "the main skill too" in out["next"]
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "1000"},
                         "original": True})
    arc = {**own, "why": "1300", "main_skill": {"name": "Arc"}}
    assert call("add_concept", {"run_id": run_id, "name": "Arc", "idea": "i", "build": arc})["verdict"].startswith(
        "scored")
    other = {**own, "why": "1300", "class": "Witch", "ascendancy": None}
    assert "this run is for a Sorceress" in call("add_concept", {"run_id": run_id, "name": "W", "idea": "i",
                                                                 "build": other}, error=True)


def test_improve_with_change_anything_and_a_named_skill_moves_the_build_to_it():
    # "change anything, but try Arc": the user's Spark build is still the yardstick, the variations use Arc
    out, own = _own_run(keep_skill=False, skill="Arc")
    assert out["request"]["skill"] == "Arc" and own["main_skill"]["name"] == "Spark"
    run_id = out["run_id"]
    assert call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "1000"},
                                "original": True})["verdict"].startswith("scored as the original")
    spark = {**own, "why": "1300", "name": "Spark again"}
    assert "built around Arc" in call("add_concept", {"run_id": run_id, "name": "S", "idea": "i", "build": spark},
                                      error=True)
    arc = {**own, "why": "1300", "main_skill": {"name": "Arc"}}
    assert call("add_concept", {"run_id": run_id, "name": "Arc", "idea": "i", "build": arc})["verdict"].startswith(
        "scored")
    # keeping the skill, the build's own skill is the run's, whatever was named
    assert _own_run(skill="Arc")[0]["request"]["skill"] == "Spark"


def test_improve_from_a_described_build():
    described = build("Mine", 1000)
    out = call("start_tuning_run", {"mode": "improve", "original_build": described})
    assert out["request"]["original"]["source"] == "description" and out["starter"]["build"]["name"] == "Mine"
    assert out["starter"]["import_warnings"] == []
    call("add_concept", {"run_id": out["run_id"], "name": "Mine", "idea": "i", "build": described, "original": True})


def test_improve_keeps_the_ascendancy_but_lets_a_build_without_one_gain_one():
    plain = build("Mine", 1000, ascendancy=None)
    out = call("start_tuning_run", {"mode": "improve", "original_build": plain})
    assert out["request"]["class"] == "Sorceress" and out["request"]["ascendancy"] is None
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": plain, "original": True})
    assert call("add_concept", {"run_id": run_id, "name": "Chrono", "idea": "i",
                                "build": build("Chrono", 1200, ascendancy="Chronomancer")})["verdict"].startswith("scored")
    out = call("start_tuning_run", {"mode": "improve", "original_build": build("Mine", 1000)})
    assert "this run is for Stormweaver" in call("add_concept", {
        "run_id": out["run_id"], "name": "Chrono", "idea": "i", "build": build("Chrono", 1200, ascendancy="Chronomancer")},
        error=True)


def test_improve_needs_exactly_one_build_and_only_takes_one_in_improve_mode():
    text = call("start_tuning_run", {"mode": "improve"}, error=True)
    assert "pob_code" in text and "original_build" in text
    text = call("start_tuning_run", {"mode": "improve", "pob_code": SAMPLE_CODE,
                                     "original_build": build("A", 1)}, error=True)
    assert "one of the three" in text
    assert "only for mode='improve'" in call("start_tuning_run", {"class_name": "Sorceress",
                                                                  "pob_code": SAMPLE_CODE}, error=True)
    assert "couldn't be read" in call("start_tuning_run", {"mode": "improve", "pob_code": "not a code"}, error=True)
    text = call("start_tuning_run", {}, error=True)  # nothing named: the wizard asks, the AI doesn't pick
    assert "class_name is required" in text and "call start_wizard with no answers" in text
    # the original can't change once the run starts: an unrealistic one is refused at the start
    gem21 = build("Mine", 1000, main_skill={"name": "Spark", "level": 21})
    text = call("start_tuning_run", {"mode": "improve", "original_build": gem21}, error=True)
    assert "original_build: not a realistic build" in text and "level 21" in text


def test_improve_never_trades_the_users_build_for_a_cheaper_weaker_one(meta):
    # with price data a build within 5% and cheaper usually wins; never over the user's own build
    mine = build("Mine", 1000, items=[{"unique": "Astramentis"}])
    out = call("start_tuning_run", {"mode": "improve", "original_build": mine})
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": mine, "original": True})
    call("add_concept", {"run_id": run_id, "name": "Cheap", "idea": "i",
                         "build": build("Cheap", 970, items=[{"unique": "Adonia's Ego"}])})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Mine" and "chosen_for_cost" not in result
    # nor when a pricier variation beats it: the cheaper one would score under the user's build
    out = call("start_tuning_run", {"mode": "improve", "original_build": mine})
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": mine, "original": True})
    for name, score, unique in (("Pricey", 1030, "Astramentis"), ("Cheap", 990, "Adonia's Ego")):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i",
                             "build": build(name, score, items=[{"unique": unique}])})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Pricey" and "chosen_for_cost" not in result
    assert result["vs_original"]["gain"].startswith("+")


# --- both weapon sets: Path of Building's Full DPS, for the user's imported build -------------------------

FULL_DPS = {"total": 86.17, "sets": 2, "skills": [{"name": "Frost Bomb", "dps": 59.09, "set": 2},
                                                  {"name": "Spark", "dps": 27.08, "set": 1}]}
# the user's imported build: Spark in set 1, Frost Bomb only in set 2 (both in Full DPS), set 2's own passives
TWO_SETS = {**BASE, "name": "Mine", "why": "1000", "main_skill": {"name": "Spark", "full_dps": True},
            "other_skills": [{"gems": ["Frost Bomb"], "full_dps": True, "weapon_sets": [2]},
                             {"gems": ["Archmage"], "full_dps": False}],
            "passives": [111, 222], "set1_passives": [111], "set2_passives": [41512, 333],
            "items": [{"base": "Withered Wand", "slot": "Weapon 1"}, {"base": "Wooden Club", "slot": "Weapon 1 Swap"}]}


def test_full_dps_is_kept_only_with_two_weapon_sets():
    assert server._full_dps({**FULL_DPS, "sets": 1}) is None
    assert server._full_dps({**FULL_DPS, "total": 0}) is None
    assert server._full_dps(None) is None and server._full_dps({"total": True, "sets": 2}) is None
    full = server._full_dps({**FULL_DPS, "skills": [*FULL_DPS["skills"], "x", {"name": 3, "dps": 1}]})
    assert full["total"] == 86.2 and full["weapon_sets"] == 2
    assert full["skills"] == [{"skill": "Frost Bomb", "dps": 59.1, "weapon_set": 2},
                              {"skill": "Spark", "dps": 27.1, "weapon_set": 1}]
    assert "estimate" in full["note"] and "Boss DPS, the main skill alone, is what builds are ranked by" in full["note"]
    summary = server._summarise({"level": 90, "mainSkill": "Spark", "stats": {"CombinedDPS": 27.08},
                                 "passivePointsUsed": 100, "passivePointsAvailable": 113, "fullDps": FULL_DPS,
                                 "weaponSetPointsUsed": [1, 12], "weaponSetPointsAvailable": 24})
    assert summary["full_dps"]["total"] == 86.2 and summary["stats"]["combined_dps"] == 27.08
    assert summary["weapon_set_points_used"] == [1, 12] and summary["weapon_set_points_available"] == 24
    # a weapon set over its points can't be played as built: no damage shown, Full DPS included
    over = server._no_damage_if_unplayable(server._summarise({"level": 90, "mainSkill": "Spark", "stats": {"CombinedDPS": 27.08},
                              "passivePointsUsed": 100, "passivePointsAvailable": 113, "fullDps": FULL_DPS,
                              "weaponSetPointsUsed": [1, 30], "weaponSetPointsAvailable": 24}))
    assert "full_dps" not in over and "weapon set 2 uses 30" in over["playability"]["problems"][0]["text"]


def _improve(mode="improve", starter=TWO_SETS):
    return SimpleNamespace(request={"mode": mode}, starter_build=server._compact(starter))


def test_an_improve_variation_keeps_the_users_weapon_sets():
    # the variation drops the set-2 skill and set 2's passives and swap weapon, and changes the tree
    variation = CandidateBuild.model_validate({
        **BASE, "name": "V", "why": "1200", "main_skill": {"name": "Spark", "supports": ["Lightning Attunement"]},
        "other_skills": [{"gems": ["Archmage"]}, {"gems": ["Arcane Surge"]}], "passives": [111, 444],
        "items": [{"base": "Withered Wand", "slot": "Weapon 1"}]})
    kept = server._with_starter_sets(_improve(), variation)
    assert kept.two_sets() and kept.main_skill.full_dps is True
    assert kept.main_skill.supports == ["Lightning Attunement"]  # the variation's own changes stay
    groups = {g.gems[0]: g for g in kept.other_skills}
    assert groups["Archmage"].full_dps is False and groups["Arcane Surge"].full_dps is None
    assert groups["Frost Bomb"].weapon_sets == [2] and groups["Frost Bomb"].full_dps is True
    assert kept.set2_passives == [41512, 333]
    assert kept.set1_passives == [111]  # 222 is no longer in its tree
    assert kept.passives == [111, 444]
    assert {i.slot: i.base for i in kept.items} == {"Weapon 1": "Withered Wand", "Weapon 1 Swap": "Wooden Club"}
    # a swap weapon the variation chose itself stays
    own_swap = variation.model_copy(update={"items": [*variation.items, *CandidateBuild.model_validate(
        {**BASE, "items": [{"base": "Plated Mace", "slot": "Weapon 1 Swap"}]}).items]})
    assert {i.slot: i.base for i in server._with_starter_sets(_improve(), own_swap).items}["Weapon 1 Swap"] == \
        "Plated Mace"


def test_weapon_set_data_comes_only_from_the_users_imported_build():
    sent = CandidateBuild.model_validate(TWO_SETS)  # as if the AI wrote it by hand
    # any other mode, or an improve run whose build doesn't use two sets: the build is scored as written, one set
    for run in (_improve("open"), _improve("refine-meta"), _improve(starter={**BASE, "name": "Mine"}),
                SimpleNamespace(request={"mode": "improve"}, starter_build=None)):
        plain = server._with_starter_sets(run, sent)
        assert not plain.two_sets() and plain.set1_passives == [] and plain.set2_passives == []
        assert plain.main_skill.full_dps is None
        assert all(g.full_dps is None and g.weapon_sets is None for g in plain.other_skills)
    # a described build (no code) never has them
    out = call("start_tuning_run", {"mode": "improve", "original_build": TWO_SETS})
    own = out["starter"]["build"]
    assert "set2_passives" not in own and "full_dps" not in own["main_skill"]
    assert all("weapon_sets" not in g and "full_dps" not in g for g in own.get("other_skills", []))


def test_the_users_two_set_build_shows_full_dps_beside_boss_dps(monkeypatch):
    from exalt_engine import pob_import

    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: SimpleNamespace(build=dict(TWO_SETS), warnings=[]))
    seen = []

    async def with_full_dps(b, ctx, label, **kw):
        seen.append(b)
        o = await fake_optimized(b, ctx, label, **kw)
        if b.two_sets():
            o["summary"]["full_dps"] = server._full_dps({**FULL_DPS, "total": float(b.why) * 3})
        return o

    monkeypatch.setattr(server, "_optimized", with_full_dps)
    out = call("start_tuning_run", {"mode": "improve", "pob_code": "code"})
    own, run_id = out["starter"]["build"], out["run_id"]
    assert own["set2_passives"] == [41512, 333]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": own, "original": True})
    plain = {k: v for k, v in own.items() if k not in ("set1_passives", "set2_passives")}
    plain["main_skill"] = {"name": "Spark", "supports": ["Lightning Attunement"]}
    plain["other_skills"] = [{"gems": ["Archmage"]}]
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i", "build": {**plain, "why": "1200"}})
    assert seen[-1].two_sets() and seen[-1].set2_passives == [41512, 333]  # scored with the user's set 2
    close_pass({"run_id": run_id})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Better" and result["score"] == 1200  # ranked on Boss DPS
    assert result["full_dps"]["total"] == 3600 and result["vs_original"]["original_full_dps"] == 3000
    assert "estimate" in result["full_dps"]["note"]


def test_a_popular_build_is_scored_on_one_weapon_set(meta, monkeypatch):
    # refine-meta's starter comes from a PoB code too, but only the user's own build keeps its weapon sets
    async def two_set_starter(code):
        return SimpleNamespace(build={**TWO_SETS, "name": "x", "why": "1000"}, warnings=[])

    monkeypatch.setattr(server, "_import_starter", two_set_starter)
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "refine-meta"})
    assert out["mode"]["mode"] == "refine-meta"
    starter = out["starter"]["build"]
    assert "set1_passives" not in starter and "set2_passives" not in starter
    assert all("weapon_sets" not in g and "full_dps" not in g for g in starter["other_skills"])
    # its original is the starter as given: scored on one set, like its variations
    call("add_concept", {"run_id": out["run_id"], "name": "Original", "idea": "i", "build": starter,
                         "original": True})


def test_a_skill_in_both_weapon_sets_keeps_each_groups_sets():
    # Frost Bomb in each set, with different supports; the variation keeps both groups
    starter = {**TWO_SETS, "other_skills": [
        {"gems": ["Frost Bomb", "Controlled Destruction"], "full_dps": True, "weapon_sets": [1]},
        {"gems": ["Frost Bomb", "Lightning Penetration"], "full_dps": True, "weapon_sets": [2]}]}
    variation = CandidateBuild.model_validate({**BASE, "name": "V", "why": "1", "other_skills": [
        {"gems": ["Frost Bomb", "Lightning Penetration"]}, {"gems": ["Frost Bomb", "Controlled Destruction"]}]})
    kept = server._with_starter_sets(_improve(starter=starter), variation)
    assert [(g.gems[1], g.weapon_sets) for g in kept.other_skills] == [
        ("Lightning Penetration", [2]), ("Controlled Destruction", [1])]
    # changed supports: matched by skill, one starter group each
    changed = CandidateBuild.model_validate({**BASE, "name": "V", "why": "1", "other_skills": [
        {"gems": ["Frost Bomb", "Arcane Surge"]}, {"gems": ["Frost Bomb", "Arcane Surge"]}]})
    kept = server._with_starter_sets(_improve(starter=starter), changed)
    assert [g.weapon_sets for g in kept.other_skills] == [[1], [2]]


# --- the tree jewels an imported build's passives need -----------------------------------------------------

JEWEL = {"jewel": "From Nothing", "of": "Resonance", "socket": 34483}
JEWELLED = {**BASE, "name": "Mine", "why": "1000", "passives": [34483, 111], "path_jewels": [JEWEL]}
OTHER_JEWEL = {"jewel": "Split Personality", "of": "Shadow", "socket": 11753}


def test_a_variation_is_used_in_the_starters_weapon_set():
    on_set_2 = CandidateBuild.model_validate({**BASE, "name": "V", "why": "1", "weapon_set": 2})
    written = CandidateBuild.model_validate({**BASE, "name": "V", "why": "1"})
    starter = {**BASE, "name": "Mine", "why": "1000"}
    for mode in ("improve", "refine-meta"):
        assert server._with_starter_data(_improve(mode, {**starter, "weapon_set": 2}), written).weapon_set == 2
        assert server._with_starter_data(_improve(mode, starter), on_set_2).weapon_set is None
    assert server._with_starter_data(_improve("open", starter), on_set_2).weapon_set is None


def test_a_variation_has_the_starters_path_jewels_and_no_others():
    sent = CandidateBuild.model_validate({**BASE, "name": "V", "why": "1", "path_jewels": [OTHER_JEWEL]})
    dump = lambda b: [j.model_dump() for j in b.path_jewels]  # noqa: E731
    for mode in ("improve", "refine-meta"):
        assert dump(server._with_starter_data(_improve(mode, JEWELLED), sent)) == [JEWEL]
        assert dump(server._with_starter_data(_improve(mode, {**BASE, "name": "Mine"}), sent)) == []
    assert dump(server._with_starter_data(_improve("open", JEWELLED), sent)) == []
    # beside weapon-set data (improve only)
    both = {**TWO_SETS, "path_jewels": [JEWEL]}
    kept = server._with_starter_data(_improve(starter=both), sent)
    assert dump(kept) == [JEWEL] and kept.two_sets()
    kept = server._with_starter_data(_improve("refine-meta", both), sent)
    assert dump(kept) == [JEWEL] and not kept.two_sets()


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_a_run_keeps_the_starters_path_jewels_all_the_way(meta, monkeypatch, mode):
    from exalt_engine import pob_import

    starter = SimpleNamespace(build=dict(JEWELLED), warnings=[])

    async def popular(code):
        return starter

    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: starter)
    monkeypatch.setattr(server, "_import_starter", popular)
    seen = []
    note = server.playability.path_jewel_note(JEWEL)

    async def optimized(b, ctx, label, **kw):
        seen.append(b)
        o = await fake_optimized(b, ctx, label, **kw)
        o["summary"]["warnings"] = [note] if b.path_jewels else []
        return o

    monkeypatch.setattr(server, "_optimized", optimized)
    args = {"pob_code": "code"} if mode == "improve" else {"class_name": "Sorceress"}
    out = call("start_tuning_run", {"mode": mode, **args})
    own, run_id = out["starter"]["build"], out["run_id"]
    assert own["path_jewels"] == [JEWEL]
    call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": own, "original": True})
    plain = {k: v for k, v in own.items() if k != "path_jewels"}
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i", "build": {**plain, "why": "1200"}})
    close_pass({"run_id": run_id})
    call("tune_concept", {"run_id": run_id, "concept_id": "c2", "build": {**plain, "why": "1300"},
                          "what_changed": "supports"})
    assert [[j.jewel for j in b.path_jewels] for b in seen] == [["From Nothing"]] * 3
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Better" and note in result["assumptions"]
    prices = (result.get("unique_prices") or {}).get("bands") or []
    assert "From Nothing" in [p["unique"] for p in prices]  # refine-meta: the user may not own it
    # a build the AI described never has one
    out = call("start_tuning_run", {"mode": "improve", "original_build": JEWELLED})
    assert "path_jewels" not in out["starter"]["build"]


MEGALOMANIAC = {"socket": 34483, "rarity": "UNIQUE", "name": "Megalomaniac", "base": "Diamond", "lines": ["Allocates Echoes"]}


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_a_run_keeps_the_starters_tree_jewels_and_corrupted_gem_all_the_way(meta, monkeypatch, mode):
    from exalt_engine import pob_import

    starter = SimpleNamespace(warnings=[], build={
        **BASE, "name": "Mine", "why": "1000", "passives": [34483, 111], "tree_jewels": [MEGALOMANIAC],
        "main_skill": {"name": "Spark", "level": 20, "quality": 23, "corrupted": 1}})

    async def popular(code):
        return starter

    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: starter)
    monkeypatch.setattr(server, "_import_starter", popular)
    seen = []
    used = "Assumes: 1 tree jewel of the imported build, as rolled there: Megalomaniac"

    async def optimized(b, ctx, label, **kw):
        seen.append(b)
        o = await fake_optimized(b, ctx, label, **kw)
        o["summary"]["warnings"] = [used] if b.tree_jewels else []
        return o

    monkeypatch.setattr(server, "_optimized", optimized)
    args = {"pob_code": "code"} if mode == "improve" else {"class_name": "Sorceress"}
    out = call("start_tuning_run", {"mode": mode, **args})
    own, run_id = out["starter"]["build"], out["run_id"]
    assert own["tree_jewels"][0]["name"] == "Megalomaniac" and own["main_skill"]["corrupted"] == 1
    miscopied = {**own, "tree_jewels": [{**own["tree_jewels"][0], "lines": ["Allocates Something"]}]}
    call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": miscopied, "original": True})
    plain = {**{k: v for k, v in own.items() if k != "tree_jewels"}, "main_skill": {"name": "Spark"}}
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i", "build": {**plain, "why": "1200"}})
    close_pass({"run_id": run_id})
    # a round sent back as the run gave it, 23% quality and all
    call("tune_concept", {"run_id": run_id, "concept_id": "c2", "build": {**own, "why": "1300"}, "what_changed": "supports"})
    assert [(b.tree_jewels[0].lines, b.main_skill.quality, b.main_skill.corrupted) for b in seen] == [
        (["Allocates Echoes"], 23, 1)] * 3
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Better" and used in result["assumptions"]
    prices = (result.get("unique_prices") or {}).get("bands") or []
    assert "Megalomaniac" in [p["unique"] for p in prices]


@pytest.mark.parametrize("mode", ["improve", "refine-meta"])
def test_a_run_keeps_the_starters_catalysts_all_the_way(meta, monkeypatch, mode):
    from exalt_engine import pob_import

    ring = {"base": "Gold Ring", "slot": "Ring 1", "mods": ["30% increased Lightning Damage", "+60 to maximum Life"]}
    own_catalyst = {"slot": "Ring 1", "kind": "Esh's", "quality": 30, "infused": True, "shown": [ring["mods"][0]]}
    starter = SimpleNamespace(warnings=[], build={**BASE, "name": "Mine", "why": "1000", "items": [ring], "catalysts": [own_catalyst]})

    async def popular(code):
        return starter

    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: starter)
    monkeypatch.setattr(server, "_import_starter", popular)
    seen = []
    used = "Assumes: an imported build's catalysts, Esh's 20% (Ring 1)"

    async def optimized(b, ctx, label, **kw):
        seen.append(b)
        o = await fake_optimized(b, ctx, label, **kw)
        o["summary"]["warnings"] = [used] if b.catalysts else []
        return o

    monkeypatch.setattr(server, "_optimized", optimized)
    args = {"pob_code": "code"} if mode == "improve" else {"class_name": "Sorceress"}
    out = call("start_tuning_run", {"mode": mode, **args})
    own, run_id = out["starter"]["build"], out["run_id"]
    bare = {k: v for k, v in own.items() if k != "catalysts"}
    call("add_concept", {"run_id": run_id, "name": "Original", "idea": "i", "build": bare, "original": True})
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i", "build": {**bare, "why": "1200"}})
    other = {**ring, "mods": [ring["mods"][0], "+61 to maximum Life"]}
    call("add_concept", {"run_id": run_id, "name": "Other", "idea": "i", "build": {**bare, "why": "1100", "items": [other]}})
    close_pass({"run_id": run_id})
    # a round that leaves the ring out gets the best build's: the player's own, with its own catalyst
    out = call("tune_concept", {"run_id": run_id, "concept_id": "c2", "what_changed": "supports",
                                "build": {**bare, "why": "1300", "items": []}})
    assert out["filled_from_best"] == ["Ring 1"]
    got = [[c.model_dump(exclude_none=True) for c in b.catalysts] for b in seen]
    kind_only = {k: v for k, v in own_catalyst.items() if k != "infused"}  # (the engine takes the quality down to what the piece allows)
    assert got == [[own_catalyst], [own_catalyst], [kind_only], [own_catalyst]]
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Better" and used in result["assumptions"]


def test_a_refusal_says_when_a_jewel_that_cannot_be_kept_is_why(monkeypatch):
    from exalt_engine import pob_import

    lost = f"{server.PATH_JEWEL_LOST}: Controlled Metamorphosis lets passives be taken without a path to them"
    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: SimpleNamespace(
        build={**BASE, "name": "Mine", "why": "1000"}, warnings=[lost]))
    reason = "the passive tree uses 140 points, but a level 90 character has 113"

    async def refused(b, *a, **kw):
        return server.Attempt(round=0, score=0.0, stats={}, build=b.model_dump(by_alias=True, mode="json"),
                              broken=reason if b.why == "1000" else "no weapon")

    monkeypatch.setattr(server, "_broken_attempt", refused)
    out = call("start_tuning_run", {"mode": "improve", "pob_code": "code"})
    own, run_id = out["starter"]["build"], out["run_id"]
    args = {"run_id": run_id, "name": "Mine", "idea": "i"}
    text = call("add_concept", {**args, "build": own, "original": True}, error=True)
    assert reason in text and "Controlled Metamorphosis" in text
    assert "Metamorphosis" not in call("add_concept", {**args, "build": {**own, "why": "2"}}, error=True)
    # a run that didn't start from the build leaves its jewel out, and says so
    text = call("add_concept", {**args, "run_id": start(), "build": JEWELLED}, error=True)
    assert reason in text and "sent with a From Nothing jewel" in text


def test_a_jewel_only_one_build_needs_counts_in_its_price(meta, monkeypatch):
    # as dear as Astramentis, which costs more than Adonia's Ego: with its jewel, Second isn't the cheaper one
    price = next(u["price"] for u in meta.snapshot["uniques"] if u["name"] == "Astramentis")
    monkeypatch.setitem(meta.snapshot, "uniques", [*meta.snapshot["uniques"], {"name": "From Nothing", "price": price}])
    note = server.playability.path_jewel_note(JEWEL)

    def answer(*jewelled):
        async def optimized(b, ctx, label, **kw):
            o = await fake_optimized(b, ctx, label, **kw)
            o["summary"]["warnings"] = [note] if b.name in jewelled else []
            return o

        monkeypatch.setattr(server, "_optimized", optimized)
        run_id = call("start_tuning_run", {"class_name": "Sorceress", "mode": "open"})["run_id"]
        for name, score, unique in (("Top", 1000, "Astramentis"), ("Second", 970, "Adonia's Ego")):
            call("add_concept", {"run_id": run_id, "name": name, "idea": "i",
                                 "build": build(name, score, items=[{"unique": unique}])})
        return call("tuning_report", {"run_id": run_id})["result"]["concept"]

    assert answer() == "Second"  # the cheaper unique wins within 5%
    assert answer("Second") == "Top"
    assert answer("Top", "Second") == "Second"  # both need it: the price of neither changes


def test_improve_never_swaps_the_best_build_to_save_on_the_users_own_jewel(meta, monkeypatch):
    price = next(u["price"] for u in meta.snapshot["uniques"] if u["name"] == "Astramentis")
    monkeypatch.setitem(meta.snapshot, "uniques", [*meta.snapshot["uniques"], {"name": "From Nothing", "price": price}])
    from exalt_engine import pob_import

    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: SimpleNamespace(
        build={**JEWELLED, "why": "900"}, warnings=[]))

    async def optimized(b, ctx, label, **kw):
        o = await fake_optimized(b, ctx, label, **kw)
        o["summary"]["warnings"] = [server.playability.path_jewel_note(JEWEL)] if 34483 in b.passives else []
        return o

    monkeypatch.setattr(server, "_optimized", optimized)
    out = call("start_tuning_run", {"mode": "improve", "pob_code": "code"})
    own, run_id = out["starter"]["build"], out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": own, "original": True})
    call("add_concept", {"run_id": run_id, "name": "Kept", "idea": "i", "build": {**own, "why": "1000"}})
    call("add_concept", {"run_id": run_id, "name": "Dropped", "idea": "i",
                         "build": {**own, "why": "960", "passives": [111, 222]}})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["concept"] == "Kept" and "chosen_for_cost" not in result


def test_a_scored_build_says_which_path_jewel_it_has_or_lacks():
    raw = {"level": 90, "mainSkill": "Spark", "stats": {}, "passivePointsUsed": 140, "passivePointsAvailable": 113}
    used = server._summarise({**raw, "pathJewels": [{**JEWEL, "equipped": True}]})
    assert server.playability.path_jewel_note(JEWEL) in server._summary_notes(used)["assumptions"]
    assert "socket" not in used["playability"]["problems"][0]["text"]
    unused = server._summarise({**raw, "pathJewels": [{**JEWEL, "equipped": False}]})
    assert "passive 34483" in unused["playability"]["problems"][0]["text"]
    assert not server.playability.needed_jewels(unused["warnings"])


# --- runner-ups: every working concept's own build, to open and to tune further ----------------------------

def _runner_up_run():
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "open"})
    run_id = out["run_id"]
    for name, score in (("Best", 1000), ("Second", 800), ("Weak", 400)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})  # Weak is dropped: under half of the best
    report = call("tuning_report", {"run_id": run_id})
    return run_id, report, {r["name"]: r for r in report["concepts"]}


def test_every_working_concept_gets_its_own_build_but_weak_ones_stay_plain_rows():
    run_id, report, rows = _runner_up_run()
    result = report["result"]
    assert result["concept"] == "Best" and result["score"] == 1000  # the answer doesn't change
    assert rows["Spark: Best"]["build_id"] == result["build_id"]
    second = rows["Spark: Second"]
    assert second["build_id"] and second["build_id"] != result["build_id"]
    assert "build_id" not in rows["Spark: Weak"]  # too weak: dropped in the first pass
    store = server._builds()
    # its notes, for the viewer (the card's labels with them), and the build itself, for Tune this one
    notes = store.get_notes(second["build_id"])
    assert notes["standing"] == "Runner-up: 80% of the answer's Boss DPS"
    assert store.get_build(second["build_id"])["name"] == "Second"
    assert store.get_build(result["build_id"])["name"] == "Best"
    assert "standing" not in result and "baseline" not in result
    answer_notes = store.get_notes(result["build_id"])
    assert answer_notes and "standing" not in answer_notes
    # shown on its own (the card opens it so): where it stands
    alone = call("tuning_report", {"run_id": run_id, "concept_id": second["concept_id"]})["result"]
    assert alone["build_id"] == second["build_id"] and alone["standing"] == notes["standing"]
    assert store.get_notes(second["build_id"])["standing"] == notes["standing"]
    # and the answer's fuller notes (why it was picked...) are left as the run's report wrote them
    assert store.get_notes(result["build_id"]) == answer_notes


def test_a_build_scoring_above_the_answer_is_not_called_a_runner_up():
    run = tuning.Run.new({})
    answer = (SimpleNamespace(), SimpleNamespace(score=1000))
    plain = SimpleNamespace(baseline=False, alternative=False)
    assert server._standing(run, plain, SimpleNamespace(score=800), answer) == "Runner-up: 80% of the answer's Boss DPS"
    assert server._standing(run, plain, SimpleNamespace(score=1300), answer) == (
        "Not picked, though it scores higher: 130% of the answer's Boss DPS (its labels say why)")
    assert server._standing(run, answer[0], SimpleNamespace(score=1000), answer) is None


def test_a_concept_dropped_by_the_ai_or_never_working_gets_no_build():
    run_id, _, rows = _runner_up_run()
    call("drop_concept", {"run_id": run_id, "concept_id": rows["Spark: Second"]["concept_id"], "reason": "dupe"})
    rows = {r["name"]: r for r in call("tuning_report", {"run_id": run_id})["concepts"]}
    assert "build_id" not in rows["Spark: Second"] and rows["Spark: Best"]["build_id"]


def test_tune_this_one_starts_an_improve_run_from_exactly_that_build():
    _, _, rows = _runner_up_run()
    bid = rows["Spark: Second"]["build_id"]
    out = call("start_tuning_run", {"mode": "improve", "build_id": bid})
    assert out["request"]["original"]["source"] == "run" and out["starter"]["build"]["name"] == "Second"
    assert out["request"]["skill"] == "Spark"  # keeping its main skill
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Second", "idea": "i", "build": out["starter"]["build"],
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i",
                         "build": {**_var(out["starter"]["build"], "900", "Lightning Attunement"), "name": "B"}})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_original"]["original"] == "the Spark Stormweaver build you chose to tune (re-tuned like-for-like)"
    # the original is shown, but not offered to tune again
    rows = {r["concept_id"]: r for r in call("tuning_report", {"run_id": run_id})["concepts"]}
    base = next(r for r in rows.values() if r.get("baseline"))
    assert base["build_id"]
    alone = call("tuning_report", {"run_id": run_id, "concept_id": base["concept_id"]})["result"]
    assert alone["baseline"] is True and alone["standing"].startswith("The original (the yardstick): ")


def test_a_build_kept_only_as_its_code_is_imported():
    bid = server._builds().put(SAMPLE_CODE)  # no build beside it (an older one, or the user's own)
    out = call("start_tuning_run", {"mode": "improve", "build_id": bid})
    assert out["request"]["original"]["source"] == "code" and out["starter"]["build"]["main_skill"]["name"] == "Spark"
    assert isinstance(out["starter"]["import_warnings"], list)
    # a kept build that no longer validates (an older version's) is imported from its code too, and is still a run's
    server._builds().build_path(bid).write_text('{"class": "Nope"}', encoding="utf-8")
    out = call("start_tuning_run", {"mode": "improve", "build_id": bid})
    assert out["starter"]["build"]["class"] == "Sorceress" and out["request"]["original"]["source"] == "run"


def test_tune_this_one_needs_a_build_on_this_computer():
    assert "isn't a build id" in call("start_tuning_run", {"mode": "improve", "build_id": "nope"}, error=True)
    text = call("start_tuning_run", {"mode": "improve", "build_id": "b0123456789ab"}, error=True)
    assert "isn't on this computer any more" in text and "pob_code" in text
    bid = server._builds().put(SAMPLE_CODE)
    assert "one of the three" in call("start_tuning_run", {"mode": "improve", "build_id": bid,
                                                           "pob_code": SAMPLE_CODE}, error=True)
    assert "only for mode='improve'" in call("start_tuning_run", {"class_name": "Sorceress", "build_id": bid},
                                             error=True)


def test_tune_this_one_keeps_the_users_weapon_sets(monkeypatch):
    from exalt_engine import pob_import

    monkeypatch.setattr(pob_import, "import_pob_code", lambda code, known_nodes=None: SimpleNamespace(build=dict(TWO_SETS), warnings=[]))
    out = call("start_tuning_run", {"mode": "improve", "pob_code": "code"})
    run_id, own = out["run_id"], out["starter"]["build"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": own, "original": True})
    plain = {k: v for k, v in own.items() if k not in ("set1_passives", "set2_passives")}
    call("add_concept", {"run_id": run_id, "name": "Better", "idea": "i",
                         "build": {**plain, "why": "1200", "main_skill": {"name": "Spark"}}})
    rows = {r["name"]: r for r in call("tuning_report", {"run_id": run_id})["concepts"]}
    bid = rows["Spark: Better"]["build_id"]
    again = call("start_tuning_run", {"mode": "improve", "build_id": bid})["starter"]["build"]
    # exactly the kept build (not its code imported again), with the sets the run gave it
    assert again["why"] == "1200"  # (the imported code would give 1000)
    assert again["set2_passives"] == [41512, 333] and CandidateBuild.model_validate(again).two_sets()


def test_the_codes_notes_have_no_empty_why_heading():
    xml = "<PathOfBuilding2><Notes/></PathOfBuilding2>"
    with_why = server._inject_notes(xml, CandidateBuild.model_validate(build("Storm", "it chains")))
    assert "Why this breaks the game:\nit chains" in with_why
    for why in ("", "   "):
        notes = server._inject_notes(xml, CandidateBuild.model_validate(build("Storm", why)))
        assert "Why this breaks" not in notes and notes.startswith("<PathOfBuilding2><Notes>Storm\n\nGenerated with")


# --- both versions of a build whose mana may not sustain ----------------------------------------------------


def _over_limit_engine(monkeypatch, paid):
    """Builds named in `paid` come back as their most damaging version, with this number for the one that pays."""
    async def optimized(b, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True,
                        own_code=None):
        o = await fake_optimized(b, ctx, label, constraints, goal_key, locked_mods)
        if b.name in paid:
            why = server.tuning.CANT_SUSTAIN + ": its main skill costs 500 mana a second"
            o["summary"].update(unverified=why, cannot_sustain=why)
            after = paid[b.name] * (0.5 if constraints else 1)
            fix = server._over_limit_fix(o["score"], after, {"max_loss": 0.3, "deficit_before": 100}, [])
            fix["other_version"] = {"what": "the version that pays for its mana", "score": after,
                                    "sustains": True, "pob_code": f"code-{b.name}-paid"}
            o["sustain_fix"] = fix
        return o

    monkeypatch.setattr(server, "_optimized", optimized)


def test_a_run_answers_with_the_best_build_once_mana_is_paid_for(monkeypatch):
    _over_limit_engine(monkeypatch, {"A": 6000})
    run_id = start()
    for name, score in (("A", 10_000), ("B", 3000), ("C", 2900)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, score)})
    close_pass({"run_id": run_id})
    out = call("tuning_report", {"run_id": run_id})
    result = out["result"]
    assert result["concept"] == "A" and result["score"] == 10_000
    assert "pays for its mana (6,000 Boss DPS)" in result["unverified"]
    assert "No fully counted build" not in result["unverified"]
    other = result["other_version"]
    assert other["score"] == 6000 and code_of(other) == "code-A-paid"  # its own link, also where a card shows
    assert other["build_id"] != result["build_id"]
    assert {r["concept"]: r["vs_best"] for r in out["runners_up"]} == {
        "B": "50% with the mana of both paid for"}  # (C is under half, so it was dropped)


def test_improve_never_answers_with_less_than_the_users_paid_for_number(monkeypatch):
    out, own = _own_run()
    _over_limit_engine(monkeypatch, {own["name"]: 6500})
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "10000"},
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "Less", "idea": "i",
                         "build": {**_var(own, "5100", "Lightning Attunement"), "name": "Less"}})
    close_pass({"run_id": run_id})
    assert call("tuning_report", {"run_id": run_id})["result"]["concept"] == "Mine"


def test_improve_shows_the_like_for_like_gain_beside_each_builds_own_number(monkeypatch):
    out, own = _own_run()
    _over_limit_engine(monkeypatch, {own["name"]: 6500})
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "10000"},
                         "original": True})
    call("add_concept", {"run_id": run_id, "name": "More", "idea": "i",
                         "build": {**_var(own, "7800", "Lightning Attunement"), "name": "More"}})
    close_pass({"run_id": run_id})
    result = call("tuning_report", {"run_id": run_id})["result"]
    vo = result["vs_original"]
    assert result["concept"] == "More" and vo["gain"] == "+20%"
    # the original's line shows its own number, the one its stats and its build open with
    assert vo["original_score"] == vo["original_stats"]["combined_dps"] == 10_000
    assert "6,500 -> 7,800" in json.dumps(vo)


def test_a_sturdier_versions_trade_is_like_for_like_and_keeps_its_warning(monkeypatch):
    _over_limit_engine(monkeypatch, {"A": 6000})
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 10_000)})
    close_pass({"run_id": run_id})
    out = call("make_survivable", {"run_id": run_id})
    assert out["trade"]["dps_change_pct"] == -50.0 and "like for like" in out["trade"]["compared"]
    assert out["trade"]["summary"].startswith("-50% DPS (with the mana of both paid for), ")  # the card's line
    assert "Mana may not sustain" in out["unverified"] and out["other_version"]["score"] == 3000
    saved = call("tuning_report", {"run_id": run_id})["survivable"]
    assert "Mana may not sustain" in saved["unverified"] and "limit" in saved["sustain_fix"]


def _engine_result(dps, short):
    """The driver's result for a build whose main skill costs 100 mana a second and gets back 20 (or enough)."""
    income = 20 if short else 200
    return {"level": 90, "mainSkill": "Spark", "stats": {"CombinedDPS": dps}, "xml": "<PathOfBuilding2></PathOfBuilding2>",
            "passivePointsUsed": 60, "passivePointsAvailable": 113, "manaSustain": {
                "costPerSecond": 100, "income": income, "regen": income, "deficit": max(0, 100 - income), "pool": 500}}


def _real_optimized(monkeypatch, order, sustain, met=()):
    """server._optimized itself over a made-up optimizer answer: variants (role, damage, mana short) in order.
    met: does each reach the life asked for."""
    b = build("A", 1)
    variants = [{"role": role, "build": b, "changes": [role], "xml": "<PathOfBuilding2></PathOfBuilding2>",
                 "result": _engine_result(dps, short)} for role, dps, short in order]
    for v, reached in zip(variants, met):
        life = 4000 if reached else 3965
        v.update(constraints_met=reached, constraint_report={"life": {"value": life, "target": 4000, "met": reached}})
    monkeypatch.setattr("exalt_engine.optimize.optimize_build", lambda *a, **kw: {"variants": variants, "sustain": sustain})
    monkeypatch.setattr(server._engine, "score", lambda payload: _engine_result(*order[0][1:]))
    return anyio.run(lambda: REAL_OPTIMIZED(CandidateBuild.model_validate(b), None, "x"))


def test_the_optimizers_over_limit_answer_comes_with_the_version_that_pays(monkeypatch):
    out = _real_optimized(monkeypatch, [("max damage", 1000, True), ("sustain fix", 600, False)],
                          {"needed": True, "fixed": True, "over_limit": True, "loss": 0.4, "max_loss": 0.3,
                           "deficit_before": 80})
    fix = out["sustain_fix"]
    assert out["score"] == 1000 and out["summary"]["cannot_sustain"] and fix["over_limit"] is True
    assert fix["damage_after"] == 600 and fix["other_version"]["sustains"] is True and fix["other_version"]["pob_code"]
    assert "pays for its mana" in out["runners_up"][0]["note"]
    assert "other_unverified" not in fix and "unverified" not in fix["other_version"]


def test_a_paying_version_unverified_for_another_reason_ranks_nothing(monkeypatch):
    real = server._summarise

    def summarise(result):
        out = real(result)
        if (result.get("stats") or {}).get("CombinedDPS") == 600:
            out["unverified"] = "nothing gives it Frenzy Charges"
        return out

    monkeypatch.setattr(server, "_summarise", summarise)
    out = _real_optimized(monkeypatch, [("max damage", 1000, True), ("sustain fix", 600, False)],
                          {"needed": True, "fixed": True, "over_limit": True, "loss": 0.4, "max_loss": 0.3})
    assert "Frenzy" in out["sustain_fix"]["other_version"]["unverified"]
    a = server.tuning.Attempt(round=0, score=1000, stats={}, unverified=out["summary"]["unverified"],
                              sustain_fix=out["sustain_fix"])
    assert server.tuning.counted(a) is None


def test_both_versions_are_kept_only_when_paying_for_mana_cost_over_a_tenth(monkeypatch):
    info = {"needed": True, "fixed": True, "deficit_before": 80}
    dear = _real_optimized(monkeypatch, [("sustain fix", 850, False), ("max damage", 1000, True)], info)["sustain_fix"]
    assert dear["cost_pct"] == 15 and dear["other_version"]["score"] == 1000 and not dear["other_version"]["sustains"]
    cheap = _real_optimized(monkeypatch, [("sustain fix", 950, False), ("max damage", 1000, True)], info)["sustain_fix"]
    assert cheap["cost_pct"] == 5 and "other_version" not in cheap


@pytest.mark.parametrize("most", [764, 1050])
def test_a_version_that_alone_reaches_the_targets_is_shown_beside_the_one_that_lasts(monkeypatch, most):
    run_id = start()
    call("add_concept", {"run_id": run_id, "name": "A", "idea": "i", "build": build("A", 1000)})
    close_pass({"run_id": run_id})
    made = _real_optimized(monkeypatch, [("sustain fix", 973, False), ("max damage", most, True)],
                           {"needed": True, "fixed": True, "deficit_before": 80}, met=(False, True))

    async def sturdy(*args, **kw):
        return made

    monkeypatch.setattr(server, "_optimized", sturdy)
    out = call("make_survivable", {"run_id": run_id, "min_life": 4000})
    assert out["score"] == 973 and out["other_version"]["score"] == most and not out["other_version"]["sustains"]
    assert "reaches every target" in out["other_version"]["what"] and "reaches every target" in out["not_reached"]
    assert "life 3,965 of 4,000" in out["not_reached"] and "closest the optimizer got" not in out["not_reached"]
    assert "gained" not in out["sustain_fix"] and f"973 Boss DPS, against {most:,} for that one" in out["sustain_fix"]


def test_a_mana_step_cut_short_by_the_clock_says_so(monkeypatch):
    out = _real_optimized(monkeypatch, [("max damage", 1000, True)], {"needed": True, "fixed": False, "timed_out": True})
    assert any("ran out of time while it was paying for its mana" in w for w in out["summary"]["warnings"])
    # also when it did find a version that pays
    late = {"needed": True, "fixed": True, "timed_out": True}
    for order, info in (([("sustain fix", 850, False), ("max damage", 1000, True)], late),
                        ([("max damage", 1000, True), ("sustain fix", 600, False)],
                         {**late, "over_limit": True, "loss": 0.4, "max_loss": 0.3})):
        out = _real_optimized(monkeypatch, order, info)
        assert any("may find a version that pays for less damage" in w for w in out["summary"]["warnings"])


def _scored(monkeypatch, problems, skill="Spark"):
    """_as_given with the engine and its summary replaced: what it was sent, and what came of it."""
    sent = {}

    class Engine:
        def score_xml(self, xml, config, reset, conditions=False):
            sent.update(xml=xml, conditions=conditions)
            return {"xml": "<back/>", "mainSkill": skill, "conditions": [{"key": "conditionMoving", "value": True}]}

    async def run(fn):
        return fn()

    monkeypatch.setattr(server, "_engine", Engine())
    monkeypatch.setattr(server, "_run", run)
    monkeypatch.setattr(server, "_summarise", lambda r: {
        "stats": {"combined_dps": 1000}, "warnings": [], "playability": {"playable": False, "problems": list(problems)}})
    b = CandidateBuild.model_validate(build("mine", 1000))
    return sent, lambda code: asyncio.run(server._as_given(code, b, server.get_goal()))


def test_the_users_code_is_scored_as_it_is_and_only_spirit_is_let_through(monkeypatch):
    spirit = {"kind": "spirit", "text": "39 more spirit"}
    sent, given = _scored(monkeypatch, [spirit], skill=build("mine", 1000)["main_skill"]["name"])
    for code in ("<PathOfBuilding2/>", pobcode.encode("<PathOfBuilding2/>")):  # the build itself, or its code
        own = given(code)
        assert sent == {"xml": "<PathOfBuilding2/>", "conditions": True}
        assert own["summary"]["playability"]["problems"] == [] and "39 more spirit" in own["summary"]["warnings"][0]
        assert own["conditions"] == [{"key": "conditionMoving", "value": True}]
    _, given = _scored(monkeypatch, [spirit, {"kind": "attributes", "text": "157 intelligence"}],
                       skill=build("mine", 1000)["main_skill"]["name"])
    assert len(given("<PathOfBuilding2/>")["summary"]["playability"]["problems"]) == 2
    _, given = _scored(monkeypatch, [], skill="Another Skill")
    skipped = given("<PathOfBuilding2/>")
    assert "Another Skill" in skipped
    # a comparison that can't be made is said
    out = server._with_own_build(_made(900), skipped)
    assert out["build"].name == "tuned" and "isn't compared with this one: its code" in out["summary"]["warnings"][-1]


def test_a_sturdier_version_of_a_kept_build_is_compared_with_its_retuned_copy():
    out, own = _own_run()
    run_id = out["run_id"]
    call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": {**own, "why": "1000"}, "original": True})
    run = server._runs().load(run_id)
    first = run.concepts[0].attempts[0]
    first.kept_own = {"re_tuned": 1000, "stats": dict(first.stats), "unverified": None, "sustain_fix": None}
    first.score, first.stats = 5000, {**first.stats, "combined_dps": 5000}
    server._runs().save(run)
    sturdy = call("make_survivable", {"run_id": run_id, "concept_id": run.concepts[0].id})
    assert sturdy["glass_cannon"]["score"] == 1000 and "5,000" in sturdy["compared_with"]
    assert "5,000" in call("tuning_report", {"run_id": run_id})["survivable"]["compared_with"]
    # the user's own build in the run is untouched
    assert server._runs().load(run_id).concepts[0].attempts[0].score == 5000


# -- a build whose damage is its companion's or minions' (not supported yet) ----------------

@pytest.fixture
def companions(monkeypatch):
    """Wolf Pack is a companion skill, as Path of Building says."""
    async def plain(b, goal_key=None):
        raw = fake_plain_result(b)
        if b.main_skill.name == "Wolf Pack":
            raw["minionDamage"] = {"kind": "companion"}
        return server._summarise(raw)
    monkeypatch.setattr(server, "_plain_summary", plain)


def _wolves(name="Wolves", why="1000"):
    return {**build(name, why), "main_skill": {"name": "Wolf Pack"}}


def test_a_companion_concept_is_refused_without_using_a_try(companions):
    run_id = call("start_tuning_run", {"class_name": "Sorceress"})["run_id"]
    for _ in range(4):  # (three refusals would record an ordinary mistake as dropped)
        text = call("add_concept", {"run_id": run_id, "name": "Wolves", "idea": "i", "build": _wolves()}, error=True)
        assert text.count("Companion damage isn't supported yet") == 1 and "The build isn't at fault" in text
        assert "no try was used. Give this concept another main skill." in text
        assert "fix it" not in text and "dropped" not in text
    assert call("tuning_report", {"run_id": run_id}).get("concepts") in (None, [])
    call("add_concept", {"run_id": run_id, "name": "Wolves", "idea": "i", "build": build("A", 1000)})  # the run goes on
    text = call("optimize_build", {"build": _wolves()}, error=True)
    assert "Companion damage isn't supported yet" in text and "Nothing was optimized" in text and "fix it" not in text


def test_a_run_for_a_companion_skill_says_to_start_another(companions):
    run_id = call("start_tuning_run", {"class_name": "Sorceress", "skill": "Wolf Pack"})["run_id"]
    text = call("add_concept", {"run_id": run_id, "name": "Wolves", "idea": "i", "build": _wolves()}, error=True)
    assert "start a new one with another boss skill (Wolf Pack can be its clear skill)" in text


def test_improve_says_at_the_start_that_companions_arent_counted(companions):
    args = {"mode": "improve", "original_build": _wolves()}
    text = call("start_tuning_run", args, error=True)
    assert "Companion damage isn't supported yet" in text and "No run was started" in text and "'Change anything'" in text

    out = call("start_tuning_run", {**args, "keep_skill": False})
    assert "in the companion's place and can't be compared with their build" in out["next"]
    assert "don't add the original" in out["next"] and "original=true" not in out["next"]
    run_id, own = out["run_id"], out["starter"]["build"]
    text = call("add_concept", {"run_id": run_id, "name": "Mine", "idea": "i", "build": own, "original": True}, error=True)
    assert "Leave the original out." in text
    for name, dps in (("A", 1000), ("B", 900)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "i", "build": build(name, dps)})
    close_pass({"run_id": run_id})
    result = call("tuning_report", {"run_id": run_id})["result"]
    assert result["vs_original"] is None
    assert result["vs_original_note"] == ("no comparison: companion damage isn't supported yet, so your build has no number here")


def test_improve_starts_when_the_check_itself_fails(monkeypatch):
    async def fails(b, goal_key=None):
        raise server.ToolError("Path of Building stopped")
    monkeypatch.setattr(server, "_plain_summary", fails)
    out = call("start_tuning_run", {"mode": "improve", "original_build": _wolves()})
    assert out["run_id"] and "original=true" in out["next"]


@pytest.fixture
def popular(meta, monkeypatch):
    """Popular builds whose codes' main skill is what `popular` says for each, in the order they're tried."""
    real, mains, asked = server._import_starter, [], []

    async def imported(code):
        got = await real(code)
        main = mains[len(asked)] if len(asked) < len(mains) else None
        asked.append(code)
        if main:
            got.build["main_skill"] = {"name": main}
        return got
    monkeypatch.setattr(server, "_import_starter", imported)
    return SimpleNamespace(mains=mains, asked=asked)


def test_refine_meta_passes_over_a_popular_companion_build(popular, companions):
    popular.mains.append("Wolf Pack")
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "refine-meta"})
    assert len(popular.asked) == 2 and popular.asked[0] != popular.asked[1]
    assert out["mode"] == {"mode": "refine-meta"} and out["starter"]["build"]["main_skill"]["name"] != "Wolf Pack"
    assert out["next"].startswith("Tell the user: this starts from the most popular build Exalt Engine can score. Wolf Pack (")


def test_refine_meta_with_only_companion_builds_says_so(popular, companions):
    popular.mains += ["Wolf Pack"] * 20
    out = call("start_tuning_run", {"class_name": "Sorceress", "mode": "refine-meta"})
    assert len(set(popular.asked)) == len(popular.asked) and "starter" not in out
    assert out["mode"]["mode"] == "open" and (
        "the popular builds that match this class deal their damage with minions or a companion, which isn't supported "
        "yet, so there was no popular build to start from") in out["mode"]["note"]


def test_a_popular_builds_other_main_skill_says_nothing_of_the_one_asked_for(popular, companions):
    popular.mains.append("Wolf Pack")  # poe.ninja says Spark; its code has the wolves selected
    out = call("start_tuning_run", {"class_name": "Sorceress", "skill": "Spark", "mode": "refine-meta"})
    assert out["mode"]["mode"] == "open" and "no popular build matches this class and skill" in out["mode"]["note"]


def test_refine_meta_for_a_minion_skill(meta, monkeypatch):
    async def plain(b, goal_key=None):
        return server._summarise({**fake_plain_result(b), "minionDamage": {"kind": "minion"}})
    monkeypatch.setattr(server, "_plain_summary", plain)
    args = {"class_name": "Sorceress", "skill": "Spark", "mode": "refine-meta"}
    text = call("start_tuning_run", args, error=True)
    assert "Minion damage isn't supported yet" in text and "another skill to score" in text
    assert call("start_tuning_run", {**args, "skill_role": "clear"})["mode"]["mode"] == "open"  # it was never to be scored
