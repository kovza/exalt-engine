"""Siphoning Strike, Boneshatter, Wing Blast and Magma Barrier give charges only in a build with their weapon
(src/exalt_engine/lua/skill_weapon.lua; Engage and Disengage are in test_parried.py)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from exalt_engine import pob_import, pobcode, server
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


STAFF, MACE, SWORD = item("Wrapped Quarterstaff"), item("Wooden Club"), item("Corroded Longsword")
BUCKLER, TARGE = item("Iron Buckler", "Weapon 2"), item("Hardwood Targe", "Weapon 2")
TOWER, CREST = item("Splintered Tower Shield", "Weapon 2"), item("Blazon Crest Shield", "Weapon 2")
FOCUS = item("Twig Focus", "Weapon 2")
TALISMAN = item("Changeling Talisman")
FACEBREAKER = {"unique": "Facebreaker", "slot": "Gloves"}
HOLLOW_PALM = item("Crimson Amulet", "Amulet", "Hollow Palm Technique")
WORDS = {"Siphoning Strike": "quarterstaff", "Boneshatter": "mace", "Wing Blast": "talisman", "Magma Barrier": "shield"}


def swap(it):
    return {**it, "slot": it["slot"] + " Swap"}


def score(items, *gems, **more):
    skill = "Charged Staff" if gems[0] in ("Siphoning Strike", "Wing Blast", "Killing Palm") else "Ancestral Warrior Totem"
    data = {"name": "x", "class": "Warrior", "ascendancy": "Titan", "level": 90, "main_skill": {"name": skill},
            "items": items, "other_skills": [{"gems": [g]} for g in gems], **more}
    return engine.score(CandidateBuild.model_validate(data).to_driver())


@needs_pob
@pytest.mark.parametrize("gem,has,items", [
    ("Siphoning Strike", True, [STAFF]),
    ("Siphoning Strike", True, [SWORD, swap(STAFF)]),
    ("Siphoning Strike", True, [HOLLOW_PALM]),
    ("Siphoning Strike", True, [SWORD, HOLLOW_PALM]),  # set 2's hands are empty
    ("Siphoning Strike", False, [SWORD, swap(MACE), HOLLOW_PALM]),
    ("Siphoning Strike", False, [SWORD]),
    ("Siphoning Strike", False, []),
    ("Boneshatter", True, [MACE]),
    ("Boneshatter", True, [item("Oak Greathammer")]),
    ("Boneshatter", True, [SWORD, swap(MACE)]),
    ("Boneshatter", True, [item("Dull Hatchet", "Weapon 1", "Counts as all One Handed Melee Weapon Types")]),
    ("Boneshatter", True, [FACEBREAKER]),
    ("Boneshatter", False, [SWORD, swap(STAFF), FACEBREAKER]),
    ("Boneshatter", False, [SWORD]),
    ("Boneshatter", False, []),
    ("Wing Blast", True, [TALISMAN]),
    ("Wing Blast", True, [STAFF, swap(TALISMAN)]),
    ("Wing Blast", False, [STAFF]),
    ("Wing Blast", False, []),
    ("Magma Barrier", True, [MACE, BUCKLER]),
    ("Magma Barrier", True, [MACE, TARGE]),
    ("Magma Barrier", True, [SWORD, swap(MACE), swap(BUCKLER)]),
    ("Magma Barrier", True, [MACE, TOWER]),  # any shield, though Path of Building lists only the first two
    ("Magma Barrier", True, [MACE, CREST]),
    ("Magma Barrier", False, [item("Withered Wand"), FOCUS]),
    ("Magma Barrier", False, [MACE]),
])
def test_each_skill_is_a_source_only_with_its_weapon(gem, has, items):
    result = score(items, gem)
    assert not [w for w in result["warnings"] if "unknown" in w or "not found" in w]
    need = result["resourceNeed"]
    if has:
        assert need["sources"] == [gem] and "needsWeapon" not in need
    else:
        assert need["sources"] == [] and need["needsWeapon"] == {"gem": gem, "weapon": WORDS[gem]}
        assert "needsParried" not in need


@needs_pob
@pytest.mark.parametrize("used", [{}, {"weapon_set": 2}])
def test_a_pasted_code_says_the_same_as_its_rebuilt_build(used):
    for items, sources in (([MACE], []), ([SWORD, swap(MACE), swap(BUCKLER)], ["Magma Barrier"])):
        xml = score(items, "Magma Barrier", **used)["xml"]
        rebuilt = pob_import.import_pob_code(pobcode.encode(xml)).build
        again = engine.score(CandidateBuild.model_validate(rebuilt).to_driver())
        assert engine.score_xml(xml)["resourceNeed"]["sources"] == sources == again["resourceNeed"]["sources"]


def spell_totem(items, gem):
    return CandidateBuild.model_validate({
        "name": "x", "class": "Sorceress", "ascendancy": "Stormweaver", "level": 90,
        "main_skill": {"name": "Fireball", "totem": {"name": "Spell Totem"}},
        "items": [item("Withered Wand"), *items], "other_skills": [{"gems": [gem]}]}).to_driver()


@needs_pob
def test_a_caster_with_spell_totem_needs_the_weapon_in_the_other_set():
    without = engine.score(spell_totem([], "Boneshatter"))["resourceNeed"]
    assert without["sources"] == [] and without["needsWeapon"] == {"gem": "Boneshatter", "weapon": "mace"}
    assert engine.score(spell_totem([swap(MACE)], "Boneshatter"))["resourceNeed"]["sources"] == ["Boneshatter"]
    # Wing Blast the same way, with a talisman
    assert engine.score(spell_totem([], "Wing Blast"))["resourceNeed"]["needsWeapon"]["weapon"] == "talisman"
    assert engine.score(spell_totem([swap(TALISMAN)], "Wing Blast"))["resourceNeed"]["sources"] == ["Wing Blast"]


@pytest.mark.slow
@needs_pob
def test_a_re_tune_keeps_the_shield_magma_barrier_needs():
    tuned = engine.optimize(spell_totem([BUCKLER], "Magma Barrier"), {"top_n": 1, "max_evaluations": 200})["variants"]
    assert tuned
    for variant in tuned:
        assert engine.score_xml(variant["xml"])["resourceNeed"]["sources"] == ["Magma Barrier"]


@needs_pob
def test_charges_for_a_kill_are_no_way_to_get_them_from_a_boss():
    def sources(skill, weapon, *gems):
        return score([weapon], *gems, main_skill={"name": skill})["resourceNeed"]["sources"]

    spear = item("Hardwood Spear")
    assert sources("Charged Staff", STAFF, "Killing Palm") == []
    assert sources("Eviscerate", SWORD, "Rending Dash") == []
    assert sources("Wind Serpent's Fury", spear, "Cull the Weak") == []
    # another way beside it still counts, and so does Boneshatter: it gives them for a Heavy Stun
    assert sources("Eviscerate", SWORD, "Rending Dash", "Combat Frenzy") == ["Combat Frenzy"]
    assert sources("Ancestral Warrior Totem", MACE, "Boneshatter") == ["Boneshatter"]


@needs_pob
def test_the_message_says_a_skill_gives_them_only_for_a_kill():
    def need(*gems):
        return score([SWORD], *gems, main_skill={"name": "Eviscerate"})["resourceNeed"]

    dash = need("Rending Dash")
    assert dash["onlyForKills"] == "Rending Dash" and "needsWeapon" not in dash
    why, _ = server._resource_verdict(dash)
    assert why.endswith("no way to gain Frenzy Charges in a boss fight: Rending Dash gives them only for a kill")
    assert "without kills (a boss gives none): a skill" in server._unverified_hint(why)
    # a gem the build can still make work is named first; one that gives another charge isn't named
    for gems in (("Rending Dash", "Engage"), ("Engage", "Rending Dash")):
        found = need(*gems)
        assert found["needsParried"] == "Engage" and "onlyForKills" not in found
    assert "onlyForKills" not in need("Killing Palm")
    assert server._resource_verdict(need("Rending Dash", "Combat Frenzy"))[0] is None


@needs_pob
@pytest.mark.parametrize("support,on,main,weapon,real", [
    ("Charged Sparks", "Killing Palm", "Charged Staff", STAFF, "Siphoning Strike"),
    ("Polar Sparks", "Killing Palm", "Charged Staff", STAFF, "Siphoning Strike"),
    ("Lunar Bombardment", "Rending Dash", "Eviscerate", SWORD, "Combat Frenzy"),
    ("Greatwolf's Bane", "Boneshatter", "Ancestral Warrior Totem", item("Shortsword"), "Magma Barrier"),  # (no mace)
])
def test_a_support_that_reacts_to_charges_gives_none(support, on, main, weapon, real):
    def sources(*groups):
        result = score([weapon, BUCKLER], on, main_skill={"name": main}, other_skills=[{"gems": g} for g in groups])
        assert not [w for w in result["warnings"] if "unknown" in w]
        return result["resourceNeed"]["sources"]

    assert sources([on, support]) == []
    assert sources([real, support]) == [real]  # the skill it's on still counts, when it gives them


@needs_pob
def test_charge_regulation_uses_charges_up():
    def sources(*gems):
        return score([STAFF], *gems, main_skill={"name": "Charged Staff"})["resourceNeed"]["sources"]

    assert sources("Charge Regulation") == []
    assert sources("Charge Regulation", "Siphoning Strike") == ["Siphoning Strike"]


@needs_pob
@pytest.mark.parametrize("support,wrong,right", [
    ("Ailith's Chimes", "Killing Palm", "Tempest Bell"),  # (it needs a skill that spends Combo)
    ("Guatelitzi's Ablation", "Killing Palm", "Pain Offering"),
])
def test_a_support_counts_only_on_a_skill_it_can_support(support, wrong, right):
    def need(*gems, **more):
        result = score([STAFF], support, main_skill={"name": "Charged Staff"}, other_skills=[{"gems": list(gems), **more}])
        assert not [w for w in result["warnings"] if "unknown" in w]
        return result["resourceNeed"]

    assert need(right, support)["sources"] == [support]
    assert need(right, support, weapon_sets=[2])["sources"] == [support]  # (a skill of the other weapon set counts too)
    found = need(wrong, support)
    assert found["sources"] == [] and found["fitsNoSkill"] == support and "onlyForKills" not in found
    why, _ = server._resource_verdict(found)
    assert why.endswith(f"in a boss fight: {support} isn't supporting any skill in its group")


@needs_pob
@pytest.mark.parametrize("support,on,weapon,main,held,other", [
    ("Enduring Impact I", "Boneshatter", "mace", "Fireball", item("Withered Wand"), MACE),
    ("Armour Break", "Shield Wall", "shield with armour", "Fireball", item("Withered Wand"), CREST),
    ("Ailith's Chimes", "Tempest Bell", "quarterstaff", "Fireball", item("Withered Wand"), STAFF),
    ("Enduring Impact I", "Blade of Night", "dagger", "Fireball", item("Withered Wand"), item("Glass Shank")),  # (its
    # second skill, an explosion, would take any weapon)
    ("Enduring Impact I", "Shockwave Totem", "martial weapon", "Fireball", item("Withered Wand"), MACE),  # (its skill
    # has another name)
    ("Enduring Impact I", "Duplicity", "dagger", "Fireball", item("Withered Wand"), item("Glass Shank")),  # (the buckler
    # goes with the dagger)
    ("Frenzied Riposte", "Rending Dash", "sword", "Wind Serpent's Fury", item("Hardwood Spear"), SWORD),
])
def test_a_support_counts_only_on_a_skill_the_build_has_the_weapon_for(support, on, weapon, main, held, other):
    def need(*items):
        data = {"name": "x", "class": "Sorceress", "ascendancy": "Stormweaver", "level": 90, "items": [held, *items],
                "main_skill": {"name": main, **({"totem": {"name": "Spell Totem"}} if main == "Fireball" else {})},
                "other_skills": [{"gems": [on, support]}]}
        result = engine.score(CandidateBuild.model_validate(data).to_driver())
        assert not [w for w in result["warnings"] if "unknown" in w or "not found" in w]
        return result["resourceNeed"]

    without = need(BUCKLER)
    assert without["sources"] == []
    if on != "Boneshatter":  # (it gives charges itself, so it's the one named)
        assert without["needsWeapon"] == {"gem": on, "weapon": weapon, "support": support}
        why, _ = server._resource_verdict(without)
        assert f"{support} supports {on}, which can be used only with a {weapon}, and this build doesn't have one" in why
        assert f"a {weapon} (in either weapon set)" in server._unverified_hint(why)
    assert support in need(BUCKLER, swap(other))["sources"]  # the other weapon set will do


@needs_pob
def test_a_support_can_lack_both_a_parry_and_the_weapon():
    result = score([item("Hardwood Spear")], "Frenzied Riposte", main_skill={"name": "Wind Serpent's Fury"},
                   other_skills=[{"gems": ["Rending Dash", "Frenzied Riposte"]}])
    why, _ = server._resource_verdict(result["resourceNeed"])
    assert "Frenzied Riposte gives them only by consuming Parried" in why
    assert "and Frenzied Riposte supports Rending Dash, which can be used only with a sword, and this build doesn't" in why
    assert "give the build something that applies Parried and a sword (in either weapon set)" in server._unverified_hint(why)


@needs_pob
def test_every_weapon_requirement_reads_well_in_the_message(tmp_path):
    """A new one must be looked at: what it takes (RULES in skill_weapon.lua) and how it reads after "only with a"."""
    gems = (engine.pob_dir / "src" / "Data" / "Gems.lua").read_text()
    found = sorted(set(re.findall(r'weaponRequirements = "([^"]*)"', gems)) - {"The Unborn Lich"})  # (no weapon)
    lua = Path(server.__file__).parent / "lua" / "skill_weapon.lua"
    script = tmp_path / "words.lua"
    script.write_text("local m = dofile(arg[1]); for i = 2, #arg do print(m.word(arg[i])) end")
    words = subprocess.run([engine.luajit, str(script), str(lua), *found], capture_output=True, text=True, check=True)
    assert dict(zip(found, words.stdout.splitlines(), strict=True)) == {
        "Any Martial Weapon": "martial weapon", "Any Martial Weapon, Unarmed": "martial weapon",
        "Any Melee Martial Weapon": "melee martial weapon", "Any Melee Martial Weapon or Unarmed": "melee martial weapon",
        "Any Shield": "shield", "Any non-Talisman Martial Weapon": "non-talisman martial weapon",
        "Any non-Talisman Melee Martial Weapon": "non-talisman melee martial weapon", "Armoured Shield": "shield with armour",
        "Bow": "bow", "Buckler, Targe": "buckler or targe", "Crossbow": "crossbow", "Dagger": "dagger",
        "Dagger & Parrying Shield, Dual Daggers": "dagger", "Dual Swords": "pair of swords",
        "Dual Swords, Two Hand Sword": "sword", "One Hand Mace": "one-handed mace", "One Hand Mace, Two Hand Mace": "mace",
        "One Hand Sword": "one-handed sword", "One Hand Sword, Two Hand Sword": "sword", "Quarterstaff": "quarterstaff",
        "Spear": "spear", "Spear, Bow": "spear or bow", "Spear, Bow, Crossbow": "spear or bow or crossbow",
        "Talisman": "talisman", "Two Hand Mace": "two-handed mace", "Two Hand Sword": "two-handed sword",
        "Unarmed": "free main hand"}


@needs_pob
def test_no_other_skill_has_the_line_that_doesnt_say_for_a_kill():
    """A new skill with it must be looked at: does it give the charges for a kill?"""
    found = set()
    for path in (engine.pob_dir / "src" / "Data" / "Skills").glob("*.lua"):
        for block in path.read_text().split('\nskills["')[1:]:
            if re.search(r"skill_grant_X_\w+_charges_against_unique_monsters", block):
                found.add(block.split('"')[0])
    assert found == {"BoneshatterPlayer", "KillingPalmPlayer", "RendingDashPlayer", "CullTheWeakPlayer"}


@needs_pob
def test_the_skills_are_as_path_of_building_lists_them():
    """A renamed skill, or one that takes another weapon, must be looked at again."""
    text = (engine.pob_dir / "src" / "Data" / "Skills" / "act_str.lua").read_text() + "".join(
        (engine.pob_dir / "src" / "Data" / "Skills" / f"act_{a}.lua").read_text() for a in ("dex", "int"))
    found = {}
    for skill in ("Engage", "Disengage", "SiphoningStrike", "Boneshatter", "WingBlast", "MagmaBarrier"):
        block = text.split(f'skills["{skill}Player"] = {{')[1].split("weaponTypes = {")[1].split("}")[0]
        found[skill] = sorted(re.findall(r'\["([^"]+)"\] = true', block))
    assert found == {"Engage": ["One Hand Sword", "Two Hand Sword"], "Disengage": ["Spear"],
                     "SiphoningStrike": ["Quarterstaff"], "Boneshatter": ["One Hand Mace", "Two Hand Mace"],
                     "WingBlast": ["Talisman"],
                     "MagmaBarrier": ["Buckler", "Targe"]}
    # (its gem data has the game's own rule for that one)
    gems = (engine.pob_dir / "src" / "Data" / "Gems.lua").read_text()
    block = gems.split('grantedEffectId = "MagmaBarrierPlayer"')[1].split("\n\t},")[0]
    assert 'weaponRequirements = "Any Shield"' in block


@pytest.mark.parametrize("gem", WORDS)
def test_the_message_and_its_fix(gem):
    raw = {"skill": "Ancestral Warrior Totem", "neededBy": "Ancestral Warrior Totem", "resource": "endurance charge",
           "amount": 3, "sources": [], "needsWeapon": {"gem": gem, "weapon": WORDS[gem]}}
    for placing in ({}, {"placing": True}):
        why, _ = server._resource_verdict({**raw, **placing})
        assert why.endswith(f": {gem} can be used only with a {WORDS[gem]}, which this build doesn't have")
        assert f"give the build a {WORDS[gem]} (in either weapon set), or another way" in server._unverified_hint(why)
