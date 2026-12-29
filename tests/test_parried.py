"""Engage, Disengage and Frenzied Riposte give Frenzy Charges only by consuming Parried (src/exalt_engine/lua/parried.lua)."""

import re
import shutil

import pytest

from exalt_engine import pob_import, pobcode, server, tuning
from exalt_engine.build_format import CandidateBuild
from exalt_engine.pob import PobEngine

engine = PobEngine()
needs_pob = pytest.mark.skipif(not engine.pob_dir.is_dir() or shutil.which(engine.luajit) is None,
                               reason="run scripts/setup_pob.sh first")


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def item(base, slot="Weapon 1", *mods):
    return {"base": base, "slot": slot, **({"mods": list(mods)} if mods else {})}


def unique(name, slot="Weapon 1"):
    return {"unique": name, "slot": slot}


NO_PARRY = [item("Corroded Longsword")]
PARRY = [item("Flourished Longsword")]


def build(items, *gems, supports=()):
    return {"name": "x", "class": "Duelist", "ascendancy": "Master at Arms", "level": 90,
            "main_skill": {"name": "Eviscerate", "supports": list(supports)}, "items": items,
            "other_skills": [{"gems": [g]} for g in gems]}


def score(data):
    return engine.score(CandidateBuild.model_validate(data).to_driver())


def need(items, *gems, supports=()):
    return score(build(items, *gems, supports=supports))["resourceNeed"]


@needs_pob
@pytest.mark.parametrize("gems,supports,name", [(["Engage"], [], "Engage"), (["Disengage"], [], "Disengage"),
                                                ([], ["Frenzied Riposte"], "Frenzied Riposte")])
def test_each_gem_is_a_source_only_with_something_that_parries(gems, supports, name):
    without, given = need(NO_PARRY, *gems, supports=supports), need(PARRY, *gems, supports=supports)
    assert without["sources"] == [] and without["needsParried"] == name
    assert given["sources"] == [name] and "needsParried" not in given


@needs_pob
def test_the_number_itself_stays_the_same():
    plain, engage = score(build(NO_PARRY)), score(build(NO_PARRY, "Engage"))
    assert engage["stats"]["CombinedDPS"] == plain["stats"]["CombinedDPS"] > 0


@needs_pob
@pytest.mark.parametrize("items,parries", [
    ([item("Balanced Longsword")], True),
    ([item("Shortsword"), item("Cutlass", "Weapon 2")], True),
    ([item("Shortsword"), item("Iron Buckler", "Weapon 2")], True),
    ([item("Corroded Longsword"), item("Shortsword", "Weapon 1 Swap"), item("Iron Buckler", "Weapon 2 Swap")], True),
    ([unique("Makoto")], True),  # its Perfect Draw applies Parried, which Path of Building doesn't mark
    ([item("Shortsword")], False),
    ([item("Shortsword"), item("Dull Hatchet", "Weapon 2")], False),
    ([unique("Greentusk")], False),
])
def test_what_can_parry(items, parries):
    assert (need(items, "Engage")["sources"] == ["Engage"]) is parries


@needs_pob
def test_greentusk_in_the_off_hand_is_for_engage_only():
    for hands in (("Weapon 1", "Weapon 2"), ("Weapon 1 Swap", "Weapon 2 Swap")):
        items = [item("Dull Hatchet", hands[0]), unique("Greentusk", hands[1])] + (
            [] if hands[0] == "Weapon 1" else NO_PARRY)
        assert need(items, "Engage")["sources"] == ["Engage"]
        assert need(items, "Disengage")["sources"] == []


@needs_pob
def test_bastion_of_light_needs_a_raise_shield():
    amulet = item("Crimson Amulet", "Amulet", "Allocates Bastion of Light")
    shield = [item("Shortsword"), item("Splintered Tower Shield", "Weapon 2")]
    assert need([*shield, amulet], "Engage")["sources"] == ["Engage"]
    assert need(shield, "Engage")["sources"] == [] == need([*NO_PARRY, amulet], "Engage")["sources"]


@needs_pob
def test_refutation_needs_runic_ward():
    assert need(NO_PARRY, "Engage", "Refutation")["sources"] == []
    ring = item("Iron Ring", "Ring 1", "+100 to maximum Runic Ward")
    assert need([*NO_PARRY, ring], "Engage", "Refutation")["sources"] == ["Engage"]


@needs_pob
def test_arcane_parry_needs_a_parry_first():
    assert need(NO_PARRY, "Engage", "Arcane Parry")["sources"] == []


@needs_pob
def test_another_source_keeps_the_build_counted():
    found = need(NO_PARRY, "Engage", "Combat Frenzy")
    assert found["sources"] == ["Combat Frenzy"] and server._resource_verdict(found)[0] is None


@needs_pob
def test_a_pasted_code_says_the_same_as_its_rebuilt_build():
    items = [item("Corroded Longsword"), item("Shortsword", "Weapon 1 Swap"), item("Iron Buckler", "Weapon 2 Swap")]
    xml = score(build(items, "Engage"))["xml"]
    # the buckler still grants its Parry when the player switched that group off
    off, n = re.subn(r'(<Skill\b(?=[^>]*source="Default Attack")(?=[^>]*slot="Weapon 2 Swap")[^>]*?)enabled="true"',
                     r'\1enabled="false"', xml)
    assert n == 1
    for code in (xml, off):
        assert engine.score_xml(code)["resourceNeed"]["sources"] == ["Engage"]
        rebuilt = pob_import.import_pob_code(pobcode.encode(code)).build
        assert score(rebuilt)["resourceNeed"]["sources"] == ["Engage"]
    bare = score(build(NO_PARRY, "Engage"))["xml"]
    assert engine.score_xml(bare)["resourceNeed"]["needsParried"] == "Engage"


@pytest.mark.slow
@needs_pob
def test_the_optimizer_keeps_riposte_only_where_it_gives_the_charges():
    def tuned(items):
        b = CandidateBuild.model_validate(build(items, supports=["Frenzied Riposte", "Brutality"]))
        return engine.optimize(b.to_driver(), {"time_budget_s": 20, "top_n": 2, "max_evaluations": 600})["variants"]

    assert all("Frenzied Riposte" in v["main_supports"] for v in tuned(PARRY))
    assert all("Frenzied Riposte" not in v["main_supports"] for v in tuned(NO_PARRY))


def test_the_message_names_the_gem_and_how_to_fix_it():
    raw = {"skill": "Eviscerate", "neededBy": "Eviscerate", "resource": "frenzy charge", "amount": 1, "glory": False,
           "sources": []}
    why, _ = server._resource_verdict({**raw, "needsParried": "Frenzied Riposte"})
    assert "no way to gain Frenzy Charges in a boss fight: Frenzied Riposte gives them only by consuming Parried" in why
    assert tuning.other_reason(why) and "applies Parried, or another way" in server._unverified_hint(why)
    plain, _ = server._resource_verdict(raw)
    assert "Parried" not in plain and "Parried" not in server._unverified_hint(plain)
    # with a source it's an assumption, as for any other
    assert server._resource_verdict({**raw, "sources": ["Combat Frenzy"], "needsParried": "Engage"})[0] is None


def test_a_players_own_build_that_cant_parry_isnt_compared_by_its_number():
    raw = {"skill": "Eviscerate", "resource": "frenzy charge", "sources": [], "needsParried": "Engage"}
    summary = server._summarise({"stats": {"CombinedDPS": 1000.0}, "mainSkill": "Eviscerate", "resourceNeed": raw})
    own = {"build": CandidateBuild.model_validate(build(NO_PARRY, "Engage")), "summary": summary, "score": 1000.0}
    assert "Engage gives them only by consuming Parried" in server._own_skipped(own)
    assert summary["stats"]["combined_dps"] == 1000.0  # still shown
