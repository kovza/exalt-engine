"""The optimizer's quick attribute trials (lua/driver.lua switchAttributes): changing only the attribute passives of the
live build has to give every number that assembling the build again with that setting gives."""

import json
from pathlib import Path

import pytest

from exalt_engine.build_format import CandidateBuild
from exalt_engine.goal import get_goal
from exalt_engine.pob import PobEngine

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)

SOCKET = 34483
BASE = {"name": "x", "class": "Sorceress", "ascendancy": "Stormweaver", "level": 93, "why": "1",
        "main_skill": {"name": "Spark"}, "passives": [SOCKET]}
SET_1, SET_2 = [26598, 5702, 17248], [58329, 1826, 21280]  # attribute passives next to the path to that socket
ALL = ("strength", "dexterity", "intelligence")
# as it is, each alone, splits, then as it is again: nothing the last one left may stay
SETTINGS = [{}, *({"preference": a} for a in ALL),
            *({"preference": a, "split": {o: 2 for o in ALL if o != a}} for a in ALL), {"split": {"dexterity": 3}}, {}]


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def trials(build: dict, settings=SETTINGS) -> list[dict]:
    payload = get_goal().apply(CandidateBuild.model_validate(build).to_driver())
    got = engine.request("attribute_trials", build=payload, settings=settings)["trials"]
    assert len(got) == len(settings)
    for setting, trial in zip(settings, got):
        assert trial["differ"] == [], setting
        assert trial["compared"] > 500
    return got


def gives(trial: dict, node: int) -> str:
    return trial["passives"][str(node)]


@needs_pob
@pytest.mark.parametrize("name", ["candidate-build", "candidate-build-titan", "candidate-build-deadeye"])
def test_a_quick_trial_gives_the_numbers_of_a_build_assembled_again(name):
    got = trials(json.loads((EXAMPLES / f"{name}.json").read_text()))
    if name != "candidate-build-deadeye":  # (its attribute passives don't change its damage)
        assert len({t["dps"] for t in got}) > 1  # the settings do matter


@needs_pob
def test_weapon_set_passives():
    build = {**BASE, "passives": [SOCKET, *SET_1], "set1_passives": SET_1, "set2_passives": SET_2}
    as_is, _, dexterity, *_, split, last = trials(build)
    # set 2's own give the main attribute, and never take part in a split
    assert {gives(dexterity, n) for n in SET_1 + SET_2} == {"+5 to Dexterity"}
    assert {gives(split, n) for n in SET_2} == {"+5 to Strength"}
    assert as_is["passives"] == last["passives"]


@needs_pob
def test_a_jewel_that_changes_attribute_passives():
    hate = {"socket": SOCKET, "rarity": "UNIQUE", "name": "Undying Hate", "base": "Timeless Jewel", "lines": [
        "Glorifying the defilement of 5000 souls in tribute to Kurgal", "Passives in radius are Conquered by the Abyssals",
        "Desecration makes this item unstable", "Historic"]}
    for trial in trials({**BASE, "tree_jewels": [hate]}):
        tribute = [text for text in trial["passives"].values() if "Tribute" in text]
        assert tribute and all(text.count("Tribute") == 1 for text in tribute)  # added once, not once per trial


@needs_pob
def test_an_attribute_passive_a_jewel_frees_goes_back_to_giving_no_attribute():
    # Allocated without a path (From Nothing), Path of Building leaves it on no attribute until one is chosen
    freed = 42379
    build = {**BASE, "passives": [SOCKET, freed], "path_jewels": [{"jewel": "From Nothing", "of": "Resonance", "socket": SOCKET}]}
    got = trials(build)
    assert gives(got[2], freed) == "+5 to Dexterity"
    assert gives(got[0], freed) == gives(got[-1], freed) == "+5 to any Attribute"


@needs_pob
def test_the_optimizer_picks_the_same_with_quick_trials_as_with_every_one_assembled():
    data = {**json.loads((EXAMPLES / "candidate-build-deadeye.json").read_text()), "attribute_preference": "intelligence"}
    payload = get_goal().apply(CandidateBuild.model_validate(data).to_driver())
    options = {**get_goal().optimizer_options(), "top_n": 2, "max_evaluations": 200, "sustain_evaluations": 0}
    quick, full = (engine.optimize(payload, {**options, "assemble_every_trial": every}) for every in (False, True))
    assert quick["evaluations"] == full["evaluations"]
    kept = ("attribute_preference", "attribute_split", "objective", "secondary", "changes")
    assert [[v.get(k) for k in kept] for v in quick["variants"]] == [[v.get(k) for k in kept] for v in full["variants"]]
    assert quick["variants"][0]["attribute_split"]  # it did pick another setting than the one asked for
