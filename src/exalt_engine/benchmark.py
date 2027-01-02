"""The benchmark: popular PoE2 builds scored the same way tuning runs score, so a result can say
"X% of the best meta build".

The test set lives outside the package, in the data folder (see saved_builds.data_dir):

    <data>/testset/testset.json   {"builds": [{slug, name, class, ascendancy, main_skill, source,
                                    guide, collected}, ...]}  (a bare list works too)
    <data>/testset/<slug>.txt     the build's PoB code

Every build gets two numbers against the goal's enemy (goal.apply's config, e.g. a Pinnacle boss):

  as_played  its own gear, scored as it is.
  re_tuned   the build run through the same optimizer and settings a tuning run uses, with
             locked_mods={} so its rares are re-rolled like an AI build's (item level 82, mid
             rolls), uniques kept at mid rolls, the main skill's supports tuned; then the best
             variant re-scored through the normal score path (score_xml).

re_tuned is the like-for-like number: a tuning run's builds wear mid-roll rares too, while the
guides' builds wear top-end gear. The results go to <data>/benchmark.json (numbers, names and
sources; never the codes), stamped with the Path of Building commit and tree version they were
scored with; load_benchmark reports a stale file and ensure_benchmark re-scores it.

    uv run python -m exalt_engine.benchmark [--testset DIR] [--data-dir DIR] [--if-stale]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import pobcode, tuning
from .goal import ENEMY_STAT_KEYS, SCORE_VERSION, Goal, get_goal
from .pob import MAX_EVALUATIONS, PobEngine, PobError
from .saved_builds import data_dir

FORMAT = 1
BENCHMARK_FILE = "benchmark.json"
TESTSET_DIR = "testset"
TESTSET_FILE = "testset.json"
VERIFY_RATIO = 2.5
VERIFY_NOTE = ("far above the best meta build; often a PoB modelling error or an unjustified condition "
               "— check before trusting it")
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
_META = Path(__file__).resolve().parent / "data" / "meta.json"
_MAX_WARNINGS = 12


# -- settings -------------------------------------------------------------------------

def retune_options(goal: Goal) -> dict[str, Any]:
    """The optimizer options of a tuning run (server._optimized), with every rare mod free."""
    return {**goal.optimizer_options(), "top_n": 3, "max_evaluations": MAX_EVALUATIONS, "locked_mods": {}, "totems": "own"}


# What a re-tuned number is, beside the settings: 2 since a build that keeps up several totems is re-tuned to pay for all of
# them when that's the better version (tuning.all_totems_first); 3 since Barrage's repeats are left out (lua/barrage.lua);
# 4 since the re-rolled rare weapons and armour have 20% quality (lua/quality.lua); 5 since re-rolled rings and amulets keep the
# kind of their catalyst (lua/catalyst.lua); 6 since a code's Time-Lost jewels get back the "in Radius" words it lacks (lua/jewels.lua),
# and the buffs a build has only some of the time are left out (lua/conditional_buffs.lua); 7 since the search rolls the free
# mods a second time, the last piece first (lua/optimizer.lua rollAgain).
RULE = 7


def reset_keys(goal: Goal) -> list[str]:
    """Enemy settings a build may not change (the goal fixes the enemy): cleared to PoB's defaults."""
    return sorted(ENEMY_STAT_KEYS - set(goal.config))


def pob_meta() -> dict[str, Any]:
    try:
        return json.loads(_META.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def current_stamp(goal: Goal | None = None, testset: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """What a benchmark must have been scored with to be current: the installed Path of Building
    (data/meta.json), the goal and the optimizer settings, and (when given) the test set."""
    goal = goal or get_goal()
    meta = pob_meta()
    stamp: dict[str, Any] = {
        "pobCommit": meta.get("pobCommit"),
        "treeVersion": meta.get("treeVersion"),
        "goal": goal.key,
        "goal_config": dict(goal.config),
        "score_version": SCORE_VERSION,
        "rule": RULE,
        "settings": {k: v for k, v in retune_options(goal).items() if k != "locked_mods"} | {"rares": "re-rolled"},
    }
    if testset is not None:
        stamp["testset"] = testset_fingerprint(testset)
    return stamp


_COMPARED = ("pobCommit", "treeVersion", "goal", "goal_config", "score_version", "rule", "settings", "testset")


def stale_reasons(stamp: dict[str, Any] | None, current: dict[str, Any]) -> list[str]:
    """Why a benchmark with `stamp` no longer matches `current` (empty: it is current)."""
    if not isinstance(stamp, dict):
        return ["no stamp"]
    reasons = []
    for key in _COMPARED:
        if key in current and stamp.get(key) != current[key]:
            reasons.append(f"{key} changed ({_short(stamp.get(key))} -> {_short(current[key])})")
    return reasons


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return text if len(text) <= 16 else text[:12] + "..."


# -- test set -------------------------------------------------------------------------

def testset_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / TESTSET_DIR


def load_testset(directory: Path) -> list[dict[str, Any]]:
    """The test set's entries, each with `code` (None when <slug>.txt is missing)."""
    raw = json.loads((directory / TESTSET_FILE).read_text(encoding="utf-8"))
    entries = raw.get("builds") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ValueError(f"{directory / TESTSET_FILE}: expected a list of builds")
    out, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"{directory / TESTSET_FILE}: every build must be an object with a slug")
        slug = str(entry.get("slug", ""))
        if not _SLUG.fullmatch(slug) or slug in seen:
            raise ValueError(f"{directory / TESTSET_FILE}: bad or repeated slug {slug!r}")
        seen.add(slug)
        code_file = directory / f"{slug}.txt"
        code = code_file.read_text(encoding="utf-8").strip() if code_file.is_file() else None
        out.append({**entry, "code": code or None})
    return out


def testset_fingerprint(testset: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for entry in sorted(testset, key=lambda e: e["slug"]):
        h.update(entry["slug"].encode() + b"\0" + (entry.get("code") or "").encode() + b"\0")
    return h.hexdigest()[:16]


# -- scoring --------------------------------------------------------------------------

def _score_of(goal: Goal, result: dict[str, Any]) -> float:
    return goal.score({"stats": {goal.summary_stat: (result.get("stats") or {}).get(goal.pob_stat)}})


def score_as_played(engine: PobEngine, xml: str, goal: Goal) -> dict[str, Any]:
    """The build as it is, against the goal's enemy."""
    start = time.monotonic()
    result = engine.score_xml(xml, goal.config, reset_keys(goal))
    return {"score": _score_of(goal, result), "result": result, "seconds": time.monotonic() - start}


def score_re_tuned(
    engine: PobEngine, xml: str, goal: Goal, on_progress: Callable[[int, int, str], None] | None = None
) -> dict[str, Any]:
    """The build through the tuning run's optimizer (every rare re-rolled), then its best variant
    re-scored through score_xml. `optimizer_score` is what the optimizer reported for it."""
    start = time.monotonic()
    opt = engine.optimize_xml(xml, retune_options(goal), on_progress, goal.config, reset_keys(goal))
    variants = opt.get("variants") or []
    if not variants or not variants[0].get("xml"):
        raise PobError("the optimizer returned no build")
    best = variants[0]
    result = engine.score_xml(best["xml"], goal.config, reset_keys(goal))
    # paying for its mana costs more than the limit: the version that pays comes second
    paid = paid_result = None
    if (opt.get("sustain") or {}).get("over_limit") and len(variants) > 1 and variants[1].get("xml"):
        paid_result = engine.score_xml(variants[1]["xml"], goal.config, reset_keys(goal))
        paid = _score_of(goal, paid_result)
    # a build that keeps up several totems: the version that pays for them all goes first when it's the better one
    many = (opt.get("all_totems") or {}).get("variant") or {}
    if many.get("xml"):
        def version(res: dict[str, Any]) -> SimpleNamespace:
            score = _score_of(goal, res)
            return SimpleNamespace(score=score, unverified=None, totem={"totems_total": (tuning.totem_deals(res, score) or (0, score))[1]})

        lasts = version(paid_result) if paid is not None else version(result)
        if paid is None and best.get("sustained") is False:
            lasts.unverified = tuning.CANT_SUSTAIN
        all_up = engine.score_xml(many["xml"], goal.config, reset_keys(goal))
        if tuning.all_totems_first(lasts, version(all_up)):
            best, result, paid = many, all_up, None
    return {
        "score": _score_of(goal, result),
        "optimizer_score": float(best.get("objective") or 0),
        "result": result,
        "changes": best.get("changes") or [],
        "stopped_early": bool(opt.get("stopped_early")),
        "timed_out": bool(opt.get("timed_out")),
        "mana_may_not_sustain": best.get("sustained") is False,
        "score_with_mana_paid": paid,
        "xml": best["xml"],
        "seconds": time.monotonic() - start,
    }


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _warnings(*lists: Any) -> list[str]:
    out: list[str] = []
    for items in lists:
        for w in items or []:
            if isinstance(w, str) and w not in out:
                out.append(w)
    return out[:_MAX_WARNINGS]


def score_entry(engine: PobEngine, entry: dict[str, Any], goal: Goal) -> dict[str, Any]:
    """One test-set build: both numbers, or {"skipped": reason}."""
    base = {k: entry.get(k) for k in ("slug", "name", "source", "guide", "collected")}
    if not entry.get("code"):
        return {**base, "skipped": f"no PoB code ({entry['slug']}.txt is missing)"}
    try:
        xml = pobcode.decode(entry["code"])
    except pobcode.PobCodeError as exc:
        return {**base, "skipped": f"not a PoB code: {exc}"}
    if "<PathOfBuilding2" not in xml[:2000]:
        return {**base, "skipped": "not a Path of Building PoE2 build"}
    try:
        played = score_as_played(engine, xml, goal)
        if not played["score"] > 0:
            return {**base, "skipped": "scores 0 against the goal's enemy as played"}
        tuned = score_re_tuned(engine, xml, goal)
    except PobError as exc:
        return {**base, "skipped": f"Path of Building failed: {str(exc).splitlines()[0][:200]}"}
    res = played["result"]
    notes = []
    for key, label in (("class", "class"), ("ascendancy", "ascendancy")):
        if entry.get(key) and res.get(key) and str(entry[key]).lower() != str(res[key]).lower():
            notes.append(f"the guide says {label} {entry[key]}, Path of Building loads {res[key]}")
    if abs(tuned["score"] - tuned["optimizer_score"]) > max(0.01, 1e-6 * tuned["score"]):
        notes.append(f"re-tuned build re-scored at {tuned['score']} (optimizer said {tuned['optimizer_score']})")
    if tuned.get("timed_out"):
        notes.append("the optimizer ran out of time on this computer (re-tuned may be a little low)")
    elif tuned["stopped_early"]:
        notes.append("the optimizer hit its search limit (re-tuned may be a little low)")
    return {
        **base,
        "class": res.get("class") or entry.get("class"),
        "ascendancy": res.get("ascendancy") or entry.get("ascendancy"),
        "main_skill": res.get("mainSkill") or entry.get("main_skill"),
        "level": res.get("level"),
        "as_played": round(played["score"], 2),
        "re_tuned": round(tuned["score"], 2),
        **({"mana_may_not_sustain": True} if tuned.get("mana_may_not_sustain") else {}),
        **({"re_tuned_mana_paid": round(tuned["score_with_mana_paid"], 2)} if tuned.get("score_with_mana_paid") else {}),
        "warnings": _warnings(notes, res.get("warnings"), tuned["result"].get("warnings")),
        "seconds": {"as_played": round(played["seconds"], 2), "re_tuned": round(tuned["seconds"], 2)},
    }


def run_benchmark(
    engine: PobEngine,
    testset: list[dict[str, Any]],
    goal: Goal | None = None,
    on_build: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Score every test-set build (see score_entry). Returns the benchmark.json document."""
    goal = goal or get_goal()
    builds, skipped = [], []
    for entry in testset:
        row = score_entry(engine, entry, goal)
        (skipped if "skipped" in row else builds).append(row)
        if on_build is not None:
            on_build(row)
    stamp = current_stamp(goal, testset) | {"scored_at": _now()}
    return {
        "format": FORMAT,
        "stamp": stamp,
        "goal": {"key": goal.key, "label": goal.label, "unit": goal.unit, "measures": goal.describe},
        "builds": builds,
        "skipped": skipped,
    }


# -- storage --------------------------------------------------------------------------

def benchmark_path(base: Path | None = None) -> Path:
    return (base or data_dir()) / BENCHMARK_FILE


def write_benchmark(doc: dict[str, Any], base: Path | None = None) -> Path:
    path = benchmark_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".benchmark-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def load_benchmark(
    base: Path | None = None, goal: Goal | None = None, testset: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """benchmark.json from the data folder, or None if there is none (or it can't be read).

    Adds `stale` (True when it was scored with another Path of Building, tree, goal or optimizer
    settings, or, if `testset` is given, another test set) and `stale_reasons`.
    """
    try:
        doc = json.loads(benchmark_path(base).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("builds"), list):
        return None
    reasons = stale_reasons(doc.get("stamp"), current_stamp(goal, testset))
    if doc.get("format") != FORMAT:
        reasons.insert(0, f"format {doc.get('format')} (expected {FORMAT})")
    return {**doc, "stale": bool(reasons), "stale_reasons": reasons}


def ensure_benchmark(
    engine: PobEngine,
    base: Path | None = None,
    goal: Goal | None = None,
    testset_directory: Path | None = None,
    on_build: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any] | None:
    """The current benchmark: loaded if up to date, else re-scored from the test set and saved.

    Returns the stale one (stale=True) if the test set can't be read, and None if there is neither."""
    directory = testset_directory or testset_dir(base)
    try:
        testset = load_testset(directory)
    except (OSError, ValueError):
        testset = None
    doc = load_benchmark(base, goal, testset)
    if (doc is not None and not doc["stale"]) or testset is None:
        return doc
    fresh = run_benchmark(engine, testset, goal, on_build)
    write_benchmark(fresh, base)
    return {**fresh, "stale": False, "stale_reasons": []}


# -- comparison -----------------------------------------------------------------------

def _ref(build: dict[str, Any], kind: str) -> dict[str, Any]:
    return {k: build.get(k) for k in ("slug", "name", "class", "ascendancy", "main_skill", "source")} | {
        "score": build.get(kind)
    } | ({"mana_may_not_sustain": True} if kind == "re_tuned" and build.get("mana_may_not_sustain") else {})


def _pct(score: float, ref: dict[str, Any] | None) -> float | None:
    if ref is None or not ref["score"]:
        return None
    return round(100.0 * score / ref["score"], 1)


def _same(a: Any, b: Any) -> bool:
    return isinstance(a, str) and isinstance(b, str) and a.strip().lower() == b.strip().lower() and a.strip() != ""


def compare_to_meta(
    score: float,
    class_name: str | None,
    ascendancy: str | None,
    benchmark: dict[str, Any] | None,
    kind: str = "re_tuned",
) -> dict[str, Any]:
    """How `score` compares with the benchmark's best builds by `kind` ("re_tuned" or "as_played").

    The like-for-like reference is the best build of the same ascendancy, or, when the benchmark
    has none, of the same class (`basis` says which; None when neither has a build). Percentages
    are None when there is no reference.
    """
    if kind not in ("re_tuned", "as_played"):
        raise ValueError(f"kind must be 're_tuned' or 'as_played', not {kind!r}")
    builds = [b for b in (benchmark or {}).get("builds") or []
              if isinstance(b.get(kind), (int, float)) and b[kind] > 0]

    def best(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        return _ref(max(rows, key=lambda b: (b[kind], str(b.get("slug")))), kind) if rows else None

    basis, same = None, None
    by_asc = [b for b in builds if _same(b.get("ascendancy"), ascendancy)]
    by_class = [b for b in builds if _same(b.get("class"), class_name)]
    if by_asc:
        basis, same = "ascendancy", best(by_asc)
    elif by_class:
        basis, same = "class", best(by_class)
    overall = best(builds)
    score = float(score or 0)
    return {
        "kind": kind,
        "basis": basis,
        "best_same": same,
        "percent_of_best_same": _pct(score, same),
        "best_overall": overall,
        "percent_of_best_overall": _pct(score, overall),
        "builds_compared": len(builds),
        "stale": bool((benchmark or {}).get("stale")),
    }


def verify_flag(score: float, comparison: dict[str, Any]) -> str | None:
    """A "verify" note when `score` is at least 2.5x the best re-tuned build of the same
    ascendancy/class (`comparison` from compare_to_meta with kind="re_tuned"); else None."""
    if comparison.get("kind") != "re_tuned":
        raise ValueError("verify_flag needs a re_tuned comparison (like-for-like)")
    ref = comparison.get("best_same")
    if not ref or not ref.get("score") or not float(score or 0) >= VERIFY_RATIO * ref["score"]:
        return None
    times = float(score) / ref["score"]
    who = ref.get("ascendancy") if comparison.get("basis") == "ascendancy" else ref.get("class")
    return (f"verify: {times:.1f}x the best re-tuned {who} build ({ref.get('name')}); {VERIFY_NOTE}")


def _fmt(pct: float | None) -> str:
    return "n/a" if pct is None else f"{pct:g}%"


def meta_summary(
    score: float, class_name: str | None, ascendancy: str | None, benchmark: dict[str, Any] | None,
    paid: float | None = None,
) -> dict[str, Any]:
    """Both comparisons, the verify note and a line for results:
    "X% of the best meta build (re-tuned like-for-like; as played: Y%)".

    paid: the build's Boss DPS with its mana paid for, when it has that number. It's then compared with the meta
    builds' numbers with their mana paid for."""
    shown = score
    if paid:
        score = paid
        benchmark = {**(benchmark or {}), "builds": [
            {**{k: v for k, v in b.items() if k != "mana_may_not_sustain"}, "re_tuned": b["re_tuned_mana_paid"]}
            if b.get("re_tuned_mana_paid") else b for b in (benchmark or {}).get("builds") or []]}
    tuned = compare_to_meta(score, class_name, ascendancy, benchmark, "re_tuned")
    played = compare_to_meta(score, class_name, ascendancy, benchmark, "as_played")
    text = None
    if tuned["best_same"] is not None:
        who = tuned["best_same"]["ascendancy"] if tuned["basis"] == "ascendancy" else tuned["best_same"]["class"]
        text = (f"{_fmt(tuned['percent_of_best_same'])} of the best {who} meta build, {tuned['best_same']['name']} "
                f"(re-tuned like-for-like; as played: {_fmt(played['percent_of_best_same'])})")
    elif tuned["best_overall"] is not None:
        text = (f"no {ascendancy or class_name} build in the benchmark; {_fmt(tuned['percent_of_best_overall'])} of "
                f"the best meta build overall, {tuned['best_overall']['name']} (re-tuned like-for-like; as played: "
                f"{_fmt(played['percent_of_best_overall'])})")
    best = tuned["best_same"] or tuned["best_overall"]
    if text and best and best.get("mana_may_not_sustain"):
        text += f" ({best['name']}'s mana may not sustain by Path of Building's numbers)"
    if text and score != shown:
        text += f" (at the {score:,.0f} Boss DPS it does with its mana paid for)"
    if text and tuned["stale"]:
        text += " [benchmark is out of date]"
    return {"re_tuned": tuned, "as_played": played, "verify": verify_flag(score, tuned), "text": text}


# -- command line ---------------------------------------------------------------------

def _print_row(row: dict[str, Any]) -> None:
    if "skipped" in row:
        print(f"  skip  {row['slug']}: {row['skipped']}", flush=True)
        return
    asc = row.get("ascendancy") or row.get("class")
    print(f"  {row['slug']:<34} {asc:<18} {row['as_played']:>14,.0f} {row['re_tuned']:>14,.0f}"
          f"   {row['seconds']['as_played']:>5.1f}s {row['seconds']['re_tuned']:>5.1f}s", flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m exalt_engine.benchmark",
                                     description="Score the test set (as played and re-tuned) into benchmark.json.")
    parser.add_argument("--testset", type=Path, help="test-set folder (default: <data folder>/testset)")
    parser.add_argument("--data-dir", type=Path, help="where benchmark.json goes (default: the data folder)")
    parser.add_argument("--if-stale", action="store_true", help="only re-score when benchmark.json is missing or stale")
    args = parser.parse_args(argv)
    base = args.data_dir.expanduser().resolve() if args.data_dir else None
    directory = args.testset.expanduser().resolve() if args.testset else testset_dir(base)
    try:
        testset = load_testset(directory)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read the test set in {directory}: {exc}")
    if args.if_stale:
        doc = load_benchmark(base, testset=testset)
        if doc is not None and not doc["stale"]:
            print(f"{benchmark_path(base)} is current ({len(doc['builds'])} builds); nothing to do.")
            return
    print(f"Scoring {len(testset)} test-set builds from {directory} ...")
    print(f"  {'build':<34} {'ascendancy':<18} {'as played':>14} {'re-tuned':>14}   timings")
    engine = PobEngine()
    try:
        doc = run_benchmark(engine, testset, on_build=_print_row)
    finally:
        engine.close()
    path = write_benchmark(doc, base)
    print(f"{len(doc['builds'])} scored, {len(doc['skipped'])} skipped -> {path}")


if __name__ == "__main__":
    main()
