"""Skills a totem uses (lua/totem.lua, issue #30): the import, what one totem does and costs, and which build goes first.

Tests that run Path of Building are skipped if it isn't set up, like tests/test_engine.py.
"""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from exalt_engine import playability, pob_import, pobcode, server, tuning
from exalt_engine.build_format import CandidateBuild
from exalt_engine.optimize import apply_variant
from exalt_engine.pob import PobEngine

engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
slow = pytest.mark.slow
WARRIOR = {"name": "x", "class": "Warrior", "ascendancy": "Titan", "level": 90,
           "items": [{"base": "Massive Greathammer", "slot": "Weapon 1"}]}
CASTER = {"name": "x", "class": "Sorceress", "ascendancy": "Stormweaver", "level": 90,
          "items": [{"base": "Gelid Staff", "slot": "Weapon 1"}]}
CROSSBOW = {"name": "x", "class": "Mercenary", "ascendancy": "Witchhunter", "level": 90,
            "items": [{"base": "Desolate Crossbow", "slot": "Weapon 1"}]}
AWT, SPELL, CANNON = "Ancestral Warrior Totem", "Spell Totem", "Mortar Cannon"


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def made(build, skill, totem=None, supports=(), **extra):
    main = {"name": skill, "supports": list(supports), **({"totem": {"name": totem}} if totem else {})}
    return CandidateBuild.model_validate({**build, "main_skill": main, **extra})


def score(build, skill, totem=None, supports=(), **extra):
    return engine.score(made(build, skill, totem, supports, **extra).to_driver())


def main_group(xml):
    """(the document, its main skill group)"""
    root = ET.fromstring(xml)
    at = int(next(root.iter("Build")).get("mainSocketGroup"))
    return root, list(root.iter("Skill"))[at - 1]


def second_skill(result):
    """The same build scored as its main group's second skill."""
    root, group = main_group(result["xml"])
    group.set("mainActiveSkill", "2")
    return engine.score_xml(ET.tostring(root, encoding="unicode"))


# -- the import ---------------------------------------------------------------------


@needs_pob
@pytest.mark.parametrize("build, skill, totem", [(WARRIOR, "Sunder", AWT), (CASTER, "Spark", SPELL), (CROSSBOW, "Explosive Grenade", CANNON)])
def test_a_totem_survives_every_way_round(build, skill, totem):
    first = score(build, skill, totem)
    assert first["mainSkill"] == skill and first["totem"]["held"] and first["totem"]["name"] == totem
    code = pobcode.encode(first["xml"])
    imported = pob_import.import_pob_code(code)
    assert imported.build["main_skill"]["totem"] == {"name": totem, "level": 20, "quality": 0}
    assert not any(totem in (g if isinstance(g, str) else g["name"]) for s in imported.build["other_skills"] for g in s["gems"])
    again = engine.score(imported.candidate().to_driver())
    pasted = engine.score_xml(first["xml"])
    for other in (again, pasted):
        assert other["stats"]["CombinedDPS"] == pytest.approx(first["stats"]["CombinedDPS"], rel=1e-4)
        assert other["manaSustain"]["costPerSecond"] == pytest.approx(first["manaSustain"]["costPerSecond"], rel=1e-4)
    assert server._summarise(first)["main_skill"].startswith(f"{skill} (") and server._summarise(first)["main_skill"].endswith(f"{totem})")


@needs_pob
def test_the_skill_a_totem_uses_is_found_past_a_gem_with_several_skills():
    # "main active skill" counts skills: Ancestral Cry gives three, so the fifth of [totem, cry, Sunder] is Sunder
    first = score(WARRIOR, "Sunder", AWT)
    root, group = main_group(first["xml"])
    cry = main_group(score(WARRIOR, "Ancestral Cry")["xml"])[1].find("Gem")
    group.insert(1, cry)
    for pick, skill in ((5, "Sunder"), (2, "Ancestral Cry")):
        group.set("mainActiveSkill", str(pick))
        main = pob_import.import_pob_xml(ET.tostring(root, encoding="unicode")).build["main_skill"]
        assert main["name"] == skill and main["totem"]["name"] == AWT
    group.set("mainActiveSkill", "1")  # the totem itself
    main = pob_import.import_pob_xml(ET.tostring(root, encoding="unicode")).build["main_skill"]
    assert main["name"] == AWT and "totem" not in main


@needs_pob
def test_a_totem_that_cant_use_the_skill_is_said_and_never_scored():
    lost = score(WARRIOR, "Sunder", AWT, ["Vruun's Inevitability"])
    problems = server._summarise(lost)["playability"]["problems"]
    assert problems[0]["kind"] == "totem" and "Ancestral Warrior Totem can't use Sunder" in problems[0]["text"]
    assert playability.structural(problems)  # (refused before any optimizing)
    # ... and when the skill itself is the reason, the supports aren't blamed
    text = server._summarise(score(WARRIOR, "Ancestral Cry", AWT))["playability"]["problems"][0]["text"]
    assert "it uses mace attacks only" in text and "with these supports" not in text
    fine = server._summarise(score(WARRIOR, "Sunder", AWT, ["Heavy Swing"]))
    assert not any(p["kind"] == "totem" for p in fine["playability"]["problems"])


# -- one totem's damage ---------------------------------------------------------------


@needs_pob
def test_an_ancestral_warrior_totem_waits_between_attacks():
    # "Conjures a spirit warrior every 150% of socketed Attack time"
    supports = ["Bleed III", "Brutality II"]
    alone, held = score(WARRIOR, "Sunder", None, supports), score(WARRIOR, "Sunder", AWT, supports)
    assert held["stats"]["Speed"] == pytest.approx(alone["stats"]["Speed"] * 2 / 3, rel=0.02)
    assert held["damageSplit"]["hit"] == pytest.approx(alone["damageSplit"]["hit"] * 2 / 3, rel=0.01)
    # bleeding is worked out again at that rate (it isn't cut by a third, and it isn't lost)
    assert 0 < held["damageSplit"]["bleed"] <= alone["damageSplit"]["bleed"]
    assert held["damageSplit"]["bleed"] > alone["damageSplit"]["bleed"] * 0.7


@needs_pob
def test_one_totem_is_counted_whatever_the_build_says():
    one = score(WARRIOR, "Sunder", AWT)
    many = score(WARRIOR, "Sunder", AWT, config={"TotemsSummoned": 7})
    for key in ("CombinedDPS", "TotalEHP", "Life"):
        assert many["stats"].get(key) == one["stats"].get(key)
    assert "TotemsSummoned" not in one["xml"]  # (nor written into the code)


# -- its mana -------------------------------------------------------------------------


@needs_pob
def test_the_player_pays_for_every_use_a_totem_makes():
    for build, skill, totem in ((WARRIOR, "Sunder", AWT), (CASTER, "Spark", SPELL)):
        held = score(build, skill, totem)
        mana = held["manaSustain"]
        assert mana["costPerSecond"] == pytest.approx(mana["costPerUse"] * held["stats"]["Speed"], rel=0.02)
        assert "placing" not in mana  # (they cost no mana to place)
    # Mortar Cannon halves the grenade's cost, and costs mana to place (60 every 12 s)
    alone, held = score(CROSSBOW, "Explosive Grenade"), score(CROSSBOW, "Explosive Grenade", CANNON)
    mana = held["manaSustain"]
    assert mana["costPerUse"] == pytest.approx(alone["manaSustain"]["costPerUse"] / 2, abs=1)
    assert mana["placing"] == pytest.approx(5)
    assert mana["costPerSecond"] == pytest.approx(mana["costPerUse"] * held["stats"]["Speed"] + 5, rel=0.02)


@needs_pob
def test_a_totem_gem_with_a_part_that_hits():
    placing = score(WARRIOR, "Shockwave Totem")
    assert placing["manaSustain"]["costPerSecond"] == pytest.approx(placing["manaSustain"]["costPerUse"] / 12, rel=0.01)
    slam = second_skill(placing)
    mana = slam["manaSustain"]
    assert slam["totem"]["name"] == "Shockwave Totem" and "held" not in slam["totem"]
    assert mana["placing"] == pytest.approx(30 / 12) and mana["costPerSecond"] == pytest.approx(
        mana["costPerUse"] * slam["stats"]["Speed"] + 30 / 12, rel=0.02)
    # a ballista's bolts cost nothing: only placing it does, and the note says so
    bolts = second_skill(score(CROSSBOW, "Siege Ballista"))
    assert bolts["manaSustain"]["costPerSecond"] == pytest.approx(121 / 12, rel=0.01)
    assert any("bolts are taken to cost no mana" in w for w in server._summarise(bolts)["warnings"])
    # the limit is the placing part's (Ancestral Bond raises it to 2): the part that hits has none of its own
    bond = {"passives": ["Ancestral Bond"], "items": [*CROSSBOW["items"], {
        "base": "Solar Amulet", "mods": ["+300 to Spirit", "Regenerate 500 Mana per second"], "slot": "Amulet"}]}
    whole = score(CROSSBOW, "Siege Ballista", **bond)
    assert whole["totem"]["limit"] == second_skill(whole)["totem"]["limit"] == 2
    assert whole["totem"]["keeps"] == second_skill(whole)["totem"]["keeps"] == 2


@needs_pob
def test_placing_paid_in_life_follows_path_of_building():
    def life(line=None):
        ring = {"base": "Iron Ring", "mods": [line], "slot": "Ring 1"}
        held = score(CROSSBOW, "Explosive Grenade", CANNON, ["Lifetap"], items=[*CROSSBOW["items"], *([ring] if line else [])])
        return held["manaSustain"]["life"]["costPerSecond"]
    # the cost moves to life before mana's own modifiers, so what makes mana cheaper changes nothing here
    plain = life()
    assert plain == pytest.approx(24.76, abs=0.01) and life("30% increased Mana Cost Efficiency") == plain
    assert life("30% increased Cost Efficiency") < plain


@needs_pob
def test_a_channelled_spells_cost_stays_per_second():
    held = score(CASTER, "Flameblast", SPELL)
    # 57 a second at level 20; Spell Totem's 25% less cast speed lowers it, as Flameblast's cost follows cast speed
    assert held["manaSustain"]["costPerSecond"] == pytest.approx(57 * 0.75, rel=0.01)


@needs_pob
def test_font_of_mana_pays_for_the_skill_while_you_stand_near():
    without = score(WARRIOR, "Sunder", AWT, ["Heavy Swing"])["manaSustain"]
    result = score(WARRIOR, "Sunder", AWT, ["Heavy Swing", "Font of Mana"])
    mana = result["manaSustain"]
    assert "font" not in without and mana["font"]["perSecond"] > 0
    assert mana["income"] == pytest.approx(without["income"] + mana["font"]["perSecond"], rel=0.01)
    text = server._sustain_verdict({**mana, "manaDeficit": 5, "deficit": 5})
    assert "Font of Mana" in text and "while you stand near the totem" in text
    summary = server._summarise({**result, "manaSustain": {**mana, "deficit": 0, "manaDeficit": 0, "needsFont": True}})
    assert any("within 4 metres of a totem" in w for w in summary["warnings"])
    # ... and isn't also listed as left out
    assert not any(u["gem"] == "Font of Mana" for u in summary.get("not_modelled") or [])
    # it does nothing for a skill you use yourself
    assert "font" not in score(WARRIOR, "Sunder", None, ["Font of Mana"])["manaSustain"]


# -- charges, and how many totems -----------------------------------------------------


@needs_pob
def test_charges_to_place_a_totem_and_ancestral_bond():
    plain = score(WARRIOR, "Sunder", AWT)
    summary = server._summarise(plain)
    assert "doesn't count the 3 Endurance Charges it takes to place each Ancestral Warrior Totem" in summary["unverified"]
    assert "Ancestral Bond" in summary["unverified"] and "per use" not in summary["unverified"].split("; also")[0]
    assert plain["totem"]["keeps"] == 1 and any("more than one totem isn't assumed" in w for w in summary["warnings"])
    assert "or take the Ancestral Bond passive" in server._unverified_hint(summary["unverified"])
    spell = server._summarise(score(CASTER, "Spark", SPELL))
    assert "Power or Endurance Charge" in spell["unverified"] and any("20% more damage" in w for w in spell["warnings"])
    # with Ancestral Bond none are needed, and the build's Spirit and mana say how many it keeps up
    bond = {"passives": ["Ancestral Bond"]}
    one = score(WARRIOR, "Sunder", AWT, **bond)
    assert "resourceNeed" not in one and one["totem"]["bond"] and one["totem"]["keeps"] == 1
    # (its mana doesn't pay for even one, so it isn't said to)
    assert server._sustain_verdict(one["manaSustain"]) and not any("pays for one" in w for w in server._summarise(one)["warnings"])
    assert not any("Endurance Charge" in w for w in server._summarise(one)["warnings"])
    many = score(WARRIOR, "Sunder", AWT, **bond, items=[
        *WARRIOR["items"], {"base": "Solar Amulet", "mods": ["+300 to Spirit", "Regenerate 500 Mana per second"], "slot": "Amulet"}])
    assert many["totem"]["keeps"] > one["totem"]["keeps"]


def test_a_need_with_a_source_is_an_assumption():
    need = {"skill": "Sunder", "neededBy": AWT, "placing": True, "resource": "endurance charge", "amount": 3, "sources": ["Boneshatter"]}
    why, assumes = server._resource_verdict(need)
    assert why is None and assumes.startswith("Assumes: you always have the 3 Endurance Charges it takes to place each Ancestral Warrior Totem (from Boneshatter)")


def raw(keeps=1, name=AWT, bond=True, dps=1000.0, dot=0.0, **extra):
    return {"stats": {"CombinedDPS": dps}, "mainSkill": "Sunder", "damageSplit": {"hit": dps - dot, "bleed": dot, "combined": dps},
            "totem": {"held": True, "name": name, "keeps": keeps, "bond": bond, **extra}}


def test_what_a_totem_build_says_about_its_number():
    summary = server._summarise(raw(5, dot=200.0))
    assert summary["totem"]["totems_total"] == 800 * 5 + 200  # damage over time counts once
    assert summary["main_skill"] == "Sunder (used by Ancestral Warrior Totem)"
    assert summary["stats"]["combined_dps"] == 1000  # one totem's: the total is never shown
    text = " ".join(server._assumptions([], None, None, summary["warnings"]))
    assert "keep up to 5 totems standing" in text and "damage in play is higher" in text and "4,200" not in text and "4200" not in text
    assert "leaves out the wait between a totem's attacks" in text
    assert "pays for one totem at a time" in " ".join(server._summarise(raw(1))["warnings"])
    cannon = server._summarise(raw(1, CANNON, False, ready=6, lasts=12))
    assert "unverified" not in cannon and any("share the grenade's cooldown" in w for w in cannon["warnings"])
    assert "takes 13.0 s to be placed again" in server._summarise(raw(1, CANNON, False, ready=13, lasts=12))["unverified"]


# -- which build goes first (improve) ---------------------------------------------------


def attempt(score, total=None, keeps=None, why=None, **extra):
    totem = {"name": AWT, "held": True, "keeps": keeps or 1, "totems_total": total} if total else None
    return tuning.Attempt(round=0, score=score, stats={}, unverified=why, cannot_sustain=why, totem=totem, pob_code="c", **extra)


OWN = {"name": AWT, "held": True, "keeps": 5, "totems_total": 5000.0}


def improve_run(*variations, total=5000.0, re_tuned=900):
    own = attempt(1000, total, 5, kept_own={"re_tuned": re_tuned, "lasting": 1000, "totems_total": total,
                                            "totem_reference": OWN if total else None,
                                            "totem": {"name": AWT, "held": True, "keeps": 1, "totems_total": re_tuned}})
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Sunder"}, own, baseline=True)
    for i, a in enumerate(variations):
        run.add_concept(f"V{i}", "i", {"boss": "Sunder"}, a)
    return run


def close(run):
    while run.phase == tuning.FIRST_PASS:  # (a run with few concepts is asked once for more)
        run.close_first_pass()


@pytest.mark.parametrize("variation, wins", [
    (attempt(2000, 2000, 1), False),    # hits twice as hard, but one totem where theirs keeps five
    (attempt(1500, 5040, 4), False),    # over theirs, by under 1%
    (attempt(1500, 5060, 4), True),     # ahead on both
    (attempt(900, 9000, 10), False),    # more with all up, but not on Boss DPS
    (attempt(4000), False),             # a skill you use yourself: its own number is all it has
    (attempt(6000), True),
])
def test_a_build_goes_before_a_totem_build_only_when_it_wins_with_all_totems_counted(variation, wins):
    run = improve_run(variation)
    assert run.may_replace_own(variation) is wins
    assert run.best()[1] is (variation if wins else run.baseline().best)
    behind = variation.score > 1000 and not wins
    assert [a for _, a in run.totem_rivals(run.best())] == ([variation] if behind else [])
    # without a build that keeps several up this rule says nothing
    alone = improve_run(variation, total=None)
    assert not alone.loses_with_totems(variation) and alone.may_replace_own(variation) is (variation.score > 1010)


def test_a_blocked_build_never_changes_the_answer():
    good, blocked = attempt(1500, 6000, 4), attempt(3000, 3000, 1)
    run = improve_run(blocked, good)
    assert run.best()[1] is good and run.leader().name == "V1"
    assert [c.name for c, _ in run.totem_rivals(run.best())] == ["V0"]
    # a round that may not go first never hides one that may
    run = improve_run(good)
    close(run)
    out = run.record_round("c2", replace(blocked))
    assert run.best_of(run.concept("c2")) is good and "with all the totems each can keep up" in out["verdict"]


def test_a_blocked_build_never_sets_the_first_pass_bar():
    winner = attempt(1400, 7000, 5)
    # their re-tuned copy, or another variation, that hits harder but keeps one up: neither may knock the winner out
    for run in (improve_run(winner, re_tuned=2900), improve_run(attempt(4000), winner)):
        close(run)
        mine = next(c for c in run.concepts if c.attempts[0] is winner)
        assert mine.status == tuning.KEPT and run.best()[1] is winner
    assert server._picked_because(run, (mine, winner, None)) == (
        "the strongest build that also deals more than yours with all the totems each can keep up")
    # ... nor take both tuning slots
    run = improve_run(attempt(1900), attempt(1800), winner)
    close(run)
    assert run.concepts[3].status == tuning.KEPT
    # with nothing else to go by they are tuned as before, and the round says why it can't win yet
    run = improve_run(attempt(1900), attempt(1800))
    close(run)
    assert len(run.active()) == 2
    note = server._totem_verdict(run, run.concepts[1].attempts[0])
    assert "can't be the answer as it is" in note and server._totem_verdict(run, run.baseline().best) is None
    # (one that is weaker with one totem too isn't said to hit harder)
    assert run.loses_with_totems(attempt(900, 4500, 5)) and server._totem_verdict(run, attempt(900, 4500, 5)) is None


def test_a_blocked_build_whose_mana_may_not_last_is_in_one_list():
    a = attempt(3000, 3000, 1, f"{tuning.CANT_SUSTAIN}: x",
                sustain_fix={"over_limit": True, "damage_before": 3000, "damage_after": 1500, "totems_total": 1500})
    run = improve_run(a)
    assert run.unverified_rivals() == [] and [x for _, x in run.totem_rivals(run.best())] == [a]


@needs_pob
def test_the_total_is_right_with_a_culling_support():
    # (Path of Building's multiplier isn't a round number: rounded to 1.05, part of the hits counted once)
    culls = score(WARRIOR, "Sunder", AWT, ["Culling Strike I"])
    split = culls["damageSplit"]
    assert split["cullMultiplier"] == 1.05 and culls["totem"]["times"] == pytest.approx(1 / 0.95)
    culls["totem"]["keeps"] = 4
    dot = sum(split.get(k) or 0 for k in ("bleed", "ignite", "poison", "otherDot", "skillDot")) / 0.95
    dps = culls["stats"]["CombinedDPS"]
    assert server._totem_summary(culls, culls["stats"])["totems_total"] == pytest.approx(4 * (dps - dot) + dot, rel=2e-4)


def test_the_reason_a_build_stays_behind_is_the_true_one():
    theirs = {"keeps": 5, "totems_total": 5000}
    step = lambda score, keeps, total: server._totem_step({"keeps": keeps, "totems_total": total}, score, theirs)  # noqa: E731
    assert server._totems_text(step(2000, 1, 2000)) == (
        "one of its totems hits harder, but it can keep up 1 totem where yours keeps up 5, so yours deals more in a fight")
    # four totems of 1,500 would be more: it's the damage over time, which counts once
    for keeps in (4, 6):
        text = server._totems_text(step(1500, keeps, 4000))
        assert "damage is over time" in text and "more totems don't add to" in text and f"it can keep up {keeps} totems, yours 5" in text
    # more with all of them up, but by under 1%: not "yours deals more"
    text = server._totems_text(step(1005, 5, 5025))
    assert "under 1% more than yours, too little" in text and "yours deals more" not in text
    assert "no totem uses its skill" in server._totems_text(server._totem_step(None, 4000, theirs))


def test_an_import_goes_on_when_the_totem_cant_be_checked(monkeypatch):
    import asyncio

    async def stopped(*_):
        raise server.EngineFailure("stopped")
    monkeypatch.setattr(server, "_plain_summary", stopped)
    imported = pob_import.ImportResult(made(WARRIOR, "Sunder", AWT).model_dump(by_alias=True, mode="json"))
    assert asyncio.run(server._with_working_totem(imported)) is imported


def test_the_version_that_pays_for_its_mana_is_the_one_whose_totems_count():
    why = f"{tuning.CANT_SUSTAIN}: x"
    fix = lambda total: {"over_limit": True, "damage_before": 3000, "damage_after": 1500, "totems_total": total}  # noqa: E731
    for total, loses in ((1500, True), (6000, False)):
        a = attempt(3000, 3000, 1, why, sustain_fix=fix(total))
        assert improve_run(a).loses_with_totems(a) is loses
    # one with no version that lasts isn't judged by its totems: it can't go before a build whose mana lasts anyway
    a = attempt(3000, 3000, 1, why)
    run = improve_run(a)
    assert not run.loses_with_totems(a) and run.best()[1] is run.baseline().best


def test_an_alternative_is_offered_only_when_it_wins_with_all_totems_too():
    for total, offered in ((None, False), (6000, True)):
        run = improve_run()
        run.request["skill"] = "Sunder"
        run.add_concept("Alt", "i", {"boss": "Boneshatter", "clear": "Sunder"}, attempt(3000, total, 2), alternative=True)
        row = run.alternatives()[0]
        assert row["offered"] is offered and ("all the totems" in row.get("note", "")) is not offered


def version(score, keeps=1, total=None, lasts=True, **extra):
    totem = {"name": AWT, "held": True, "keeps": keeps, "totems_total": total or score * keeps}
    why = {} if lasts else {"cannot_sustain": f"{tuning.CANT_SUSTAIN}: x", "unverified": f"{tuning.CANT_SUSTAIN}: x"}
    return {"build": made(WARRIOR, "Sunder", AWT), "score": score, "xml": f"<b{score}/>", "source": "x", "conditions": [], "mana": None,
            "pob_code": f"code{score}", "changes": [], "runners_up": [], "sustain_fix": None,
            "summary": {"stats": {"combined_dps": score}, "warnings": [], "playability": {"playable": True, "problems": []},
                        "totem": totem, **why}, **extra}


SWAP = [{"from": "Fork", "to": "Heft"}]


def test_their_totem_build_is_kept_when_the_others_keep_fewer_up(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    out = server._with_own_build(version(2000), version(1000, 5), [version(1500, 3, swaps=SWAP)])
    kept = server._attempt(out)
    assert kept.score == 1000 and tuning.own_words(kept) == "as you gave it" and kept.kept_own["totems_total"] == 5000
    assert [(x["score"], x["pob_code"]) for x in kept.totem_behind] == [(2000, "code2000"), (1500, pobcode.encode("<b1500/>"))]
    assert "it can keep up 1 totem where yours keeps up 5" in kept.totem_behind[0]["why"]
    assert "scored 2,000 with one totem, but it can keep up 1 totem where yours keeps up 5, so yours was kept" in server._kept_own_text(kept)
    # a set of supports that loses with all totems up never raises what others must beat
    assert kept.kept_own["lasting"] == 1000
    # ... and is said that way beside a build that does win
    better = server._attempt(server._with_own_build(version(3000, 4), version(1000, 5), [version(1500, 3, swaps=SWAP)]))
    assert better.score == 3000 and better.as_given["totems_total"] == 5000 and not better.totem_behind
    run = tuning.Run.new({"mode": "improve"})
    run.add_concept("Mine", "i", {"boss": "Sunder"}, better, baseline=True)
    assert "With all of them up your build deals more as you gave it" in server._show_own_supports(run, better)["summary"]
    # a version made here must beat the most their own versions deal with all totems up, better supports included
    out = server._with_own_build(version(1600, 4, 6000), version(1000, 5), [version(1500, 6, swaps=SWAP)])
    assert out["score"] == 1500 and out["kept_own"]["totems_total"] == 9000 and [x["score"] for x in out["totem_behind"]] == [1600]
    assert "your build with better supports keeps up 6" in out["totem_behind"][0]["why"]
    # ... and when that version of theirs keeps up a single, much stronger totem, the ordinary 1% rule is the same rule
    out = server._with_own_build(version(5950, 1), version(1000, 5), [version(5900, 1, swaps=SWAP)])
    assert out["score"] == 5900 and out["kept_own"]["totem_reference"] is None and not out.get("totem_behind")
    assert server._with_own_build(version(6000, 1), version(1000, 5), [version(5900, 1, swaps=SWAP)])["score"] == 6000
    a = attempt(4000, 4500, 1)
    assert run.loses_with_totems(a) and not run.may_replace_own(a)


def test_one_totem_each_is_ranked_as_any_other_build(monkeypatch):
    monkeypatch.setattr(server, "_inject_notes", lambda xml, b: xml)
    out = server._with_own_build(version(2000), version(1000, 1), [])
    assert out["score"] == 2000 and "totem_behind" not in out and out["as_given"]["totems_total"] is None
    # the 30% rule for mana that may not last is as it was
    out = server._with_own_build(version(800), version(1000, 1, lasts=False), [])
    assert out["score"] == 800


# -- variations keep it -----------------------------------------------------------------


@pytest.mark.parametrize("mode, skill, kept", [("improve", "Sunder", True), ("refine-meta", "Sunder", True), ("improve", "Boneshatter", False),
                                               ("open", "Sunder", False)])
def test_a_variation_keeps_the_starters_totem_for_the_same_skill(mode, skill, kept):
    run = tuning.Run.new({"mode": mode})
    run.starter_build = server._compact(made(WARRIOR, "Sunder", AWT).model_dump(by_alias=True, mode="json"))
    assert "path_jewels" not in run.starter_build
    out = server._with_starter_data(run, made(WARRIOR, skill))
    assert bool(out.main_skill.totem) is kept
    # one written by hand is left out (and said, _totem_dropped)
    by_hand = server._with_starter_data(tuning.Run.new({"mode": "open"}), made(WARRIOR, "Sunder", AWT))
    assert by_hand.main_skill.totem is None
    assert made(WARRIOR, "Sunder", AWT).without_import_only(only_sets=True).main_skill.totem is not None


def test_only_the_three_totem_gems_and_real_levels():
    with pytest.raises(ValueError):
        made(WARRIOR, "Sunder", "Shockwave Totem")
    build = made(WARRIOR, "Sunder", AWT)
    build.main_skill.totem.level = 30
    with pytest.raises(server.ToolError, match="totem Ancestral Warrior Totem is level 30"):
        server._check_realistic(build)


# -- the optimizer ------------------------------------------------------------------------


@slow
@needs_pob
def test_the_optimizer_keeps_the_totem_and_only_changes_real_supports():
    build = made(WARRIOR, "Sunder", AWT, ["Heavy Swing"], passives=["Ancestral Bond"])
    result = engine.optimize(build.to_driver(), {"max_evaluations": 700, "top_n": 2})
    assert result["variants"]
    for v in result["variants"]:
        assert v["result"]["totem"]["held"] and v["result"]["mainSkill"] == "Sunder"
        gems = [g.get("nameSpec") for g in main_group(v["xml"])[1].iter("Gem")]
        assert gems[:2] == [AWT, "Sunder"]
        main = apply_variant(build, v)
        assert main.main_skill.totem == build.main_skill.totem
        assert [s if isinstance(s, str) else s.name for s in main.main_skill.supports] == gems[2:]
