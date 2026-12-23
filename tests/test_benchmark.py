"""The meta benchmark (benchmark.py): comparison helpers, staleness, and with a real Path of Building
(skipped if it isn't set up, like tests/test_optimizer.py) as-played and re-tuned scoring."""

import json
from pathlib import Path

import pytest

from exalt_engine import benchmark as bm
from exalt_engine import pobcode
from exalt_engine.goal import get_goal
from exalt_engine.pob import PobEngine

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
GOAL = get_goal()


def row(slug, cls, asc, as_played, re_tuned, name=None):
    return {"slug": slug, "name": name or slug, "class": cls, "ascendancy": asc, "main_skill": "X",
            "source": f"https://example.org/{slug}", "as_played": as_played, "re_tuned": re_tuned}


BENCH = {
    "builds": [
        row("storm-a", "Sorceress", "Stormweaver", 9_000_000, 2_000_000, "Storm A"),
        row("storm-b", "Sorceress", "Stormweaver", 5_000_000, 3_000_000, "Storm B"),
        row("chrono", "Sorceress", "Chronomancer", 20_000_000, 4_000_000, "Chrono"),
        row("titan", "Warrior", "Titan", 40_000_000, 10_000_000, "Titan"),
        row("broken", "Monk", "Invoker", 1_000, 0, "Broken"),
    ]
}


# -- comparison (no PoB needed) ---------------------------------------------------------

def test_compare_prefers_the_same_ascendancy():
    c = bm.compare_to_meta(1_500_000, "Sorceress", "Stormweaver", BENCH)
    assert c["basis"] == "ascendancy"
    assert c["best_same"]["name"] == "Storm B"  # best re-tuned, not best as played
    assert c["percent_of_best_same"] == 50.0
    assert c["best_overall"]["name"] == "Titan"
    assert c["percent_of_best_overall"] == 15.0
    assert c["builds_compared"] == 4  # the build that re-tunes to 0 doesn't count


def test_compare_as_played_uses_the_other_numbers():
    c = bm.compare_to_meta(4_500_000, "Sorceress", "Stormweaver", BENCH, kind="as_played")
    assert c["best_same"]["name"] == "Storm A"
    assert c["percent_of_best_same"] == 50.0
    assert c["builds_compared"] == 5


def test_compare_falls_back_to_the_class():
    c = bm.compare_to_meta(2_000_000, "sorceress", "Disciple of Varashta", BENCH)
    assert c["basis"] == "class"
    assert c["best_same"]["name"] == "Chrono"
    assert c["percent_of_best_same"] == 50.0


def test_compare_with_no_match_or_no_data():
    c = bm.compare_to_meta(1_000_000, "Ranger", "Deadeye", BENCH)
    assert c["basis"] is None and c["best_same"] is None and c["percent_of_best_same"] is None
    assert c["percent_of_best_overall"] == 10.0
    for empty in (None, {}, {"builds": []}):
        c = bm.compare_to_meta(1_000_000, "Ranger", "Deadeye", empty)
        assert c["best_overall"] is None and c["percent_of_best_overall"] is None and c["builds_compared"] == 0
    # A build that re-tunes to 0 is no reference: Invoker falls back to... nothing in Monk either.
    assert bm.compare_to_meta(5, "Monk", "Invoker", BENCH)["basis"] is None
    with pytest.raises(ValueError):
        bm.compare_to_meta(1, "Monk", "Invoker", BENCH, kind="best")


def test_verify_flag_at_two_and_a_half_times_the_like_for_like_best():
    near = bm.compare_to_meta(7_499_999, "Sorceress", "Stormweaver", BENCH)
    assert bm.verify_flag(7_499_999, near) is None
    far = bm.compare_to_meta(7_500_000, "Sorceress", "Stormweaver", BENCH)
    note = bm.verify_flag(7_500_000, far)
    assert note.startswith("verify: 2.5x the best re-tuned Stormweaver build (Storm B)")
    assert "PoB modelling error" in note
    # Class fallback names the class; no reference means no flag.
    cls = bm.compare_to_meta(10_000_000, "Sorceress", "Disciple of Varashta", BENCH)
    assert "best re-tuned Sorceress build (Chrono)" in bm.verify_flag(10_000_000, cls)
    assert bm.verify_flag(1e12, bm.compare_to_meta(1e12, "Ranger", "Deadeye", BENCH)) is None
    with pytest.raises(ValueError):
        bm.verify_flag(1, bm.compare_to_meta(1, "Warrior", "Titan", BENCH, kind="as_played"))


def test_meta_summary_text():
    s = bm.meta_summary(1_500_000, "Sorceress", "Stormweaver", BENCH)
    assert s["text"] == ("50% of the best Stormweaver meta build, Storm B "
                         "(re-tuned like-for-like; as played: 16.7%)")
    assert s["verify"] is None
    s = bm.meta_summary(1_000_000, "Ranger", "Deadeye", {**BENCH, "stale": True})
    assert s["text"].startswith("no Deadeye build in the benchmark; 10% of the best meta build overall, Titan")
    assert s["text"].endswith("[benchmark is out of date]")
    assert bm.meta_summary(1, "Ranger", "Deadeye", None)["text"] is None


# -- test set and staleness (no PoB needed) ------------------------------------------------

def write_testset(directory: Path, entries, codes=None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "testset.json").write_text(json.dumps({"builds": entries}))
    for slug, code in (codes or {}).items():
        (directory / f"{slug}.txt").write_text(code)


def test_load_testset(tmp_path):
    write_testset(tmp_path, [{"slug": "a-b", "name": "A"}, {"slug": "c", "name": "C"}], {"a-b": " code \n"})
    entries = bm.load_testset(tmp_path)
    assert [(e["slug"], e["code"]) for e in entries] == [("a-b", "code"), ("c", None)]
    for bad in ("../x", "A", "", "a/b"):
        write_testset(tmp_path, [{"slug": bad}])
        with pytest.raises(ValueError):
            bm.load_testset(tmp_path)
    write_testset(tmp_path, [{"slug": "a"}, {"slug": "a"}])
    with pytest.raises(ValueError):
        bm.load_testset(tmp_path)


def test_stamp_staleness(tmp_path, monkeypatch):
    assert bm.load_benchmark(tmp_path) is None
    testset = [{"slug": "a", "code": "x"}]
    doc = {"format": bm.FORMAT, "stamp": bm.current_stamp(GOAL, testset) | {"scored_at": "now"}, "builds": []}
    bm.write_benchmark(doc, tmp_path)
    loaded = bm.load_benchmark(tmp_path, testset=testset)
    assert loaded["stale"] is False and loaded["stale_reasons"] == []
    # Without a test set to compare, only Path of Building, goal and settings count.
    assert bm.load_benchmark(tmp_path)["stale"] is False
    changed = bm.load_benchmark(tmp_path, testset=[{"slug": "a", "code": "y"}])
    assert changed["stale"] and changed["stale_reasons"][0].startswith("testset changed")
    monkeypatch.setattr(bm, "pob_meta", lambda: {"pobCommit": "b" * 40, "treeVersion": "1_0"})
    newer = bm.load_benchmark(tmp_path)
    assert newer["stale"] and newer["stale_reasons"][0].startswith("pobCommit changed")
    monkeypatch.undo()
    monkeypatch.setattr(bm, "SCORE_VERSION", bm.SCORE_VERSION + 1)  # scored per use: not comparable
    rescored = bm.load_benchmark(tmp_path)
    assert rescored["stale"] and rescored["stale_reasons"][0].startswith("score_version changed")
    bm.benchmark_path(tmp_path).write_text("not json")
    assert bm.load_benchmark(tmp_path) is None


def test_ensure_benchmark_rescores_when_stale(tmp_path, monkeypatch):
    write_testset(bm.testset_dir(tmp_path), [{"slug": "no-code", "name": "No code"}])
    stale = {"format": bm.FORMAT, "stamp": {"pobCommit": "old"}, "builds": [row("x", "Warrior", "Titan", 1, 1)]}
    bm.write_benchmark(stale, tmp_path)
    doc = bm.ensure_benchmark(engine=None, base=tmp_path)  # no codes: PoB is never asked
    assert doc["stale"] is False and doc["builds"] == []
    assert doc["skipped"][0]["slug"] == "no-code" and "missing" in doc["skipped"][0]["skipped"]
    saved = json.loads(bm.benchmark_path(tmp_path).read_text())
    assert saved["stamp"]["pobCommit"] == bm.pob_meta()["pobCommit"] and "code" not in saved["skipped"][0]
    # Current now: loaded, not re-scored.
    monkeypatch.setattr(bm, "run_benchmark", lambda *a, **k: pytest.fail("re-scored a current benchmark"))
    assert bm.ensure_benchmark(engine=None, base=tmp_path)["stale"] is False


# -- real Path of Building ---------------------------------------------------------------

engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
# Long optimizer runs: only the full run (scripts/test-all.sh) includes them.
slow = pytest.mark.slow


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def example_xml(name: str) -> str:
    return pobcode.decode((EXAMPLES / name).read_text())


@slow
@needs_pob
@pytest.mark.parametrize("name", ["candidate-build.pob.txt", "sample-pob-code.txt"])
def test_as_played_and_re_tuned(name):
    xml = example_xml(name)
    played = bm.score_as_played(engine, xml, GOAL)
    assert played["score"] > 0
    tuned = bm.score_re_tuned(engine, xml, GOAL)
    # Re-tuned re-scores identically through the normal score path...
    assert tuned["score"] == pytest.approx(tuned["optimizer_score"], abs=0.01)
    again = engine.score_xml(tuned["xml"], GOAL.config, bm.reset_keys(GOAL))
    assert again["stats"]["CombinedDPS"] == pytest.approx(tuned["score"], abs=0.01)
    # ...and the saved build carries the goal's enemy (Pinnacle is PoB's default, so it isn't written).
    plain = engine.score_xml(tuned["xml"])
    assert plain["stats"]["CombinedDPS"] == pytest.approx(tuned["score"], abs=0.01)
    assert tuned["score"] > 0 and tuned["changes"]
    assert tuned["result"]["class"] == played["result"]["class"] == "Sorceress"


@slow
@needs_pob
def test_re_tuned_rerolls_rares_from_scratch():
    xml = example_xml("candidate-build.pob.txt")
    opt = engine.optimize_xml(xml, bm.retune_options(GOAL), None, GOAL.config, bm.reset_keys(GOAL))
    best = opt["variants"][0]
    # Every input rare was rebuilt from a bare base: its old explicit mods are gone unless re-rolled.
    rings = [i for i in best["items"] if i["slot"] in ("Ring 1", "Ring 2")]
    assert rings and all(i["input_index"] is not None for i in rings)
    assert all(not i["mods"] or all("(" not in m for m in i["mods"]) for i in best["items"])
    assert opt["options"]["item_level"] == 82 and opt["options"]["roll"] == "mid"


@needs_pob
def test_score_xml_resets_the_builds_own_enemy():
    xml = example_xml("sample-pob-code.txt")
    tweaked = xml.replace('<ConfigSet id="1">', '<ConfigSet id="1">\n<Input name="enemyLightningResist" number="-60"/>', 1)
    assert tweaked != xml
    base = engine.score_xml(xml, GOAL.config, bm.reset_keys(GOAL))
    reset = engine.score_xml(tweaked, GOAL.config, bm.reset_keys(GOAL))
    assert reset["stats"]["CombinedDPS"] == base["stats"]["CombinedDPS"]
    assert any("enemyLightningResist" in w for w in reset["warnings"])
    kept = engine.score_xml(tweaked, GOAL.config)
    assert kept["stats"]["CombinedDPS"] > base["stats"]["CombinedDPS"]


@slow
@needs_pob
def test_run_benchmark_on_the_examples(tmp_path):
    codes = {"candidate": (EXAMPLES / "candidate-build.pob.txt").read_text(),
             "sample": (EXAMPLES / "sample-pob-code.txt").read_text(), "junk": "not a code"}
    write_testset(tmp_path, [{"slug": s, "name": s.title(), "class": "Sorceress", "source": "examples"} for s in codes],
                  codes)
    doc = bm.run_benchmark(engine, bm.load_testset(tmp_path), GOAL)
    assert [b["slug"] for b in doc["builds"]] == ["candidate", "sample"]
    assert [s["slug"] for s in doc["skipped"]] == ["junk"]
    for b in doc["builds"]:
        assert b["as_played"] > 0 and b["re_tuned"] > 0 and b["ascendancy"] == "Stormweaver"
        assert set(b["seconds"]) == {"as_played", "re_tuned"}
    dumped = json.dumps(doc)  # numbers, names and sources only
    assert not any(code.strip()[:40] in dumped for code in codes.values())


def test_a_meta_build_whose_mana_may_not_sustain_says_so():
    rows = [{**row("a", "Druid", "Shaman", 100, 200), "mana_may_not_sustain": True}, row("b", "Witch", "Lich", 90, 100)]
    text = bm.meta_summary(100, "Druid", "Shaman", {"builds": rows})["text"]
    assert text.endswith("'s mana may not sustain by Path of Building's numbers)")
    assert "may not sustain" not in bm.meta_summary(100, "Witch", "Lich", {"builds": rows})["text"]


def test_a_paid_for_number_is_compared_with_paid_for_numbers():
    meta = {"slug": "a", "name": "Meta A", "class": "Sorceress", "ascendancy": "Stormweaver", "as_played": 1000,
            "re_tuned": 20_000, "re_tuned_mana_paid": 8000, "mana_may_not_sustain": True}
    bench = {"builds": [meta]}
    out = bm.meta_summary(10_000, "Sorceress", "Stormweaver", bench, paid=6000)
    assert out["text"].startswith("75% of the best Stormweaver meta build") and "6,000 Boss DPS" in out["text"]
    assert "may not sustain" not in out["text"]  # its number here is the one with the mana paid for
    out = bm.meta_summary(10_000, "Sorceress", "Stormweaver", bench)
    assert out["text"].startswith("50% of") and "may not sustain" in out["text"]
