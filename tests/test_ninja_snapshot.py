"""scripts/ninja_snapshot.py: raw poe.ninja-style rows -> meta snapshot (made-up sample data)."""

import copy
import importlib.util
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from exalt_engine import metagame as mg
from exalt_engine import pobcode

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ninja_snapshot.py"
RAW_FILE = ROOT / "tests" / "fixtures" / "ninja_raw_sample.json"
SAMPLE = ROOT / "tests" / "fixtures" / "ninja_sample.json"
_spec = importlib.util.spec_from_file_location("ninja_snapshot", SCRIPT)
ns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ns)


@pytest.fixture
def raw():
    return json.loads(RAW_FILE.read_text("utf-8"))


@pytest.fixture
def snap(raw):
    return ns.convert(raw)


def combo(snapshot, skill):
    return next(c for c in snapshot["combos"] if c["skill"] == skill)


def test_counts_only_level_90_plus(snap, raw):
    assert snap["characters"] == sum(1 for r in raw["characters"] if r["level"] >= 90) == 29
    assert snap["min_level"] == 90 and snap["source"] == "poe.ninja" and snap["format"] == 1
    # Mageblood is only on level 88-89 characters.
    assert "Mageblood" not in json.dumps(snap)


def test_shares(snap):
    spark = combo(snap, "Spark")
    assert spark["ascendancy"] == "Stormweaver" and spark["share"] == round(9 / 29, 6)
    assert {u["name"]: u["share_within_combo"] for u in spark["uniques"]} == {
        "Adonia's Ego": round(5 / 9, 6), "Astramentis": round(1 / 9, 6)}
    # The skill's share also counts the Spark row without an ascendancy.
    assert next(s for s in snap["skills"] if s["name"] == "Spark")["share"] == round(10 / 29, 6)
    # Spellings are merged; the most common one is kept.
    la = combo(snap, "Lightning Arrow")
    assert la["ascendancy"] == "Deadeye" and la["share"] == round(8 / 29, 6)
    assert {u["name"]: u["share_within_combo"] for u in la["uniques"]}["Death's Harp"] == 0.5
    # A unique listed twice on one character counts once.
    assert next(u for u in snap["uniques"] if u["name"] == "Thunderfist")["share"] == round(1 / 29, 6)
    assert sum(c["share"] for c in snap["combos"]) <= 1


def test_prices(snap):
    prices = {u["name"]: u["price"] for u in snap["uniques"]}
    assert prices["Adonia's Ego"] == {"low": 3, "high": 6, "listings": 41, "currency": "exalted"}
    assert prices["Astramentis"]["listings"] == 8 and mg.price_band(prices["Astramentis"]) is None
    assert prices["Atziri's Acuity"] is None   # priced in another currency
    assert prices["Widowhail"] is None         # no price row


def test_one_starter_per_popular_combo_with_a_code(snap):
    assert [(s["skill"], s["ascendancy"]) for s in snap["starters"]] == [
        ("Spark", "Stormweaver"), ("Lightning Arrow", "Deadeye")]  # Comet etc. have no PoB code; Ember's is broken


def test_starter_names_are_stripped(snap, raw):
    spark = next(s for s in snap["starters"] if s["skill"] == "Spark")
    xml = pobcode.decode(spark["pob_code"])
    root = ET.fromstring(xml)
    # The level-99 build still names its player in an item, so the level-97 one was used.
    assert root.find("Build").get("level") == "97"
    for leak in ("SparkyBoi", "sparkfan", "TopSparky", "Buddy#4321", "pobb.in"):
        assert leak.lower() not in xml.lower()
    imp = root.find("Import")
    assert imp is not None and set(imp.attrib) == {"exportParty", "useGeneratedItemText"}
    assert (root.find("Notes").text or "") == ""
    party = root.find("Party")
    assert len(party) == 0 and party.get("destination") == "All"
    assert "title" not in root.find("Tree/Spec").attrib
    assert root.find("Tree/Spec").get("nodes") == "1,2,3"
    # The rest of the build is kept.
    assert root.find("Build").get("ascendClassName") == "Stormweaver"
    assert root.find("Skills/SkillSet/Skill/Gem").get("nameSpec") == "Spark"
    assert "sparkfan" not in json.dumps(snap) and "account" not in json.dumps(snap)


def test_strip_names_refuses_bad_codes():
    with pytest.raises(ns.ConvertError, match="unreadable"):
        ns.strip_names("not a pob code")
    with pytest.raises(ns.ConvertError, match="DOCTYPE"):
        ns.strip_names(pobcode.encode('<!DOCTYPE x [<!ENTITY a "b">]><PathOfBuilding2/>'))
    with pytest.raises(ns.ConvertError, match="not a Path of Building"):
        ns.strip_names(pobcode.encode("<Other/>"))
    code = pobcode.encode('<PathOfBuilding2><Build accountName="me" characterName="Hero" level="90"/>'
                          '<Notes>hi</Notes></PathOfBuilding2>')
    xml = pobcode.decode(ns.strip_names(code))
    assert "me" not in ET.fromstring(xml).find("Build").attrib.values() and "Hero" not in xml
    with pytest.raises(ns.ConvertError, match="still in the build"):
        ns.strip_names(pobcode.encode('<PathOfBuilding2><Items>Hero ring</Items></PathOfBuilding2>'), ["Hero"])


def test_result_validates_and_passes_its_own_swing_check(snap):
    mg.validate_snapshot(snap)
    assert mg.swing_problems(snap, snap) == []


def test_convert_refuses_bad_raw(raw):
    with pytest.raises(ns.ConvertError, match="characters"):
        ns.convert({"league": "L"})
    with pytest.raises(ns.ConvertError, match="league"):
        ns.convert({**raw, "league": "  "})
    with pytest.raises(ns.ConvertError, match="no characters of level 90"):
        ns.convert({**raw, "characters": [{"level": 80, "ascendancy": "Titan", "main_skill": "Sunder"}]})
    with pytest.raises(ns.ConvertError, match="game_patch"):
        ns.convert({**raw, "game_patch": "soon"})


def test_bad_rows_are_skipped(raw):
    raw = copy.deepcopy(raw)
    raw["characters"] += ["junk", {"level": "99"}, {"level": True},
                          {"level": 95, "ascendancy": "Titan", "main_skill": "x" * 200, "uniques": [None, 3]}]
    snap = ns.convert(raw)
    assert snap["characters"] == 30  # only the last row counts (a level-95 character with an unusable skill name)
    assert all(len(c["skill"]) <= mg.MAX_NAME_LEN for c in snap["combos"])


def test_download_is_not_available_yet():
    with pytest.raises(ns.ConvertError, match="not available yet: waiting for poe.ninja's owner to allow an address"):
        ns.download()


def run_cli(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True)


def test_cli_convert_check_and_download(tmp_path):
    out = tmp_path / "new.json"
    res = run_cli("--raw", RAW_FILE, "--previous", tmp_path / "none.json", "--out", out)
    assert res.returncode == 0, res.stderr
    assert "29 characters" in res.stdout
    assert mg.load_snapshot(out)["characters"] == 29
    res = run_cli("--check", out, "--previous", out)
    assert res.returncode == 0, res.stderr
    res = run_cli("--download", "--out", tmp_path / "x.json")
    assert res.returncode == 1 and "not available yet" in res.stderr
    assert not (tmp_path / "x.json").exists()


def test_cli_refuses_an_implausible_swing(tmp_path):
    # Same league, but the previous snapshot looked nothing like this one.
    previous = json.loads(SAMPLE.read_text("utf-8"))
    out = tmp_path / "new.json"
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps(previous), encoding="utf-8")
    res = run_cli("--raw", RAW_FILE, "--previous", prev, "--out", out)
    assert res.returncode == 1 and "implausible change" in res.stderr
    assert not out.exists()
    # A new league skips the swing check.
    prev.write_text(json.dumps({**previous, "league": "Last League"}), encoding="utf-8")
    res = run_cli("--raw", RAW_FILE, "--previous", prev, "--out", out)
    assert res.returncode == 0 and "swing check skipped" in res.stderr


def test_cli_check_rejects_an_invalid_file(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": 1}), encoding="utf-8")
    res = run_cli("--check", bad)
    assert res.returncode == 1 and "missing" in res.stderr
