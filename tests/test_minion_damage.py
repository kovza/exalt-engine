"""A build whose damage is its companion's or minions' is told that isn't supported yet, instead of a Boss DPS of 0."""

import shutil

import pytest

from exalt_engine import server
from exalt_engine.build_format import CandidateBuild
from exalt_engine.goal import get_goal
from exalt_engine.pob import PobEngine

engine = PobEngine()
needs_pob = pytest.mark.skipif(not engine.pob_dir.is_dir() or shutil.which(engine.luajit) is None,
                               reason="run scripts/setup_pob.sh first")


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def build(skill):
    return CandidateBuild.model_validate({"class": "Witch", "level": 90, "main_skill": {"name": skill}})


def summary(skill):
    return server._summarise(engine.score(build(skill).to_driver()))


def notes(found):
    return [w for w in found["warnings"] if w.startswith("Not supported yet: ")]


@needs_pob
@pytest.mark.parametrize(("skill", "kind", "ends"), [
    ("Wolf Pack", "companion", "Path of Building shows what its companion deals (one of them, for a pack)"),
    ("Raise Zombie", "minion", "Path of Building shows what one of its minions deals"),
    ("Tamed Companion", "companion", "Path of Building shows its damage with its beast chosen there"),
    ("Summon Spectre", "minion", "Path of Building shows its damage with its monster chosen there"),
])
def test_a_minion_skill_gets_a_note_instead_of_a_number(skill, kind, ends):
    found = summary(skill)
    assert found["damage_not_supported"]["kind"] == kind
    assert "combined_dps" not in found["stats"] and found["stats"]["life"] > 0
    note, = notes(found)
    assert f"doesn't count {kind} damage" in note and note.endswith(ends) and len(note) <= 400  # the card would cut it
    assert server._summary_notes(found)["not_supported"] == note  # the viewer's
    assert not {"damage_split", "full_dps", "unverified", "main_skill_not_modelled", "cannot_sustain"} & set(found)
    assert not any("doesn't compare with tuned builds'" in w for w in server._no_damage_if_unplayable(found)["warnings"])
    assert get_goal().score(found) == 0
    assert server._broken_reason(found, build(skill), 0.0).startswith(f"{kind.capitalize()} damage isn't supported yet")


@needs_pob
@pytest.mark.parametrize("skill", ["Spark", "Unearth", "Pain Offering", "Skeletal Cleric", "Sacrifice"])
def test_other_skills_are_as_before(skill):
    found = summary(skill)
    assert "damage_not_supported" not in found and not notes(found)
    assert "combined_dps" in found["stats"]
    if skill not in ("Spark", "Unearth"):  # (these two have damage of their own)
        found["playability"] = {"playable": True, "problems": []}
        assert "deals no damage in Path of Building" in server._broken_reason(found, build(skill), 0.0)


@needs_pob
def test_the_name_is_the_main_skills_own():
    """Path of Building keeps the last beast it worked out in the skill's shared data, across builds too."""
    assert summary("Tamed Companion")["main_skill"] == "Tamed Companion"
    assert summary("Summon Spectre")["main_skill"] == "Summon Spectre"
    assert summary("Raise Zombie")["main_skill"] == "Raise Zombie"


def test_the_note_beside_a_shortage_doesnt_promise_a_number():
    def shown(**extra):
        found = {"stats": {}, "warnings": [], "playability": {"problems": [{"kind": "attribute", "text": "short"}]}, **extra}
        return server._no_damage_if_unplayable(found)["playability"]["note"]
    assert shown(damage_not_supported={"kind": "minion"}) == "these would stop the build being played as built"
    assert shown() == "no damage is shown until these are fixed"


def test_a_build_that_cant_be_played_keeps_the_note_in_the_viewer():
    found = {"damage_not_supported": {"kind": "minion"}, "warnings": [],
             "playability": {"playable": False, "problems": [{"kind": "attribute", "text": "short"}]}}
    notes = server._summary_notes(found)
    assert notes["problems"] == ["short"] and notes["not_supported"].startswith("Not supported yet: ")


def test_a_saved_builds_viewer_note():
    assert server._saved_notes({"damage_not_supported": {"kind": "companion"}})["not_supported"].startswith("Not supported yet")
    for other in (None, {}, {"stats": {}}, "x"):  # (an ordinary build's viewer page is as before)
        assert server._saved_notes(other) is None


def test_older_notes_dont_hide_the_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path))
    builds = server._builds()
    bid = builds.put("eNrsome_code")
    builds.put_notes(bid, {"runes_note": "r", "unverified": "u", "assumptions": ["a"], "full_dps": {"total": 1}})
    server._keep_notes(bid, {"not_supported": "why"}, replace=False)
    assert builds.get_notes(bid) == {"runes_note": "r", "not_supported": "why"}
    server._keep_notes(bid, {"runes_note": "other"}, replace=False)  # an ordinary scoring still leaves them alone
    assert builds.get_notes(bid) == {"runes_note": "r", "not_supported": "why"}


def test_it_comes_before_what_the_build_is_short_of():
    found = {"damage_not_supported": {"kind": "companion"}, "playability": {"problems": [{"kind": "attribute", "text": "short"}]}}
    reason = server._broken_reason(found, build("Tamed Companion"), 0.0)
    assert reason.startswith("Companion damage isn't supported yet") and "The build isn't at fault" in reason and "short" not in reason


def test_odd_answers_from_the_driver_say_nothing():
    for raw in (None, [], "companion", {}, {"kind": "totem"}, {"kind": 3}):
        assert server._minion_damage(raw) is None
    assert server._minion_damage({"kind": "minion", "choose": "x"}) == {"kind": "minion"}
