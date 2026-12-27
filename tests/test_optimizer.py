"""The build optimizer (lua/optimizer.lua, PobEngine.optimize, optimize.apply_variant).

Tests that run Path of Building are skipped if it isn't set up, like tests/test_engine.py.
"""

import copy
import json
import os
import re
import time
from pathlib import Path

import pytest

from exalt_engine.build_format import CandidateBuild, Gem
from exalt_engine.optimize import apply_variant, optimize_build
from exalt_engine.pob import LUA_DIR, PobEngine

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
EXAMPLE_NAMES = ["candidate-build", "candidate-build-titan", "candidate-build-deadeye"]

engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
# Long optimizer runs: only the full run (scripts/test-all.sh) includes them. Tests that use default_runs or
# unlocked_runs are slow without saying so (tests/conftest.py marks them).
slow = pytest.mark.slow
# GitHub's shared runners (which set CI=true) are slower than a developer's computer, so the timing limits
# below get twice the room there; on your own computer they stay as written
TIME_SLACK = 2.0 if os.environ.get("CI") == "true" else 1.0


def example(name: str) -> CandidateBuild:
    return CandidateBuild.model_validate(json.loads((EXAMPLES / f"{name}.json").read_text()))


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


@pytest.fixture(scope="module")
def default_runs():
    """One default optimize run per example, with the progress it reported."""
    runs = {}
    for name in EXAMPLE_NAMES:
        progress = []
        start = time.monotonic()
        result = engine.optimize(
            example(name).to_driver(), {}, lambda d, t, m: progress.append((time.monotonic() - start, d, t, m))
        )
        runs[name] = {"result": result, "progress": progress, "wall": time.monotonic() - start}
    return runs


# -- apply_variant (no PoB needed) ------------------------------------------------


def test_apply_variant_merges_items_and_supports():
    build = example("candidate-build")
    build = build.model_copy(
        update={
            "main_skill": build.main_skill.model_copy(
                update={"supports": [Gem(name="Lightning Attunement", level=3), "Lightning Exposure"]}
            )
        }
    )
    variant = {
        "items": [
            {
                "slot": "Ring 1",
                "base": "Sapphire Ring",
                "name": "Cold Loop",
                "implicits": [],
                "mods": ["+40% to Cold Resistance"],
                "input_index": 2,
            },
            {
                "slot": "Helmet",
                "base": "Wrapped Cap",
                "name": "Optimizer Helmet",
                "implicits": [],
                "mods": ["+20 to Intelligence"],
            },
        ],
        "main_supports": ["Lightning Attunement", "Controlled Destruction"],
    }
    merged = apply_variant(build, variant)
    assert merged.items[2].mods == ["+40% to Cold Resistance"]
    assert merged.items[2].slot == "Ring 1"
    assert merged.items[-1].base == "Wrapped Cap" and merged.items[-1].slot == "Helmet"
    assert len(merged.items) == len(build.items) + 1
    assert merged.items[0] == build.items[0]  # the unique is untouched
    # Kept supports keep their entry (and level); new ones are plain names.
    assert merged.main_skill.supports[0] == Gem(name="Lightning Attunement", level=3)
    assert merged.main_skill.supports[1] == "Controlled Destruction"
    assert build.items[2].mods != merged.items[2].mods  # the input build is not modified


def test_apply_variant_keeps_the_attribute_the_optimizer_picked():
    build = example("candidate-build")
    assert apply_variant(build, {"attribute_preference": "strength"}).attribute_preference == "strength"
    assert apply_variant(build, {}).attribute_preference == build.attribute_preference
    assert apply_variant(build, {"attribute_preference": "luck"}).attribute_preference == build.attribute_preference
    # the few nodes on other attributes come with the pick, and go when the pick has none
    split = apply_variant(build, {"attribute_preference": "intelligence", "attribute_split": {"dexterity": 3}})
    assert (split.attribute_preference, split.attribute_split) == ("intelligence", {"dexterity": 3})
    assert apply_variant(split, {"attribute_preference": "strength"}).attribute_split is None
    assert split.to_driver()["attribute_split"] == {"dexterity": 3}


def test_apply_variant_rejects_bad_index():
    with pytest.raises(ValueError):
        apply_variant(
            example("candidate-build"), {"items": [{"slot": "Ring 1", "base": "Sapphire Ring", "input_index": 40}]}
        )


# -- validation ---------------------------------------------------------------------


def _ring_build(mods: list[str]) -> CandidateBuild:
    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["items"][2] = {"base": "Ruby Ring", "name": "Test Ring", "mods": mods, "slot": "Ring 1"}
    return CandidateBuild.model_validate(data)


@needs_pob
def test_invalid_mods_are_flagged_and_removed():
    mods = [
        "+30% to Fire Resistance",  # valid suffix
        "Made up line of power",  # no such mod
        "+99% to Cold Resistance",  # above the best tier
        "+100 to maximum Life",
        "+150 to maximum Mana",
        "35% increased Fire Damage",
        "35% increased Cold Damage",  # 4th prefix
    ]
    result = engine.optimize(_ring_build(mods).to_driver(), {"time_budget_s": 1, "top_n": 1})
    flagged = {m["mod"]: m for m in result["invalid_mods"] if m["slot"] == "Ring 1"}
    assert flagged["Made up line of power"]["reason"] == "no such mod for this base"
    assert flagged["+99% to Cold Resistance"]["reason"] == "value above the best tier for item level 82"
    assert flagged["35% increased Cold Damage"]["reason"] == "4th prefix"
    assert len(flagged) == 3
    assert flagged["35% increased Cold Damage"]["item"] == "Test Ring, Ruby Ring"
    ring = next(i for i in result["variants"][0]["items"] if i["slot"] == "Ring 1")
    assert ring["input_index"] == 2
    # The valid lines are kept; the flagged ones are gone.
    for line in [
        "+30% to Fire Resistance",
        "+100 to maximum Life",
        "+150 to maximum Mana",
        "35% increased Fire Damage",
    ]:
        assert line in ring["mods"]
    for line in flagged:
        assert line not in ring["mods"]
    assert (
        "Ring 1 (Ruby Ring): - 'Made up line of power' (invalid: no such mod for this base)"
        in result["variants"][0]["changes"]
    )


@needs_pob
def test_item_level_limits_tiers():
    build = _ring_build(["+44% to Cold Resistance"]).to_driver()

    def ring_flags(options):
        result = engine.optimize(build, {"time_budget_s": 1, "top_n": 1, **options})
        return [(m["mod"], m["reason"]) for m in result["invalid_mods"] if m["slot"] == "Ring 1"]

    assert ring_flags({}) == []
    assert ring_flags({"item_level": 75}) == [
        ("+44% to Cold Resistance", "value above the best tier for item level 75")
    ]


@needs_pob
def test_hybrid_mod_counts_as_one_affix():
    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["items"][1]["mods"] = [
        "+28 to maximum Energy Shield",  # hybrid: flat and % Energy Shield (one prefix) ...
        "105% increased Energy Shield",  # prefix
        "+93 to maximum Energy Shield",  # prefix
        "40% increased Energy Shield",  # ... the hybrid's second line
        "+32 to Intelligence",  # suffix
        "+45 to maximum Life",  # a 4th prefix
    ]
    result = engine.optimize(CandidateBuild.model_validate(data).to_driver(), {"time_budget_s": 1, "top_n": 1})
    flagged = [(m["mod"], m["reason"]) for m in result["invalid_mods"] if m["slot"] == "Body Armour"]
    assert flagged == [("+45 to maximum Life", "4th prefix")]


@needs_pob
def test_valid_mod_is_kept(default_runs):
    result = default_runs["candidate-build"]["result"]
    # Ring 2's "+30% to Fire Resistance" and "+30 to Dexterity" are real mods.
    assert not any(m["slot"] == "Ring 2" and "Fire Resistance" in m["mod"] for m in result["invalid_mods"])
    ring = next(i for i in result["variants"][0]["items"] if i["slot"] == "Ring 2")
    assert "+30% to Fire Resistance" in ring["mods"]
    assert "+30 to Dexterity" in ring["mods"]


def _with_item(index: int, spec: dict) -> CandidateBuild:
    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["items"][index] = spec
    return CandidateBuild.model_validate(data)


def _quick(build: CandidateBuild, **options) -> dict:
    return engine.optimize(build.to_driver(), {"time_budget_s": 1, "top_n": 1, **options})


def _flags(result: dict, slot: str) -> dict[str, str]:
    return {m["mod"]: m["reason"] for m in result["invalid_mods"] if m["slot"] == slot}


def _final(build: CandidateBuild, result: dict, slot: str):
    """The item in `slot` of the best variant, as a CandidateBuild ItemSpec (changed or not)."""
    return next(i for i in apply_variant(build, result["variants"][0]).items if i.slot == slot)


def _sapphire_ring(implicits: list[str]) -> dict:
    return {"base": "Sapphire Ring", "slot": "Ring 1", "implicits": implicits, "mods": ["+40% to Cold Resistance"]}


@needs_pob
def test_fake_implicits_are_replaced_by_the_base_implicit():
    fakes = ["+60% to all Elemental Resistances", "80% increased Spell Damage", "+3 to Level of all Spell Skills"]
    build = _with_item(2, _sapphire_ring(fakes))
    result = _quick(build)
    assert _flags(result, "Ring 1") == {line: "not this base's implicit" for line in fakes}
    ring = _final(build, result, "Ring 1")
    assert ring.implicits == ["+25% to Cold Resistance"]  # +(20-30)%, rolled mid like the fills
    assert "+40% to Cold Resistance" in ring.mods
    changes = result["variants"][0]["changes"]
    for line in fakes:
        assert f"Ring 1 (Sapphire Ring): - '{line}' (invalid: not this base's implicit)" in changes
    assert "Ring 1 (Sapphire Ring): + '+25% to Cold Resistance' (base implicit)" in changes
    # The variant scores the same through the score op, with the real implicit.
    variant = result["variants"][0]
    assert engine.score(apply_variant(build, variant).to_driver())["stats"]["CombinedDPS"] == pytest.approx(
        variant["objective"], rel=0.005
    )
    # Rolled like the fills: options.roll="max" gives the top of the range.
    assert _final(build, _quick(build, roll="max"), "Ring 1").implicits == ["+30% to Cold Resistance"]


@needs_pob
def test_valid_implicit_is_kept():
    build = _with_item(2, _sapphire_ring(["+30% to Cold Resistance"]))
    result = _quick(build)
    assert _flags(result, "Ring 1") == {}
    assert _final(build, result, "Ring 1").implicits == ["+30% to Cold Resistance"]
    assert not any(c.startswith("Ring 1 (Sapphire Ring): - ") for c in result["variants"][0]["changes"])


@needs_pob
def test_out_of_range_implicit_is_flagged():
    build = _with_item(2, _sapphire_ring(["+45% to Cold Resistance"]))
    result = _quick(build)
    assert _flags(result, "Ring 1") == {
        "+45% to Cold Resistance": "implicit value outside this base's range: +(20-30)% to Cold Resistance"
    }
    assert _final(build, result, "Ring 1").implicits == ["+25% to Cold Resistance"]


@needs_pob
def test_base_without_implicit_gets_none():
    robe = {"base": "Silk Robe", "slot": "Body Armour", "mods": ["+40% to Lightning Resistance"]}
    build = _with_item(1, robe)
    result = _quick(build)
    assert _flags(result, "Body Armour") == {}
    assert _final(build, result, "Body Armour").implicits == []
    build = _with_item(1, {**robe, "implicits": ["+20 to Intelligence"]})
    result = _quick(build)
    assert _flags(result, "Body Armour") == {"+20 to Intelligence": "not this base's implicit"}
    assert _final(build, result, "Body Armour").implicits == []
    assert "Body Armour (Silk Robe): - '+20 to Intelligence' (invalid: not this base's implicit)" in (
        result["variants"][0]["changes"]
    )


@needs_pob
def test_hybrid_lines_must_come_from_one_tier():
    def robe_flags(mods):
        build = _with_item(1, {"base": "Silk Robe", "slot": "Body Armour", "mods": mods})
        return _flags(_quick(build), "Body Armour")

    # Two plain prefixes, then a hybrid (flat and % Energy Shield) as the third prefix.
    plain = ["+93 to maximum Energy Shield", "105% increased Energy Shield"]
    # +(26-30) and (39-42)% are both on the hybrid's top tier.
    assert robe_flags(plain + ["+30 to maximum Energy Shield", "42% increased Energy Shield"]) == {}
    # +4 is on the hybrid's first tier and 42% only on its last: no single tier has both.
    assert robe_flags(plain + ["+4 to maximum Energy Shield", "42% increased Energy Shield"]) == {
        "42% increased Energy Shield": "value not on any single tier for item level 82"
    }


@needs_pob
def test_added_damage_needs_one_tier_for_both_numbers():
    mods = [
        "Adds 1 to 45 Fire damage to Attacks",  # 1 is a first-tier minimum, 45 a top-tier maximum
        "Adds 29 to 45 Fire damage to Attacks",  # top tier, max roll: (25-29) to (37-45)
        "+45% to Cold Resistance",  # top tier at item level 82, max roll
    ]
    build = _with_item(2, {"base": "Sapphire Ring", "slot": "Ring 1", "mods": mods})
    result = _quick(build)
    assert _flags(result, "Ring 1") == {
        "Adds 1 to 45 Fire damage to Attacks": "value not on any single tier for item level 82"
    }
    ring = _final(build, result, "Ring 1")
    # Valid values are kept as given, not clamped or re-rolled.
    assert "Adds 29 to 45 Fire damage to Attacks" in ring.mods
    assert "+45% to Cold Resistance" in ring.mods


# -- filling, tuning and the round trip ----------------------------------------------


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_variants_score_the_same_through_score(default_runs, name):
    """The invariant the tuning loop relies on: a variant rebuilt as a CandidateBuild scores the same."""
    build = example(name)
    result = default_runs[name]["result"]
    input_warnings = set(result["input"]["warnings"])
    fixed = any(v.get("role") == "sustain fix" for v in result["variants"])
    assert 1 <= len(result["variants"]) <= 3 + fixed  # the top 3, and the sustain fix when one was made
    for variant in result["variants"]:
        scored = engine.score(apply_variant(build, variant).to_driver())
        assert scored["stats"]["CombinedDPS"] == pytest.approx(variant["objective"], rel=0.005)
        assert scored["stats"]["TotalEHP"] == pytest.approx(variant["secondary"], rel=0.005)
        new = set(scored["warnings"]) - input_warnings
        assert not new, new
        assert set(variant["result"]["warnings"]) <= input_warnings
        assert variant["main_supports"] == [
            g if isinstance(g, str) else g.name for g in apply_variant(build, variant).main_skill.supports
        ]


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_filling_raises_the_objective(default_runs, name):
    result = default_runs[name]["result"]
    # the sustain fix, when there is one, comes first (it sustains); the damage search's own variants follow
    searched = [v for v in result["variants"] if v.get("role") != "sustain fix"]
    best = searched[0]
    assert best["role"] == "max damage"
    assert best["objective"] > result["input"]["objective"]
    assert result["input"]["objective"] == result["input"]["stats"]["CombinedDPS"]
    # Best first, distinct support sets.
    objectives = [v["objective"] for v in searched]
    assert objectives == sorted(objectives, reverse=True)
    assert len({tuple(sorted(v["main_supports"])) for v in searched}) == len(searched)
    assert result["stopped_early"] is False and result["timed_out"] is False
    assert result["evaluations"] > 100


@needs_pob
def test_new_rares_and_supports(default_runs):
    build = example("candidate-build")
    best = default_runs["candidate-build"]["result"]["variants"][0]
    slots = {i["slot"] for i in best["items"]}
    assert {"Helmet", "Gloves", "Boots", "Amulet", "Belt"} <= slots  # empty slots got rares
    for item in best["items"]:
        assert len(item["mods"]) <= 12
        spec = {k: item[k] for k in ("slot", "base", "name", "implicits", "mods")}
        CandidateBuild.model_validate({**build.model_dump(by_alias=True), "items": [spec]})  # valid ItemSpec
    assert len(best["main_supports"]) == len(build.main_skill.supports)
    assert len(set(best["main_supports"])) == len(best["main_supports"])
    assert all(isinstance(c, str) for c in best["changes"])
    assert best["xml"].startswith("<?xml") or best["xml"].startswith("<PathOfBuilding")


@needs_pob
def test_uniques_are_untouched(default_runs):
    for name in ("candidate-build", "candidate-build-deadeye"):
        best = default_runs[name]["result"]["variants"][0]
        assert all(i["slot"] != "Weapon 1" for i in best["items"])
        weapon = next(i for i in best["result"]["items"] if i["slot"] == "Weapon 1")
        assert weapon["name"].startswith(("Adonia's Ego", "Lioneye's Glare"))


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_optimizer_output_validates_cleanly(default_runs, name):
    """Re-optimizing a variant finds nothing to remove: the optimizer's own mods and implicits are valid."""
    build = example(name)
    variant = default_runs[name]["result"]["variants"][0]
    rebuilt = apply_variant(build, variant)
    again = engine.optimize(rebuilt.to_driver(), {"time_budget_s": 1, "top_n": 1})
    assert again["invalid_mods"] == []
    assert again["input"]["objective"] == pytest.approx(variant["objective"], rel=0.005)
    # Every rare carries its base's implicits; the input build gave none.
    rings = [i for i in rebuilt.items if i.base and i.base.endswith("Ring")]
    assert rings and all(len(r.implicits) == 1 for r in rings)
    # Nothing about the implicits changes the second time.
    assert not any("implicit" in c for c in again["variants"][0]["changes"])


@slow
@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_resistance_constraint(name):
    result = engine.optimize(example(name).to_driver(), {"constraints": {"cap_elemental_res": True}, "top_n": 1})
    best = result["variants"][0]
    report = best["constraint_report"]
    for elem in ("fire", "cold", "lightning"):
        entry = report[f"{elem}_resistance"]
        assert entry["met"] == (entry["value"] >= entry["target"])
        assert entry["target"] >= 75
    assert "value" in report["chaos_resistance"] and "met" not in report["chaos_resistance"]
    # All three examples can reach the cap with filled rares.
    assert best["constraints_met"] is True
    for elem in ("Fire", "Cold", "Lightning"):
        assert best["result"]["stats"][f"{elem}Resist"] >= 75


@needs_pob
def test_unreachable_constraint_is_reported():
    # Chaos Inoculation: life stays at 1.
    result = engine.optimize(
        example("candidate-build").to_driver(), {"constraints": {"min_life": 2000}, "top_n": 1, "time_budget_s": 4}
    )
    best = result["variants"][0]
    assert best["constraints_met"] is False
    assert best["constraint_report"]["life"] == {"value": 1, "target": 2000, "met": False}


# -- per-slot challengers: other jewellery bases; magic and normal items ------------------


@slow
@needs_pob
def test_new_jewellery_tries_another_base():
    """A belt base picked for its +life implicit while the life floor was unmet loses to a Forking
    Belt once the floor is met; the refine pass tries the base whose implicit is best by then."""
    build = example("candidate-build-titan")
    options = {"locked_mods": {}, "constraints": {"cap_elemental_res": True, "min_life": 3000}}
    result = engine.optimize(build.to_driver(), options)
    # the damage search's best (a sustain fix, when it can't pay its mana, comes first and keeps the targets)
    best = next(v for v in result["variants"] if v.get("role") == "max damage")
    assert all(v["constraints_met"] for v in result["variants"] if v.get("role") == "sustain fix")
    belt = next(i for i in best["items"] if i["slot"] == "Belt")
    assert belt["base"] == "Forking Belt"  # Sinew Belt before the other-base challenger
    assert best["constraints_met"] is True
    # (22,489 when the optimizer still added Hit and Run, whose limit Path of Building doesn't count)
    assert best["objective"] > 18_000
    assert "Hit and Run" not in best["main_supports"]
    assert any(c.startswith("Belt (Forking Belt): new rare") for c in best["changes"])
    scored = engine.score(apply_variant(build, best).to_driver())
    assert scored["stats"]["CombinedDPS"] == pytest.approx(best["objective"], rel=0.005)
    assert scored["stats"]["TotalEHP"] == pytest.approx(best["secondary"], rel=0.005)


def _raw_item(rarity: str, item: dict, mods: list[str]) -> dict:
    lines = [f"Rarity: {rarity}"]
    if rarity == "RARE":
        lines.append(item["name"])  # magic and normal items are named by their base
    lines += [item["base"], f"Implicits: {len(item['implicits'])}", *item["implicits"], *mods]
    return {"raw": "\n".join(lines), "slot": item["slot"], "label": item["base"]}


@needs_pob
def test_magic_and_normal_items_do_not_beat_the_rare(default_runs):
    """Why the optimizer has no magic/normal challenger: rarity changes nothing PoB computes, and
    no two of the rare's mods (any magic item it could make, and more) beat the full rare."""
    build = example("candidate-build")
    best = default_runs["candidate-build"]["result"]["variants"][0]
    payload = apply_variant(build, best).to_driver()
    amulet = next(i for i in best["items"] if i["slot"] == "Amulet")
    index = len(build.items) + [i for i in best["items"] if i.get("input_index") is None].index(amulet)
    assert payload["items"][index]["slot"] == "Amulet"

    def key(rarity, mods):
        p = copy.deepcopy(payload)
        p["items"][index] = _raw_item(rarity, amulet, mods)
        stats = engine.score(p)["stats"]
        return (round(stats["CombinedDPS"], 1), round(stats["TotalEHP"], 1))

    rare = key("RARE", amulet["mods"])
    assert rare == pytest.approx((best["objective"], best["secondary"]), rel=0.005)
    assert key("MAGIC", amulet["mods"]) == rare  # same lines, different rarity: same numbers
    assert key("NORMAL", []) < rare
    mods = amulet["mods"]
    assert len(mods) == 6
    for i in range(len(mods)):
        for j in range(i + 1, len(mods)):
            assert key("MAGIC", [mods[i], mods[j]]) < rare, (mods[i], mods[j])


# -- budget, progress, determinism -----------------------------------------------------


@needs_pob
def test_time_budget_is_respected():
    progress = []
    start = time.monotonic()
    result = engine.optimize(
        example("candidate-build-titan").to_driver(), {"time_budget_s": 2}, lambda *a: progress.append(a)
    )
    wall = time.monotonic() - start
    # a safety net, not a stopwatch: some steps check the clock only between batches, which a slow
    # shared CI runner, or the full check's 4 test workers at once, can stretch by a second or more
    # (a default run takes 10-25 s here, so this still shows the budget stopped it; on CI the limits are
    # doubled, and timed_out is what shows the clock stopped it). The search and the mana step get the budget each.
    assert wall < 8 * TIME_SLACK
    assert result["stopped_early"] is True and result["timed_out"] is True
    assert result["elapsed_s"] <= 6.5 * TIME_SLACK
    assert result["variants"]


@needs_pob
def test_progress_is_reported(default_runs):
    run = default_runs["candidate-build"]
    progress = run["progress"]
    assert len(progress) >= 5
    for _, done, total, message in progress:
        assert isinstance(done, int) and isinstance(total, int)
        assert 0 <= done <= total and total >= 1
        assert message
    messages = " ".join(p[3] for p in progress)
    for phase in ("filling rares", "tuning supports", "scoring variants"):
        assert phase in messages
    gaps = [b[0] - a[0] for a, b in zip(progress, progress[1:])]
    assert max(gaps) < 2.5 * TIME_SLACK


@needs_pob
def test_progress_callback_errors_do_not_break_the_protocol(caplog):
    def boom(done, total, message):
        raise RuntimeError("callback failed")

    result = engine.optimize(example("candidate-build").to_driver(), {"time_budget_s": 1, "top_n": 1}, boom)
    assert result["variants"]
    assert "optimize progress callback failed" in caplog.text
    assert engine.request("ping")["pong"] is True


@slow
@needs_pob
def test_deterministic():
    # the same build and options give the same answer (a capped search: the size doesn't change what is checked)
    build = example("candidate-build-deadeye").to_driver()
    first = engine.optimize(build, {"max_evaluations": 1500})
    second = engine.optimize(build, {"max_evaluations": 1500})
    first.pop("elapsed_s")
    second.pop("elapsed_s")
    assert first == second


@slow
@needs_pob
def test_the_search_is_measured_in_evaluations_not_time():
    # the same build gets the same answer on a fast or a slow computer: a capped search stops at the
    # same evaluation count however long it took (the time budget is only a safety net)
    build = example("candidate-build-titan").to_driver()
    first = engine.optimize(build, {"max_evaluations": 1500, "top_n": 1})
    second = engine.optimize(build, {"max_evaluations": 1500, "top_n": 1})
    assert first["stopped_early"] is True and first["timed_out"] is False
    assert first["options"]["max_evaluations"] == 1500 and first["options"]["sustain_evaluations"] == 750
    # stops near the cap (a few checks run per step), plus what a sustain fix may spend on its own
    fix = (first.get("sustain") or {}).get("evaluations") or 0
    assert fix <= 750 + 400
    assert first["evaluations"] - fix < 1500 + 400
    for r in (first, second):
        r.pop("elapsed_s")
    assert first == second


@needs_pob
def test_optimize_build_wrapper():
    build = example("candidate-build-titan")
    result = optimize_build(engine, build, {"time_budget_s": 3, "top_n": 1})
    variant = result["variants"][0]
    rebuilt = CandidateBuild.model_validate(variant["build"])
    assert rebuilt == apply_variant(build, variant)


# -- locked_mods: re-shaping full rares ----------------------------------------------------


@pytest.fixture(scope="module")
def unlocked_runs():
    """locked_mods={}: every explicit mod on every rare is free."""
    return {name: engine.optimize(example(name).to_driver(), {"locked_mods": {}}) for name in EXAMPLE_NAMES}


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_unlocked_variants_score_the_same_through_score(unlocked_runs, name):
    build = example(name)
    result = unlocked_runs[name]
    input_warnings = set(result["input"]["warnings"])
    for variant in result["variants"]:
        scored = engine.score(apply_variant(build, variant).to_driver())
        assert scored["stats"]["CombinedDPS"] == pytest.approx(variant["objective"], rel=0.005)
        assert not set(scored["warnings"]) - input_warnings
    # changes describe the result against the input: "-" for lines it loses, "+" for lines it gains.
    best = result["variants"][0]
    for item in best["items"]:
        if item.get("input_index") is None:
            continue
        given = build.items[item["input_index"]].mods
        where = f"{item['slot']} ({item['base']}): "
        removed = [c[len(where) :] for c in best["changes"] if c.startswith(where + "- ")]
        added = [c[len(where) :] for c in best["changes"] if c.startswith(where + "+ ")]
        implicits = [a for a in added if a.endswith(" (base implicit)")]
        added = [a for a in added if a not in implicits]
        assert [r.split(" (invalid:")[0] for r in removed] == [f"- '{m}'" for m in given if m not in item["mods"]]
        assert added == [f"+ '{m}'" for m in item["mods"] if m not in given]
        # The examples give no implicits: every rare gets its base's own.
        assert implicits == [f"+ '{m}' (base implicit)" for m in item["implicits"]]


@needs_pob
@pytest.mark.parametrize(
    ("name", "constraint", "target"), [("candidate-build", "min_es", 1800), ("candidate-build-titan", "min_life", 4200)]
)
def test_make_survivable_reshapes_full_rares(default_runs, name, constraint, target):
    """An optimized build has full rares; with locked_mods={} a constrained rerun can trade damage
    mods for defences. Without it there would be no free affix to change."""
    build = example(name)
    # the damage search's best each time (like for like: a sustain fix, when made, is scored beside it)
    first = next(v for v in default_runs[name]["result"]["variants"] if v.get("role") == "max damage")
    optimized = apply_variant(build, first)
    options = {"locked_mods": {}, "top_n": 1, "constraints": {"cap_elemental_res": True, constraint: target}}
    result = engine.optimize(optimized.to_driver(), options)
    best = next(v for v in result["variants"] if v.get("role") == "max damage")
    assert first["constraints_met"] is True  # no constraints the first time
    stat = "EnergyShield" if constraint == "min_es" else "Life"
    assert first["result"]["stats"][stat] < target
    assert best["constraints_met"] is True
    assert best["result"]["stats"][stat] >= target
    if name == "candidate-build":
        # The trade costs damage: the same search from the sturdier build, free of the constraints, finds more. (Not
        # compared with the first search, which stops at a weaker local best: it keeps Controlled Destruction, which
        # rules out critical hits, so it never sees what another support and critical hit mods do together.)
        sturdy = apply_variant(optimized, best).to_driver()
        free = engine.optimize(sturdy, {"locked_mods": {}, "top_n": 1})
        free = next(v for v in free["variants"] if v.get("role") == "max damage")
        assert best["objective"] < free["objective"]
    assert any(": - '" in c for c in best["changes"])  # damage mods were given up
    scored = engine.score(apply_variant(optimized, best).to_driver())
    assert scored["stats"]["CombinedDPS"] == pytest.approx(best["objective"], rel=0.005)


@needs_pob
def test_listed_line_survives(unlocked_runs):
    build = example("candidate-build")
    ring = build.items[3]  # Ring 2: "+30 to Dexterity", "+30% to Fire Resistance", ...
    assert "+30 to Dexterity" in ring.mods
    # Free, the Sorceress has no use for Dexterity.
    free = next(i for i in unlocked_runs["candidate-build"]["variants"][0]["items"] if i["slot"] == "Ring 2")
    assert "+30 to Dexterity" not in free["mods"]
    # Listed (case and spaces don't matter), it stays. (A smaller search: a listed line is kept at any size.)
    result = engine.optimize(
        build.to_driver(), {"locked_mods": {"Ring 2": ["  +30 to dexterity "]}, "top_n": 1, "max_evaluations": 1500}
    )
    kept = next(i for i in result["variants"][0]["items"] if i["slot"] == "Ring 2")
    assert "+30 to Dexterity" in kept["mods"]
    assert "Ring 2 (Sapphire Ring): - '+30 to Dexterity'" not in result["variants"][0]["changes"]
    # A listed line that isn't valid is still removed and reported.
    result = engine.optimize(
        build.to_driver(),
        {"locked_mods": {"Ring 2": ["Adds 5 to 80 Lightning Damage to Spells"]}, "time_budget_s": 1, "top_n": 1},
    )
    assert ("Ring 2", "Adds 5 to 80 Lightning Damage to Spells") in {
        (m["slot"], m["mod"]) for m in result["invalid_mods"]
    }


@slow
@needs_pob
def test_unlocked_is_deterministic():
    build = example("candidate-build-titan").to_driver()
    first = engine.optimize(build, {"locked_mods": {}, "max_evaluations": 1500})
    second = engine.optimize(build, {"locked_mods": {}, "max_evaluations": 1500})
    first.pop("elapsed_s")
    second.pop("elapsed_s")
    assert first == second


# -- conditions ---------------------------------------------------------------------------


@needs_pob
def test_conditions():
    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["ascendancy_nodes"].append("Constant Gale")  # grants Arcane Surge
    data["config"] = {
        "buffArcaneSurge": True,
        "conditionOnConsecratedGround": True,
        "conditionEmpowered": True,
        "enemyIsBoss": "Pinnacle",  # PoB's default: not reported
    }
    result = engine.score(CandidateBuild.model_validate(data).to_driver())
    conditions = {c["key"]: c for c in result["conditions"]}
    assert set(conditions) == {"buffArcaneSurge", "conditionOnConsecratedGround", "conditionEmpowered"}
    surge = conditions["buffArcaneSurge"]
    assert surge["source_check"] == "pob" and surge["sources"] == ["Constant Gale"]
    assert surge["label"] == "Do you have Arcane Surge?" and surge["value"] is True
    ground = conditions["conditionOnConsecratedGround"]
    assert ground["source_check"] == "none" and ground["sources"] == []
    assert ground["used"] is True  # Consecrated Ground's regeneration changes the numbers
    assert conditions["conditionEmpowered"]["used"] is False  # nothing in the build reads it
    # The report doesn't change the score.
    del data["config"]["conditionEmpowered"]
    assert engine.score(CandidateBuild.model_validate(data).to_driver())["stats"] == result["stats"]


@needs_pob
def test_conditions_text_fallback():
    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["config"] = {"conditionShockedEnemyRecently": True}
    result = engine.score(CandidateBuild.model_validate(data).to_driver())
    (shock,) = result["conditions"]
    assert shock["source_check"] == "text"
    assert "Lightning Exposure" in shock["sources"]  # a support whose description mentions Shock
    assert shock["used"] is True


@needs_pob
def test_score_reports_no_conditions_without_config():
    assert engine.score(example("candidate-build").to_driver())["conditions"] == []


@needs_pob
def test_elemental_equilibrium_enemy_settings_are_allowed_and_checked():
    """The "Enemy was Hit by <element>" settings belong to Elemental Equilibrium, not to the enemy
    the goal is measured against: they pass the realism check and go through the condition check.
    PoE2's keystone works through Infusion Remnants, so in PoB they change nothing and are flagged."""
    from exalt_engine.server import _check_realistic, _flagged_conditions

    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["passives"].append("Elemental Equilibrium")
    plain = engine.score(CandidateBuild.model_validate(data).to_driver())
    data["config"] = {"enemyConditionHitByFireDamage": True, "enemyConditionHitByColdDamage": True}
    build = CandidateBuild.model_validate(data)
    _check_realistic(build)  # not refused
    result = engine.score(build.to_driver())
    assert result["stats"] == plain["stats"]
    flagged = {c["key"]: c["flag"] for c in _flagged_conditions(result["conditions"])}
    assert flagged == {"enemyConditionHitByFireDamage": "has no effect on this build",
                       "enemyConditionHitByColdDamage": "has no effect on this build"}


# -- playability ------------------------------------------------------------------------


def _problem_kinds(result):
    from exalt_engine import playability, server

    return {p["kind"] for p in playability.problems(server._summarise(result), result.get("playability"))}


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_optimized_examples_are_playable(default_runs, name):
    for variant in default_runs[name]["result"]["variants"]:
        assert _problem_kinds(variant["result"]) == set()


@needs_pob
def test_rares_stay_wearable_for_a_low_level_character():
    """A rare needs 80% of its highest mod's level: a level 45 character gets mods it can wear."""
    build = example("candidate-build-titan").model_copy(update={"level": 45})
    result = engine.optimize(build.to_driver(), {"top_n": 1, "max_evaluations": 400})
    assert result["options"]["item_level"] <= 57
    assert "item_level" not in _problem_kinds(result["variants"][0]["result"])


@slow
@needs_pob
def test_the_optimizer_picks_what_the_attribute_passives_give():
    # The Deadeye's bow and gear need Dexterity: the attribute passives asked to give Intelligence leave it
    # short (a build that can't be played). The optimizer puts just enough of them on Dexterity to meet
    # that, the rest on what helps most, and says so.
    data = json.loads((EXAMPLES / "candidate-build-deadeye.json").read_text())
    build = CandidateBuild.model_validate({**data, "attribute_preference": "intelligence"})
    result = optimize_build(engine, build, {"top_n": 1, "max_evaluations": 300})
    best = result["variants"][0]
    pref, split = best["attribute_preference"], best["attribute_split"]
    assert pref in ("strength", "dexterity") and split  # Dexterity is met either way
    again = engine.score(CandidateBuild.model_validate(best["build"]).to_driver())
    nodes = again["attributeNodes"]
    assert "intelligence" not in nodes and all(nodes[a] == n for a, n in split.items())  # the few go where asked
    assert again["playability"]["requirements"] == []  # its gear and gems can be used
    # the few first, then the rest; what was asked for in the same terms
    order = [a for a in ("strength", "dexterity", "intelligence") if a in split] + [pref]
    total = sum(nodes.values())
    assert best["changes"][0] == ("Attribute nodes: " + ", ".join(f"{nodes[a]} {a}" for a in order)
                                  + f" (asked: {total} intelligence)")
    assert best["build"]["attribute_preference"] == pref and best["build"].get("attribute_split") == split
    assert again["stats"]["CombinedDPS"] == pytest.approx(best["objective"], rel=1e-3)
    # its own pick, given back, is already the best: it stays, without a change line
    kept = optimize_build(engine, CandidateBuild.model_validate(best["build"]), {"top_n": 1, "max_evaluations": 300})
    assert kept["variants"][0]["attribute_preference"] == pref
    assert kept["variants"][0]["attribute_split"] == split
    assert not any(c.startswith("Attribute nodes") for c in kept["variants"][0]["changes"])


@needs_pob
def test_no_attribute_pick_and_strength_best_is_left_as_path_of_building_has_it():
    # Strength is PoB's own default for these passives: nothing to set, and no change to report
    data = json.loads((EXAMPLES / "candidate-build-titan.json").read_text())
    data.pop("attribute_preference")
    best = engine.optimize(CandidateBuild.model_validate(data).to_driver(), {"top_n": 1, "max_evaluations": 200})
    variant = best["variants"][0]
    assert variant.get("attribute_preference") is None
    assert not any(c.startswith("Attribute nodes") for c in variant["changes"])


@needs_pob
def test_an_imported_build_keeps_its_attribute_passives():
    xml = engine.score(example("candidate-build-deadeye").to_driver())["xml"]
    result = engine.optimize_xml(xml, {"top_n": 1, "max_evaluations": 200})
    best = result["variants"][0]
    assert best.get("attribute_preference") is None
    assert not any(c.startswith("Attribute nodes") for c in best["changes"])


@slow
@needs_pob
def test_the_optimizer_never_adds_a_support_whose_limit_pob_doesnt_count():
    # It used to add Hit and Run to the Titan (Path of Building gives its speed always). Asked for, it stays, and
    # the number is unverified.
    data = json.loads((EXAMPLES / "candidate-build-titan.json").read_text())
    result = optimize_build(engine, CandidateBuild.model_validate(data), {"top_n": 2, "max_evaluations": 300})
    for variant in result["variants"]:
        assert not {"Hit and Run", "Ferocity", "Rageforged I", "Rageforged II"} & set(variant["main_supports"])
    data["main_skill"]["supports"] = ["Hit and Run", *data["main_skill"]["supports"][1:]]
    asked = optimize_build(engine, CandidateBuild.model_validate(data), {"top_n": 1, "max_evaluations": 300})
    best = asked["variants"][0]
    assert "Hit and Run" in best["main_supports"]
    assert [u["gem"] for u in best["result"]["limitedSupports"]] == ["Hit and Run"]


NEVER_ADDED = {"Scouring Flame", "Runic Infusion", "Runic Extraction", "Fist of Kalguur", "Extraction", "Sacrificial Offering",
               "Guatelitzi's Ablation", "Minion Pact I", "Minion Pact II", "Living Lightning I", "Living Lightning II",
               "Inexorable Critical", "Bleed IV", "Immolate", "Elemental Focus", "Acute Affliction", "Hourglass", "Expanse",
               "Execrate", "Excise", "Burst Nova", "Bloodlust", "Overextend"}


@needs_pob
def test_the_never_added_supports_are_still_path_of_buildings():
    # the list goes by PoB's own ids: a rename there would quietly let one back in
    source = (LUA_DIR / "driver.lua").read_text(encoding="utf-8")
    ids = re.findall(r"^\t(Support\w+) = ", source[source.index("local UNCOUNTED_SUPPORTS"):source.index("-- Why the optimizer never adds this support")], re.M)
    data = "".join(p.read_text(encoding="utf-8") for p in (engine.pob_dir / "src" / "Data" / "Skills").glob("*.lua"))
    assert len(ids) == 19
    assert [i for i in [*ids, "SupportCloseCombatPlayer", "SupportCloseCombatPlayerTwo"] if f'skills["{i}"]' not in data] == []
    # (a cooldown is read from the support's own first level)
    assert all(re.search(rf'skills\["{i}"\] = {{.*?\[1\] = {{[^\n]*cooldown = ', data, re.S) for i in (
        "SupportHourglassPlayer", "SupportExpansePlayer", "SupportExecratePlayer", "SupportExcisePlayer"))


@slow
@needs_pob
def test_the_optimizer_never_adds_a_support_whose_cost_isnt_counted():
    data = json.loads((EXAMPLES / "candidate-build-titan.json").read_text())
    data["main_skill"]["supports"] = ["Immolate", *data["main_skill"]["supports"][1:]]
    result = optimize_build(engine, CandidateBuild.model_validate(data), {"top_n": 3, "max_evaluations": 600})
    for variant in result["variants"]:
        # the build's own stays in its place, and no other comes in
        assert NEVER_ADDED & set(variant["main_supports"]) == {"Immolate"}
        assert [u["gem"] for u in variant["result"]["uncountedSupports"]] == ["Immolate"]


@slow
@needs_pob
def test_no_lower_tier_comes_in_beside_a_support_that_stays():
    # Bleed III beside a kept Bleed IV: Path of Building counts one of them, and the warning went with the other
    data = json.loads((EXAMPLES / "candidate-build-titan.json").read_text())
    data["main_skill"]["supports"] = ["Bleed IV", "Heavy Swing", *data["main_skill"]["supports"][2:]]
    result = optimize_build(engine, CandidateBuild.model_validate(data), {"top_n": 5, "max_evaluations": 1500})
    for variant in result["variants"]:
        assert [s for s in variant["main_supports"] if s.startswith("Bleed ")] == ["Bleed IV"]
        assert [u["gem"] for u in variant["result"]["uncountedSupports"]] == ["Bleed IV"]


@needs_pob
def test_no_lineage_support_is_a_candidate():
    # three have no lineage tag, only PoB's isLineage: the check needs both
    source = (LUA_DIR / "optimizer.lua").read_text(encoding="utf-8")
    assert "not (g.tags and g.tags.lineage) and not g.grantedEffect.isLineage" in source
    data = "".join(p.read_text(encoding="utf-8") for p in (engine.pob_dir / "src" / "Data" / "Skills").glob("*.lua"))
    assert data.count("isLineage = true") > 50


@needs_pob
def test_a_support_that_shares_a_skills_name_is_the_support():
    # "Unleash" is a support and a skill: a re-tuned code got the skill
    source = (LUA_DIR / "driver.lua").read_text(encoding="utf-8")
    assert "findGem(" not in source and "g.grantedEffect.support and not supportByName[g.name]" in source


@slow
@needs_pob
def test_a_support_another_skill_has_can_be_used_again():
    data = json.loads((EXAMPLES / "candidate-build-titan.json").read_text())
    options = {"top_n": 1, "max_evaluations": 600}
    alone = optimize_build(engine, CandidateBuild.model_validate(data), options)["variants"][0]
    used = [s for s in alone["main_supports"] if s not in data["main_skill"]["supports"]]
    assert used  # (the search brought in supports of its own)
    data["other_skills"] = [*data.get("other_skills", []), {"gems": [{"name": "Leap Slam"}, {"name": used[0]}]}]
    shared = optimize_build(engine, CandidateBuild.model_validate(data), options)["variants"][0]
    assert used[0] in shared["main_supports"]


@needs_pob
def test_a_switched_off_support_stays_switched_off():
    xml = engine.score(example("candidate-build").to_driver())["xml"]
    main = engine.score_xml(xml)["mainSkill"]
    gems = re.findall(r"<Gem [^>]*/>", xml)
    support = next(g for g in gems[[i for i, g in enumerate(gems) if f'nameSpec="{main}"' in g][0] + 1:])
    off = xml.replace(support, support.replace('enabled="true"', 'enabled="false"'), 1)
    assert off != xml
    name = re.search(r'nameSpec="([^"]+)"', support)[1]
    result = engine.optimize_xml(off, {"top_n": 1, "max_evaluations": 400})
    for variant in result["variants"]:
        again = re.search(rf'<Gem [^>]*nameSpec="{re.escape(name)}"[^>]*/>', variant["result"].get("xml") or variant["xml"])
        assert again and 'enabled="false"' in again[0]
        assert engine.score_xml(variant["xml"])["stats"]["CombinedDPS"] == pytest.approx(variant["objective"], rel=1e-6)


# -- skill groups an item grants (imported builds) ----------------------------------------


def _granted_group_xml(main: str) -> str:
    """The Deadeye with its body armour (a rare the optimizer re-rolls) granting Sigil of Power, whose group
    comes before Lightning Arrow's, as a Path of Building code saves it. `main`: which one is the main skill."""
    xml = engine.score(example("candidate-build-deadeye").to_driver())["xml"]
    xml = engine.score_xml(xml.replace("+90 to maximum Life\n", "+90 to maximum Life\nGrants Skill: Level 18 Sigil of Power\n", 1))["xml"]
    skills = re.search(r'<SkillSet id="1">(.*?)</SkillSet>', xml, re.S).group(1)
    blocks = re.findall(r"\s*<Skill .*?</Skill>", skills, re.S)
    granted = [b for b in blocks if 'source="Item:' in b]
    rest = [b for b in blocks if b not in granted]
    assert len(granted) == 1 and "Sigil of Power" in granted[0] and "Lightning Arrow" in rest[1]
    xml = xml.replace(skills, "".join([rest[0], *granted, *rest[1:]]) + "\n\t\t")
    index = 2 if main == "Sigil of Power" else 3
    return re.sub(r'mainSocketGroup="\d+"', f'mainSocketGroup="{index}"', xml, count=1)


@needs_pob
def test_a_group_an_item_grants_before_the_main_one_doesnt_change_the_main_skill():
    # A new body armour takes away the group the old one granted, and Lightning Arrow's group moves up one. It
    # used to get the Sigil group's gems (Comet became Sigil of Power and scored 0, in a real build).
    xml = _granted_group_xml("Lightning Arrow")
    assert engine.score_xml(xml)["mainSkill"] == "Lightning Arrow"
    result = engine.optimize_xml(xml, {"top_n": 2, "max_evaluations": 150})
    assert result["variants"] and not result.get("main_skill_changed")
    for variant in result["variants"]:
        assert variant["result"]["mainSkill"] == "Lightning Arrow" and variant["objective"] > 0
        assert "Body Armour" in {i.get("slot") for i in variant["items"]}  # re-rolled
        assert len(variant["main_supports"]) == 4  # Lightning Arrow's supports, tuned
        again = engine.score_xml(variant["xml"])
        assert again["mainSkill"] == "Lightning Arrow"
        assert again["stats"]["CombinedDPS"] == pytest.approx(variant["objective"], rel=1e-3)


@needs_pob
def test_the_item_that_grants_the_main_skill_is_kept():
    # a new item in its slot would take the main skill away
    result = engine.optimize_xml(_granted_group_xml("Sigil of Power"), {"top_n": 2, "max_evaluations": 100})
    assert result["variants"]
    for variant in result["variants"]:
        assert variant["result"]["mainSkill"] == "Sigil of Power"
        assert "Body Armour" not in {i.get("slot") for i in variant["items"]}


@needs_pob
def test_a_support_that_grants_the_main_skill_stays():
    # Doom Blast comes from Impending Doom: trading the support away would make the curse the main skill
    data = json.loads((EXAMPLES / "candidate-build.json").read_text())
    data["main_skill"] = {"name": "Despair", "level": 20, "quality": 0,
                          "supports": ["Impending Doom", "Elemental Focus", "Controlled Destruction"]}
    xml = engine.score(CandidateBuild.model_validate(data).to_driver())["xml"]
    group = re.search(r'<Skill [^>]*>(?:(?!</Skill>).)*nameSpec="Despair".*?</Skill>', xml, re.S).group(0)
    xml = xml.replace(group, re.sub(r'mainActiveSkill="[^"]*"', 'mainActiveSkill="2"', group, count=1))
    assert engine.score_xml(xml)["mainSkill"] == "Doom Blast"
    result = engine.optimize_xml(xml, {"top_n": 3, "max_evaluations": 200})
    assert len(result["variants"]) == 3 and not result.get("main_skill_changed")
    for variant in result["variants"]:
        assert variant["result"]["mainSkill"] == "Doom Blast" and variant["main_supports"][0] == "Impending Doom"


# -- mana sustain -------------------------------------------------------------------


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_a_build_that_cant_pay_its_mana_gets_a_sustain_fix_beside_the_most_damaging(default_runs, name):
    # The damage search runs first; when its best build can't pay its main skill's mana cost (regeneration,
    # leech, one mana flask), the optimizer buys sustain back at the lowest damage cost it finds, and both are
    # scored, so the cost shows.
    from exalt_engine import server

    result = default_runs[name]["result"]
    sustain = result["sustain"]
    top = next(v for v in result["variants"] if v.get("role") == "max damage")
    if not sustain["needed"]:
        assert top is result["variants"][0] and top["sustained"]
        return
    assert top["sustained"] is False and sustain["deficit_before"] > 0
    assert server._summarise(top["result"])["unverified"].startswith("Mana may not sustain")
    if not sustain["fixed"]:
        assert all(v.get("role") != "sustain fix" for v in result["variants"])
        return
    fix = next(v for v in result["variants"] if v.get("role") == "sustain fix")
    assert fix["sustained"] is True and sustain["deficit_after"] == 0
    # it comes first, unless it costs more damage than the limit: then the most damaging one does
    over = sustain["loss"] > result["options"]["sustain_max_loss"]
    assert bool(sustain.get("over_limit")) is over and result["variants"][1 if over else 0]["sustained"] is True
    assert (result["variants"][0] is top) is over
    assert fix["result"]["manaSustain"] is None or fix["result"]["manaSustain"]["deficit"] <= 0.05
    assert "cannot_sustain" not in server._summarise(fix["result"])
    # it usually costs damage; re-tuning around it can find more (server._sustain_fix then says it gained)
    assert fix["objective"] > 0
    assert sustain["evaluations"] <= result["options"]["sustain_evaluations"] + 400


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_every_variant_fills_every_socket_by_the_rule(default_runs, name):
    # runes.lua: every weapon and armour socket gets a common rune at the best tier, in every variant (the sustain
    # fix may pick others, e.g. mana regeneration)
    for variant in default_runs[name]["result"]["variants"]:
        found = variant["result"].get("sockets") or []
        assert found and all(s["rule"] for s in found), found
        assert {s["slot"]: s["runes"] for s in found if s["runes"]} == variant["runes"]
        assert any(c.startswith("Runes (the same rule for every build): ") for c in variant["changes"])


@slow
@needs_pob
def test_the_sustain_fix_is_reproducible_and_can_be_turned_off():
    build = example("candidate-build").to_driver()
    off = engine.optimize(build, {"top_n": 1, "max_evaluations": 1500, "sustain_evaluations": 0})
    assert "sustain" not in off and [v.get("role") for v in off["variants"]] == ["max damage"]
    first = engine.optimize(build, {"top_n": 1, "max_evaluations": 1500})
    second = engine.optimize(build, {"top_n": 1, "max_evaluations": 1500})
    for r in (first, second):
        r.pop("elapsed_s")
    assert first == second
    # the damage search is the same with or without the fix
    top = next(v for v in first["variants"] if v.get("role") == "max damage")
    assert top["objective"] == off["variants"][0]["objective"]


@slow
@needs_pob
def test_the_mana_limit_only_picks_which_version_comes_first():
    build = example("candidate-build").to_driver()
    size = {"top_n": 1, "max_evaluations": 1500, "sustain_evaluations": 6000}
    paid = engine.optimize(build, {**size, "sustain_max_loss": 1})
    capped = engine.optimize(build, {**size, "sustain_max_loss": 0})
    assert [v["role"] for v in paid["variants"][:2]] == ["sustain fix", "max damage"]
    assert paid["sustain"]["loss"] > 0 and "over_limit" not in paid["sustain"]
    assert [v["role"] for v in capped["variants"][:2]] == ["max damage", "sustain fix"]
    assert capped["sustain"]["over_limit"] is True and capped["sustain"]["loss"] == paid["sustain"]["loss"]
    assert [v["objective"] for v in capped["variants"][:2]] == [v["objective"] for v in paid["variants"][:2]][::-1]


@needs_pob
def test_every_version_the_optimizer_makes_keeps_its_path_jewels():
    # the optimizer builds the same payload many times: the jewel must go in each time, not just the first
    jewel = {"jewel": "From Nothing", "of": "Resonance", "socket": 34483}
    build = CandidateBuild.model_validate({
        "name": "x", "class": "Mercenary", "level": 90, "main_skill": {"name": "Spark"}, "path_jewels": [jewel],
        "passives": [34483, "Event Horizon", "Chakra of Thought"], "items": [{"base": "Withered Wand", "slot": "Weapon 1"}]})
    payload = build.to_driver()
    result = engine.optimize(payload, {"max_evaluations": 60, "top_n": 2})
    assert result["input"]["passivePointsUsed"] == 22 and result["variants"]
    for v in result["variants"]:
        assert v["result"]["passivePointsUsed"] == 22 and v["result"]["pathJewels"][0]["equipped"]
        assert "From Nothing" in v["xml"]
    assert payload["path_jewels"] == [jewel]


# -- other supports on a player's own build -------------------------------------------


def _main_gems(xml: str) -> list[str]:
    main = re.search(r'mainSocketGroup="(\d+)"', xml)[1]
    group = re.findall(r"<Skill .*?</Skill>", xml, re.S)[int(main) - 1]
    return re.findall(r"<Gem [^>]*/?>", group)


@slow
@needs_pob
def test_other_supports_on_an_own_build_change_only_those_supports():
    xml = engine.score_xml(engine.score(example("candidate-build-deadeye").to_driver())["xml"])["xml"]
    # one of its supports is switched off: it isn't part of the build, so it stays as it is
    gems = _main_gems(xml)
    xml = xml.replace(gems[-1], gems[-1].replace('enabled="true"', 'enabled="false"'), 1)
    before = engine.score_xml(xml)
    found = engine.own_supports(xml, {"max_evaluations": 1500})
    assert found["own"]["objective"] == pytest.approx(before["stats"]["CombinedDPS"], rel=1e-4)
    assert found["sets"] and found["evaluations"] <= 2 * 1500 + 200
    names = lambda x: [re.search(r'nameSpec="([^"]*)"', g)[1] for g in _main_gems(x)]  # noqa: E731
    for found_set in found["sets"]:
        again = engine.score_xml(found_set["xml"])
        assert again["stats"]["CombinedDPS"] == pytest.approx(found_set["objective"], rel=1e-4)
        was, now = names(xml), names(found_set["xml"])
        assert [{"from": a, "to": b} for a, b in zip(was, now) if a != b] == [
            {k: s[k] for k in ("from", "to")} for s in found_set["swaps"]]
        assert 'enabled="false"' in _main_gems(found_set["xml"])[-1] and was[-1] == now[-1]
        # the most damage never needs more mana than theirs; the lasting one's lasts
        assert found_set["deficit"] <= (found["own"]["deficit"] + 1e-2 if found_set["role"] == "most damage" else 0)
        if found_set["role"] == "most damage":
            assert found_set["objective"] > found["own"]["objective"] * 1.01
        assert re.search(r"<Items.*</Items>", again["xml"], re.S)[0] == re.search(r"<Items.*</Items>", before["xml"], re.S)[0]
    # the search's size is measured in evaluations, so it finds the same again
    same = engine.own_supports(xml, {"max_evaluations": 1500})
    assert [s["swaps"] for s in same["sets"]] == [s["swaps"] for s in found["sets"]]


@needs_pob
def test_the_supports_that_stay_on_an_own_build_are_still_path_of_buildings():
    source = (LUA_DIR / "optimizer.lua").read_text(encoding="utf-8")
    ids = re.findall(r"^\t(Support\w+) = true", source[source.index("local OWN_STAYS"):], re.M)
    data = "".join(p.read_text(encoding="utf-8") for p in (engine.pob_dir / "src" / "Data" / "Skills").glob("*.lua"))
    assert len(ids) == 7 and [i for i in ids if f'skills["{i}"]' not in data] == []


@slow
@needs_pob
def test_an_own_support_whose_bonus_is_idle_stays_and_a_cooldown_one_may_go():
    data = json.loads((EXAMPLES / "candidate-build-deadeye.json").read_text())
    data["main_skill"]["supports"] = ["Exploit Weakness", "Mobility", "Rapid Attacks II"]
    xml = engine.score(CandidateBuild.model_validate(data).to_driver())["xml"]
    free = engine.own_supports(xml, {"max_evaluations": 800})["sets"][0]["swaps"]
    assert next(s for s in free if s["from"] == "Exploit Weakness")["no_damage"] is True  # (its enemy's armour isn't broken)
    kept = engine.own_supports(xml, {"max_evaluations": 800, "stays_when_idle": ["Exploit Weakness", "Rapid Attacks II"]})
    froms = {s["from"] for s in kept["sets"][0]["swaps"]}
    assert "Exploit Weakness" not in froms and "Mobility" in froms
    # a slam with bleeding: Hourglass holds the bleeding back like the hits, so taking it out counts in full (when
    # there's mana for using the slam nonstop)
    data = json.loads((EXAMPLES / "candidate-build-titan.json").read_text())
    data["main_skill"]["supports"] = ["Hourglass", "Bleed III", *data["main_skill"]["supports"][2:]]
    xml = engine.score(CandidateBuild.model_validate(data).to_driver())["xml"]
    assert engine.own_supports(xml, {"max_evaluations": 800})["sets"] == []
    rich = re.sub(r"(<ConfigSet [^>]*>)", r'\1<Input name="customMods" string="Regenerate 5000 Mana per second"/>', xml, count=1)
    assert engine.score_xml(rich)["manaSustain"]["regen"] > 1000
    sets = engine.own_supports(rich, {"max_evaluations": 800})["sets"]
    assert sets and "Hourglass" in {s["from"] for s in sets[0]["swaps"]}
