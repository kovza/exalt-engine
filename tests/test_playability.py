"""Plain-words playability problems from the driver's readout."""

from exalt_engine import playability


def _summary(**kw):
    return {"level": 90, "main_skill": "Worldcutter", "passive_points_used": 100, "passive_points_available": 114,
            "ascendancy_points_used": 6, "stats": {"life": 2000}, **kw}


def test_a_playable_build_has_no_problems():
    assert playability.problems(_summary(), {"spiritUnreserved": 0, "manaUnreserved": 10}) == []


def test_each_problem_says_what_to_fix():
    found = playability.problems(_summary(passive_points_used=147, ascendancy_points_used=10), {
        "mainSkillDisabled": "No usable weapon equipped", "mainSkillWeapons": ["Two Hand Sword", "One Hand Sword"],
        "mainHand": "Spear",
        "costShort": [{"pool": "mana", "cost": 495, "available": 449}],
        "spiritUnreserved": -30, "manaUnreserved": -5,
        "requirements": [{"attribute": "Str", "need": 155, "have": 120, "source": "Worldcutter"}],
        "levelRequirements": [{"kind": "gem", "name": "Worldcutter", "gemLevel": 20, "level": 90, "maxGemLevel": 18},
                              {"kind": "item", "name": "Big Axe", "slot": "Weapon 1", "level": 95}],
    })
    text = {p["kind"]: p["text"] for p in found}
    assert text["passive_points"].endswith(
        "a level 90 character has 114: remove 33 (32 with the league's bonus point)")
    assert text["ascendancy_points"] == "it uses 10 ascendancy points (at most 8): remove 2"
    assert text["weapon"].startswith("Worldcutter needs Two Hand Sword or One Hand Sword, and the main hand holds a Spear")
    assert text["cost"] == "Worldcutter costs 495 mana per use, but only 449 mana is free to pay it: add 46 mana or lower the cost"
    assert text["spirit"].startswith("its persistent skills reserve 30 more spirit")
    assert text["attributes"] == "Worldcutter needs 155 strength, but the build has 120: add 35"
    assert "use gem level 18 or raise the character level" in text["gem_level"]
    assert text["item_level"] == "Big Axe (Weapon 1) needs character level 95, but the build is level 90"
    assert {p["kind"] for p in playability.structural(found)} == {"passive_points", "ascendancy_points", "weapon",
                                                                   "gem_level"}
    assert playability.sentence(found[:1]).startswith("not playable as built: the passive tree uses 147 points")


def test_one_point_over_is_the_leagues_bonus_point():
    # Real level 98 and 99 characters have one point more than levels and quests give (GGG: pathofexile2.com/news/12548)
    kinds = lambda used: [p["kind"] for p in playability.problems(_summary(passive_points_used=used), {})]  # noqa: E731
    assert [kinds(n) for n in (113, 114, 115)] == [[], [], []] and kinds(116) == ["passive_points"]
    uses = [playability.uses_league_point(_summary(passive_points_used=n)) for n in (113, 114, 115, 116)]
    assert uses == [False, False, True, False]
    assert not playability.uses_league_point({"passive_points_used": 115})  # no count to compare with


def test_a_weapon_set_over_its_points_says_what_to_remove():
    found = playability.problems(_summary(weapon_set_points_used=[3, 33], weapon_set_points_available=24), {})
    assert found == [{"kind": "weapon_set_points", "text": "weapon set 2 uses 33 weapon-set passive points, but a "
                      "character has 24: remove 9"}]
    assert playability.structural(found) == found  # the optimizer doesn't change passives
    assert playability.problems(_summary(weapon_set_points_used=[24, 0], weapon_set_points_available=24), {}) == []
    assert playability.problems(_summary(weapon_set_points_used=["x", None], weapon_set_points_available=24), {}) == []


def test_chaos_inoculation_is_not_out_of_life():
    assert playability.problems(_summary(stats={"life": 1}), {"lifeUnreserved": 0}) == []
    assert playability.problems(_summary(), {"lifeUnreserved": 0})[0]["kind"] == "reservation"


def test_no_damage_stats_for_an_unplayable_build():
    assert playability.without_damage({"combined_dps": 5, "hit_dps": 4, "life": 3}) == {"life": 3}


def test_disable_reasons_that_are_not_about_weapons_are_passed_on():
    found = playability.problems(_summary(), {"mainSkillDisabled": "Skills of this type are disabled",
                                              "mainSkillWeapons": ["Bow"], "mainHand": "Bow"})
    assert found == [{"kind": "disabled", "text": "Path of Building disables Worldcutter: Skills of this type are disabled"}]
    assert playability.structural(found) == found
    shield = playability.problems(_summary(), {"mainSkillDisabled": "This skill requires a Shield", "offHand": "None"})
    assert shield[0]["text"].startswith("Worldcutter needs a shield, and the off hand holds nothing")


def test_a_path_jewel_that_isnt_used_explains_a_tree_over_its_points():
    jewel = {"jewel": "From Nothing", "of": "Resonance", "socket": 34483}
    unused = playability.path_jewel_unused(jewel)
    text = playability.problems(_summary(passive_points_used=147, path_jewels_unused=[unused]), {})[0]["text"]
    assert text.endswith(f"league's bonus point); {unused}") and "passive 34483" in unused
    assert playability.problems(_summary(passive_points_used=100, path_jewels_unused=[unused]), {}) == []
    note = playability.path_jewel_note(jewel)
    assert playability.needed_jewels([note, unused]) == ["From Nothing"] and playability.needed_jewels(None) == []
