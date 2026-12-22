"""Meta data (exalt_engine.metagame) against a made-up sample snapshot."""

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from exalt_engine import metagame as mg

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ninja_sample.json"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)  # four days after the sample was taken
SKILLS = json.loads((mg.DATA_DIR / "skills.json").read_text("utf-8"))


@pytest.fixture
def snap():
    return mg.load_snapshot(FIXTURE)


def write(tmp_path, data, name="snap.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def env_for(path, **extra):
    return {"EXALT_META_SNAPSHOT": str(path), **extra}


# -- schema -----------------------------------------------------------------------------

def test_sample_is_valid_and_marked_as_made_up(snap):
    assert "MADE-UP" in snap["note"]
    assert len(snap["combos"]) >= 30
    assert snap["source"] == "poe.ninja"


def mutate(data, fn):
    data = copy.deepcopy(data)
    fn(data)
    return data


@pytest.mark.parametrize("change,needle", [
    (lambda d: d.update(format=2), "format"),
    (lambda d: d.update(source="elsewhere"), "source"),
    (lambda d: d.pop("league"), "missing league"),
    (lambda d: d.update(extra=1), "unknown field"),
    (lambda d: d.update(league="two\nlines"), "single line"),
    (lambda d: d.update(league="x" * 200), "characters"),
    (lambda d: d.update(game_patch="latest"), "game_patch"),
    (lambda d: d.update(taken_at="yesterday"), "taken_at"),
    (lambda d: d.update(taken_at="2026-12-14T06:00:00+02:00"), "UTC"),
    (lambda d: d.update(taken_at="2999-01-01T00:00:00Z"), "future"),
    (lambda d: d.update(min_level=80), "min_level"),
    (lambda d: d.update(characters=-1), "characters"),
    (lambda d: d.update(characters="many"), "characters"),
    (lambda d: d["combos"][0].update(share=1.5), "between 0 and 1"),
    (lambda d: d["combos"][0].update(share=True), "number"),
    (lambda d: d["combos"][0].update(share=float("nan")), "between 0 and 1"),
    (lambda d: d["combos"][0].update(skill=""), "1-80"),
    (lambda d: d["combos"][0].update(skill="S" * 81), "1-80"),
    (lambda d: d["combos"][0].pop("uniques"), "missing uniques"),
    (lambda d: d["combos"][0]["uniques"][0].update(share_within_combo=-0.1), "between 0 and 1"),
    (lambda d: d["combos"].append(copy.deepcopy(d["combos"][0]) | {"skill": "SPARK ", "share": 0.0}), "duplicate combo"),
    (lambda d: d["combos"][0]["uniques"].append({"name": "adonias ego", "share_within_combo": 0.1}), "duplicate unique"),
    (lambda d: d.update(combos=d["combos"] * 20), "more than"),
    (lambda d: [c.update(share=0.05) for c in d["combos"]], "add up"),
    (lambda d: d["skills"].append({"name": "spark", "share": 0.0}), "duplicate skill"),
    (lambda d: d["skills"][0].update(share=0.9), "add up"),
    (lambda d: d["skills"][0].update(share=0.01), "more than the skill's own share"),
    (lambda d: d["uniques"].append({"name": "Adonia's Ego", "share": 0.1, "price": None}), "duplicate unique"),
    (lambda d: d["uniques"][0]["price"].update(currency="chaos"), "currency"),
    (lambda d: d["uniques"][0]["price"].update(low=99, high=1), "low must not exceed high"),
    (lambda d: d["uniques"][0]["price"].update(listings=2.5), "listings"),
    (lambda d: d["starters"][0].update(pob_code="<xml>"), "pob_code"),
    (lambda d: d["starters"].append({"skill": "Spark", "ascendancy": "Stormweaver", "pob_code": "abc"}), "duplicate starter"),
    (lambda d: d["starters"].append({"skill": "Arc", "ascendancy": "Lich", "pob_code": "abc"}), "not one of the combos"),
])
def test_schema_rejects(snap, change, needle):
    with pytest.raises(mg.SnapshotError, match=needle):
        mg.validate_snapshot(mutate(snap, change))


def test_load_rejects_bad_json_and_huge_files(tmp_path, monkeypatch):
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(mg.SnapshotError, match="not valid JSON"):
        mg.load_snapshot(bad)
    monkeypatch.setattr(mg, "MAX_FILE_BYTES", 100)
    with pytest.raises(mg.SnapshotError, match="larger than"):
        mg.load_snapshot(FIXTURE)


# -- swing check ------------------------------------------------------------------------

def test_swing_check_accepts_small_changes(snap):
    new = mutate(snap, lambda d: d["combos"][0].update(share=0.05))
    assert mg.swing_problems(snap, new) == []
    mg.swing_check(snap, new)


def test_swing_check_rejects_a_big_jump(snap):
    # Arc Stormweaver 0.5% -> 2.5%: at least 2% afterwards and 5x.
    new = mutate(snap, lambda d: [c.update(share=0.025) for c in d["combos"] if c["skill"] == "Arc"])
    problems = mg.swing_problems(snap, new)
    assert len(problems) == 1 and "Arc / Stormweaver" in problems[0]
    with pytest.raises(mg.SnapshotError, match="implausible"):
        mg.swing_check(snap, new)


def test_swing_check_rejects_a_collapse_and_a_vanished_top_combo(snap):
    new = mutate(snap, lambda d: d["combos"][0].update(share=0.01))  # 6.2% -> 1%
    assert any("Spark / Stormweaver" in p for p in mg.swing_problems(snap, new))
    gone = mutate(snap, lambda d: d.update(combos=d["combos"][1:], starters=d["starters"][1:]))
    assert any("Spark / Stormweaver" in p for p in mg.swing_problems(snap, gone))


def test_swing_check_rejects_half_the_top_20_vanishing(snap):
    def drop(d):
        d["combos"] = [c for i, c in enumerate(d["combos"]) if i >= 11 or c["share"] < mg.SWING_MIN_SHARE]
    problems = mg.swing_problems(snap, mutate(snap, drop))
    assert any("of the previous top 20" in p for p in problems)


def test_swing_check_skips_a_new_league(snap):
    new = mutate(snap, lambda d: d.update(league="Next League", combos=d["combos"][20:]))
    assert mg.swing_problems(snap, new) == []


# -- availability -----------------------------------------------------------------------

@pytest.mark.parametrize("word", ["off", "OFF", "0", "false", "no", " No "])
def test_switch_off(word):
    a = mg.availability(env=env_for(FIXTURE, EXALT_META_DATA=word), now=NOW, patch="1.0")
    assert (a.snapshot, a.reason, a.status) == (None, "meta data is switched off", "off")


def test_switch_on_values_keep_it_on():
    a = mg.availability(env=env_for(FIXTURE, EXALT_META_DATA="on"), now=NOW, patch="1.0")
    assert a.usable and a.status == "ok" and a.reason is None


def test_missing_snapshot(tmp_path, monkeypatch):
    a = mg.availability(env=env_for(tmp_path / "none.json"), now=NOW, patch="1.0")
    assert (a.snapshot, a.reason, a.status) == (None, "no meta snapshot", "missing")
    # Nothing shipped and nothing set: the default file is looked for.
    monkeypatch.setattr(mg, "SNAPSHOT_FILE", tmp_path / "ninja_snapshot.json")
    assert mg.availability(env={}, now=NOW).status == "missing"


def test_shipped_package_has_no_snapshot():
    # Releases ship without one until poe.ninja's owner allows a download (open mode).
    assert not (mg.DATA_DIR / "ninja_snapshot.json").exists()


def test_relative_override_is_refused():
    a = mg.availability(env={"EXALT_META_SNAPSHOT": "snap.json"}, now=NOW)
    assert a.status == "invalid" and "absolute" in a.reason


def test_invalid_snapshot(tmp_path, snap):
    path = write(tmp_path, mutate(snap, lambda d: d.update(format=9)))
    a = mg.availability(env=env_for(path), now=NOW, patch="1.0")
    assert a.status == "invalid" and a.reason.startswith("invalid meta snapshot: format")


def test_stale_by_date():
    a = mg.availability(env=env_for(FIXTURE), now=NOW + timedelta(days=18), patch="1.0")
    assert a.status == "stale" and a.snapshot is None
    assert a.reason.startswith("snapshot is from 2026-12-14/1.0.2") and "older than 21 days" in a.reason
    assert mg.availability(env=env_for(FIXTURE), now=NOW + timedelta(days=16), patch="1.0").usable


def test_stale_by_patch():
    a = mg.availability(env=env_for(FIXTURE), now=NOW, patch="1.1")
    assert a.status == "stale" and "snapshot is from 2026-12-14/1.0.2" in a.reason and "1.1" in a.reason
    # Point releases are not visible to the engine; only major.minor counts.
    assert mg.availability(env=env_for(FIXTURE), now=NOW, patch="1.0.5").usable
    # Unknown engine patch: the age alone decides.
    assert mg.availability(env=env_for(FIXTURE), now=NOW, patch=None).usable


def test_engine_patch_comes_from_the_tree_version():
    meta = json.loads((mg.DATA_DIR / "meta.json").read_text("utf-8"))
    major, minor = meta["treeVersion"].split("_")
    assert mg.engine_patch() == f"{int(major)}.{int(minor)}"


def test_thin(tmp_path, snap):
    path = write(tmp_path, mutate(snap, lambda d: d.update(characters=4999)))
    a = mg.availability(env=env_for(path), now=NOW, patch="1.0")
    assert a.status == "thin" and a.reason.startswith("too few characters in the snapshot")
    path = write(tmp_path, mutate(snap, lambda d: d.update(characters=5000)))
    assert mg.availability(env=env_for(path), now=NOW, patch="1.0").usable


def test_reasons_come_in_order(tmp_path, snap):
    # Switched off beats everything; staleness is reported before thinness.
    path = write(tmp_path, mutate(snap, lambda d: d.update(characters=10)))
    assert mg.availability(env=env_for(path, EXALT_META_DATA="off"), now=NOW).status == "off"
    assert mg.availability(env=env_for(path), now=NOW + timedelta(days=30), patch="1.0").status == "stale"


# -- modes ------------------------------------------------------------------------------

def test_modes_with_data():
    ok = mg.Availability({"combos": []}, None, "ok")
    assert mg.resolve_mode(None, ok) == ("open", None)  # the default
    assert mg.resolve_mode("off-meta", ok) == ("off-meta", None)
    assert mg.resolve_mode("refine-meta", ok) == ("refine-meta", None)
    assert mg.resolve_mode("improve", ok) == ("improve", None)
    assert mg.resolve_mode(" Open ", ok) == ("open", None)
    with pytest.raises(ValueError, match="unknown mode"):
        mg.resolve_mode("meta-only", ok)


@pytest.mark.parametrize("status,reason,why", [
    ("off", "meta data is switched off", "meta data is switched off (EXALT_META_DATA)"),
    ("missing", "no meta snapshot", "no meta data (the poe.ninja snapshot) is installed"),
    ("stale", "snapshot is from 2026-10-01/1.0.0 (older than 21 days)",
     "the meta data is out of date or for another game version (snapshot is from 2026-10-01/1.0.0, older than 21 days)"),
    ("stale", "snapshot is from 2026-12-15/0.5.0 (the engine's game data is for 0.4)",
     "the meta data is out of date or for another game version "
     "(snapshot is from 2026-12-15/0.5.0, the engine's game data is for 0.4)"),
    ("thin", "too few characters in the snapshot (1,234, need 5,000)",
     "the meta data can't be trusted yet (too few characters in the snapshot, 1,234, need 5,000)"),
    ("invalid", "invalid meta snapshot: bad json", "the meta data can't be used (invalid meta snapshot: bad json)"),
    ("something-new", None, "the meta data can't be used"),
])
def test_modes_fall_back_to_open_and_say_why_in_plain_words(status, reason, why):
    avail = mg.Availability(None, reason, status)
    mode, note = mg.resolve_mode("off-meta", avail)
    assert mode == "open" and note.startswith(f"You asked for an off-meta build, but this ran as an open build: {why}")
    assert note.endswith(f"{why}, so it wasn't steered away from popular builds.")
    assert mg.resolve_mode(None, avail) == ("open", None)  # the default is open: nothing to tell
    assert mg.resolve_mode("improve", avail) == ("improve", None)  # the user's own build needs no meta data
    mode, note = mg.resolve_mode("refine-meta", avail)
    assert mode == "open" and note.startswith("You asked for an improved popular build, but this ran as an open build")
    assert note.endswith("so there was no popular build to start from.")
    assert mg.resolve_mode("open", avail) == ("open", None)


# -- labels -----------------------------------------------------------------------------

def test_meta_pair(snap):
    out = mg.label("Spark", "Stormweaver", ["Adonia's Ego"], snap)
    assert out["label"] == "meta" and out["share"] == 0.062 and "Spark Stormweaver" in out["reason"]
    assert mg.label("Whirling Assault", "Smith of Kitava", [], snap)["label"] == "meta"  # exactly 1.5%


def test_off_meta_pair(snap):
    out = mg.label("Twister", "Amazon", [], snap)  # 1.4%
    assert out["label"] == "off-meta" and out["share"] == 0.014
    unknown = mg.label("Spark", "Titan", [], snap)
    assert unknown["label"] == "off-meta" and unknown["share"] == 0.0


def test_unusual_unique_makes_a_meta_pair_off_meta(snap):
    out = mg.label("Spark", "Stormweaver", ["Adonia's Ego", "Mageblood"], snap)  # not listed: < 2%
    assert out["label"] == "off-meta" and "Mageblood" in out["reason"] and out["share"] == 0.062
    assert mg.label("Spark", "Stormweaver", ["Astramentis"], snap)["label"] == "meta"  # 5% of Spark Stormweavers
    # Used by exactly 2% of the pair is not unusual; anything below is.
    def astramentis(share):
        return mutate(snap, lambda d: d["combos"][0]["uniques"][2].update(share_within_combo=share))
    assert mg.label("Spark", "Stormweaver", ["Astramentis"], astramentis(0.02))["label"] == "meta"
    assert mg.label("Spark", "Stormweaver", ["Astramentis"], astramentis(0.0199))["label"] == "off-meta"


def test_label_names_are_case_and_space_insensitive(snap):
    out = mg.label("  spark ", "STORMWEAVER", ["adonias   EGO", ""], snap)
    assert out["label"] == "meta"
    assert mg.label("lightning   arrow", "deadeye", ["DEATH’S HARP"], snap)["label"] == "meta"


# -- idea lists -------------------------------------------------------------------------

def test_idea_lists_hide_shares_and_only_offer_scorable_skills(snap):
    ideas = mg.idea_lists(snap, seed=7)
    assert set(ideas) == {"skills", "uniques"}
    assert all(isinstance(n, str) for n in ideas["skills"] + ideas["uniques"])
    assert len(ideas["skills"]) == mg.IDEA_CAP and len(ideas["uniques"]) <= mg.IDEA_CAP
    text = json.dumps(ideas)
    assert "share" not in text and "0." not in text
    by_name = {s["name"]: s for s in SKILLS}
    assert all(mg.scorable(by_name[n]) for n in ideas["skills"])
    popular = {mg.norm(s["name"]) for s in snap["skills"] if s["share"] >= mg.META_SHARE}
    assert not popular & {mg.norm(n) for n in ideas["skills"]}


def test_idea_lists_full_contents(snap):
    # The engine's unique list, minus one, so the "known to the engine" filter shows.
    known = [{"name": u["name"]} for u in snap["uniques"] if u["name"] != "Polcirkeln"]
    ideas = mg.idea_lists(snap, seed=1, cap=1000, uniques_data=known)
    skills = set(ideas["skills"])
    assert "Arc" in skills and "Frostbolt" in skills  # under-used
    assert "Spark" not in skills and "Comet" not in skills  # popular
    assert not skills & {"Raise Zombie", "Herald of Ice", "Blink", "Archmage"}  # minion, buff, travel
    # Cheap (under 10 exalted, enough listings), rarely used, known to the engine.
    assert set(ideas["uniques"]) == {
        "Bursting Decay", "Corona of the Red Sun", "Thunderfist", "Bones of Ullr", "Quill Rain",
        "Deathrattle", "Wanderlust", "Briskwrap", "Ghostwrithe", "Lightning Coil", "Seed of Cataclysm", "Blackbraid",
    }
    # Too few listings (Prism Guardian, Heatshiver), unpriced (Kalandra's Touch), popular (Darkness Enthroned),
    # pricier (Widowhail's middle is 11.5 exalted) are left out; Blackbraid's 9 is in.
    assert "Widowhail" not in ideas["uniques"] and "Darkness Enthroned" not in ideas["uniques"]


def test_idea_lists_shuffle_is_seedable(snap):
    assert mg.idea_lists(snap, seed=3) == mg.idea_lists(snap, seed=3)
    assert mg.idea_lists(snap, seed=3)["skills"] != mg.idea_lists(snap, seed=4)["skills"]


# -- prices -----------------------------------------------------------------------------

def price(low, high, listings=50):
    return {"low": low, "high": high, "listings": listings, "currency": "exalted"}


@pytest.mark.parametrize("p,band", [
    (price(0.2, 0.6), "under 1 exalted"),
    (price(0.5, 1.5), "1–10 exalted"),
    (price(5, 9), "1–10 exalted"),
    (price(8, 15), "10–100 exalted"),
    (price(150, 260), "100–1,000 exalted"),
    (price(1500, 2600), "1,000+ exalted"),
    (price(3, 6, listings=10), "1–10 exalted"),
    (price(3, 6, listings=9), None),
    (None, None),
])
def test_price_band(p, band):
    assert mg.price_band(p) == band


def test_tiebreak_within_five_percent(snap):
    a = {"score": 1_000_000, "uniques": ["Adonia's Ego"]}          # 1–10
    b = {"score": 980_000, "uniques": ["Death's Harp"]}            # 10–100
    out = mg.cost_tiebreak(a, b, snap)
    assert out["cheaper"] == "a" and "uniques only" in out["note"]
    assert out["cost"] == {"a": 5.5, "b": 55.0}
    assert mg.cost_tiebreak(b, a, snap)["cheaper"] == "b"
    # No uniques costs nothing.
    assert mg.cost_tiebreak({"score": 100, "uniques": []}, {"score": 96, "uniques": ["Thunderfist"]},
                            snap)["cheaper"] == "a"


def test_tiebreak_outside_five_percent_or_unpriced(snap):
    a = {"score": 1_000_000, "uniques": ["Adonia's Ego"]}
    assert mg.cost_tiebreak(a, {"score": 940_000, "uniques": ["Death's Harp"]}, snap) is None
    assert mg.cost_tiebreak(a, {"score": 990_000, "uniques": ["Prism Guardian"]}, snap) is None   # 6 listings
    assert mg.cost_tiebreak(a, {"score": 990_000, "uniques": ["Kalandra's Touch"]}, snap) is None  # no price
    assert mg.cost_tiebreak(a, {"score": 990_000, "uniques": ["Not In Snapshot"]}, snap) is None
    assert mg.cost_tiebreak(a, {"score": 990_000, "uniques": ["Bursting Decay"]}, snap) is None    # same band
    assert mg.cost_tiebreak({"score": 0, "uniques": []}, {"score": 0, "uniques": []}, snap) is None


# -- starters ---------------------------------------------------------------------------

def test_starter_exact_pair_first(snap):
    out = mg.starter_for("spark", "stormweaver", snap)
    assert (out["skill"], out["ascendancy"], out["match"]) == ("Spark", "Stormweaver", "exact")
    assert out["pob_code"]


def test_starter_only_fits_the_request(snap):
    # never a starter the run would refuse: no Arc starter, so no Spark one instead
    assert mg.starter_for("Arc", "Stormweaver", snap) is None
    out = mg.starter_for("", "Stormweaver", snap)  # the most popular Stormweaver starter
    assert (out["skill"], out["match"]) == ("Spark", "ascendancy")
    out = mg.starter_for("Lightning Arrow", "", snap)
    assert (out["ascendancy"], out["match"]) == ("Deadeye", "skill")


def test_starter_stays_in_the_class(snap):
    ranger = ["Deadeye", "Pathfinder"]
    assert mg.starter_for("Spark", "", snap, ranger) is None  # the Spark starter is a Sorceress
    out = mg.starter_for("", "", snap, ranger)  # "check the meta" for a Ranger
    assert out["ascendancy"] == "Deadeye" and out["match"] == "class"
    out = mg.starter_for("", "", snap, ["Stormweaver", "Chronomancer"])
    assert (out["skill"], out["ascendancy"]) == ("Spark", "Stormweaver")


def test_starter_none(snap):
    assert mg.starter_for("Rake", "Amazon", snap) is None
    assert mg.starter_for("", "", snap, []) is None
    assert mg.starter_for("Spark", "Stormweaver", {**snap, "starters": []}) is None
