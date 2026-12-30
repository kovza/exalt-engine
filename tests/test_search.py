"""Tests for exalt_engine.search against the committed, generated data."""

import json
import re

import pytest

from exalt_engine import search
from exalt_engine.pob import _default_pob_dir


def names(results):
    return [r["name"] for r in results]


def test_data_files_and_meta_counts():
    meta = json.loads((search.DATA_DIR / "meta.json").read_text())
    assert len(meta["pobCommit"]) == 40
    for kind in ("skills", "supports", "passives", "uniques", "bases"):
        entries = json.loads((search.DATA_DIR / f"{kind}.json").read_text())
        assert len(entries) == meta["counts"][kind] > 0


def test_spark_is_a_skill_not_a_support():
    results = search.search_skills("spark")
    assert results[0]["name"] == "Spark"
    spark = results[0]
    assert spark["color"] == "int"
    assert {"spell", "lightning", "projectile"} <= set(spark["tags"])
    assert spark["stats"], "expected readable stat lines"
    assert "Spark" not in names(search.search_supports("spark", limit=100))


def test_known_support_only_in_supports():
    results = search.search_supports("Abiding Hex")
    assert results[0]["name"] == "Abiding Hex"
    assert "Abiding Hex" not in names(search.search_skills("Abiding Hex", limit=100))


def test_name_ranking_exact_then_prefix_then_contains():
    results = names(search.search_skills("fire", limit=100))
    first_text_only = next(i for i, n in enumerate(results) if "fire" not in n.lower())
    assert all("fire" not in n.lower() for n in results[first_text_only:])
    exact = names(search.search_skills("Ice Nova"))
    assert exact[0] == "Ice Nova"


def test_every_word_must_match():
    for gem in search.search_skills("lightning projectile", limit=100):
        text = json.dumps(gem).lower()
        assert "lightning" in text and "projectile" in text


def test_tag_filter_requires_all_tags():
    results = search.search_skills(tags=["Spell", "fire"], limit=100)
    assert results
    for gem in results:
        assert {"spell", "fire"} <= set(gem["tags"])
    assert search.search_skills(tags=["spell", "no-such-tag"]) == []


def test_hidden_and_item_granted_gems_are_excluded():
    all_skills = json.loads((search.DATA_DIR / "skills.json").read_text())
    all_names = names(all_skills)
    assert len(all_names) == len(set(all_names)), "gem names must be unique"
    assert "Dagger Stab" not in all_names  # default weapon attack
    assert "Parry" not in all_names  # granted by the off-hand weapon
    assert "Sigil of Power" not in all_names  # PoB marks it as item-granted
    assert "Murderous Intent" not in names(search.search_supports("Murderous Intent"))  # legacy


def test_chaos_inoculation_is_keystone():
    results = search.search_passives("Chaos Inoculation")
    ci = results[0]
    assert ci["name"] == "Chaos Inoculation"
    assert ci["type"] == "Keystone"
    assert "ascendancy" not in ci
    assert any("Chaos Damage" in line for line in ci["stats"])


def test_choice_passive_options_are_found_with_how_to_ask_for_them():
    styles = search.search_passives("bait and switch")[0]
    assert styles["name"] == "Defensive Styles" and styles["ascendancy"] == "Master at Arms"
    options = {o["name"]: o for o in styles["options"]}
    assert set(options) == {"Restraint", "Abundance", "Bait and Switch"}
    assert options["Bait and Switch"]["ask_as"] == "Defensive Styles: Bait and Switch"
    assert options["Bait and Switch"]["stats"]


def test_a_chosen_option_is_explained_with_whose_passive_it_is_and_what_it_does():
    assert search.explain_choice("Defensive Styles: Bait and Switch") == (
        "Bait and Switch is one of the 3 options of Defensive Styles, a Master at Arms ascendancy passive. What it "
        "does: Deflect Hits you take if you haven't Deflected Recently; Deflecting grants a Frenzy Charge if you "
        "haven't Deflected Recently.")
    # a line the game wraps in two is one line again
    assert ("up to a maximum of 50%, then lose that much Life over 4 seconds; 30% less"
            in search.explain_choice("Defensive Styles: Restraint"))
    assert ", an Assassin ascendancy passive." in search.explain_choice("Into the Shadows: Veil of Night")
    # what the passive gives with any option is said apart from what the pick does
    assert search.explain_choice("Lead the Crusade: Crusade of Justice") == (
        "Crusade of Justice is one of the 2 options of Lead the Crusade, a Knight ascendancy passive. What it does: "
        "15% more Damage while a single Rare or Unique enemy is in your Presence; 15% less Damage taken while "
        "Surrounded. Whichever option is picked, the passive gives: Skills which require Glory generate 3 Glory "
        "every 2 seconds.")
    # and Lessons in War's pick opens passives, which only the passive's own text says
    assert search.explain_choice("Lessons in War: Brinerot").endswith(
        "What it does: Grants Skill: Conduit of the Stormy Seas. Whichever option is picked, the passive gives: "
        "Enables a set of passives associated with the selected Skill.")
    # an option with no lines, and one the data doesn't have (a build saved before a patch took it away)
    assert search.explain_choice("The Grand Heist: Maligaro's Perfection").endswith(
        "Infiltrator ascendancy passive. Path of Building's data doesn't say what this option gives.")
    assert search.explain_choice("Old Passive: Gone") == "Old Passive: Gone"
    # every option in the data has whose it is, and is found by the name results use
    for chosen, (entry, option) in search._choice_options().items():
        assert chosen == f"{entry['name']}: {option['name']}"
        assert f"options of {entry['name']}, a" in search.explain_choice(chosen)


def test_empty_query_with_node_type_lists_keystones():
    keystones = search.search_passives(node_type="keystone", limit=100)
    assert len(keystones) > 20
    assert all(k["type"] == "Keystone" and "ascendancy" not in k for k in keystones)
    assert "Chaos Inoculation" in names(keystones)


def test_ascendancy_filter():
    nodes = search.search_passives(ascendancy="stormweaver", limit=100)
    assert nodes
    assert all(n["ascendancy"] == "Stormweaver" for n in nodes)
    assert "Heavy Snows" in names(nodes)
    assert all(n["class"] == "Sorceress" for n in nodes)
    notables = search.search_passives(node_type="Notable", ascendancy="Stormweaver", limit=100)
    assert notables and all(n["type"] == "Notable" for n in notables)
    any_asc = search.search_passives(node_type="Ascendancy", limit=100)
    assert any_asc and all("ascendancy" in n for n in any_asc)


def test_invalid_node_type_raises():
    with pytest.raises(ValueError):
        search.search_passives(node_type="Small")


def test_adonias_ego():
    results = search.search_uniques("Adonia's Ego")
    ego = results[0]
    assert ego["name"] == "Adonia's Ego"
    assert ego["base"] == "Siphoning Wand"
    assert ego["itemType"] == "Wand"
    assert ego["reqLevel"] == 65
    assert any("Power Siphon" in line for line in ego["implicits"])
    # Apostrophes are optional in queries.
    assert names(search.search_uniques("adonias ego"))[0] == "Adonia's Ego"


@pytest.mark.parametrize("item_type", ["Body Armour", "body armour", "body_armour", "BODY ARMOR"])
def test_item_type_filter_forms(item_type):
    results = search.search_uniques(item_type=item_type, limit=100)
    assert results
    assert all(u["itemType"] == "Body Armour" for u in results)


def test_item_type_filter_with_query():
    wands = search.search_uniques(item_type="wand", limit=100)
    assert "Adonia's Ego" in names(wands)
    assert all(u["itemType"] == "Wand" for u in wands)
    assert search.search_uniques("Adonia's Ego", item_type="ring") == []


def test_suggest():
    assert "Spark" in search.suggest("Sprak", "skill")
    assert search.suggest("chaos inoc", "passive")[0] == "Chaos Inoculation"
    assert search.suggest("Adonias Eog", "unique")[0] == "Adonia's Ego"
    assert len(search.suggest("a", "support", limit=3)) <= 3
    with pytest.raises(ValueError):
        search.suggest("Spark", "weapon")


def test_limit_is_capped():
    assert len(search.search_supports(limit=1000)) == 100
    assert len(search.search_passives(limit=500)) == 100
    assert len(search.search_skills(limit=3)) == 3
    assert search.search_skills(limit=0) == []


def test_results_are_json_serialisable_copies():
    result = search.search_skills("Spark")[0]
    json.dumps(result)
    result["name"] = "changed"
    assert search.search_skills("Spark")[0]["name"] == "Spark"


WEAPON_TYPES = sorted({e["itemType"] for e, _n, _h in search._load("bases")})


@pytest.mark.parametrize("item_type", WEAPON_TYPES)
def test_every_weapon_type_has_bases_and_uniques_or_says_why(item_type):
    # A test run: "unique search found no swords". Path of Building's data has no unique swords (or axes,
    # claws, daggers, flails); the search must say so and point at the bases, never just come back empty.
    bases = search.search_bases(item_type=item_type, limit=100)
    assert bases and all(item_type in (b["itemType"], b.get("subType")) for b in bases)
    uniques = search.search_uniques(item_type=item_type, limit=100)
    note = search.no_uniques_note(item_type)
    assert bool(uniques) != bool(note), item_type
    if note:
        assert "list_weapon_bases" in note and item_type in note


@pytest.mark.parametrize("asked,types", [
    ("sword", {"One Hand Sword", "Two Hand Sword"}),
    ("two-handed sword", {"Two Hand Sword"}),
    ("2h sword", {"Two Hand Sword"}),
    ("one_hand_mace", {"One Hand Mace"}),
    ("quarterstaff", {"Quarterstaff"}),
    ("quarterstaves", {"Quarterstaff"}),
    ("warstaff", {"Quarterstaff"}),
    ("staves", {"Staff"}),
    ("shield", {"Buckler", "Targe", "Crest Shield", "Tower Shield"}),
    ("bucklers", {"Buckler"}),
    ("targe", {"Targe"}),
    ("tower shield", {"Tower Shield"}),
    ("axes", {"One Hand Axe", "Two Hand Axe"}),
])
def test_item_types_as_players_write_them(asked, types):
    # every entry, not a search's first 100: there are more shields than that
    keep = search._type_filter(asked)
    assert {e["itemType"] for e, _n, _h in search._load("bases") if keep(e)} == types
    assert search.search_bases(item_type=asked)[0]["itemType"] in types
    if asked in ("quarterstaff", "shield"):
        assert {e["itemType"] for e, _n, _h in search._load("uniques") if keep(e)} == types


def test_every_shield_a_rare_can_be_built_on_is_listed():
    # Path of Building 0.28.0 split its Shield type into four, and all of them dropped out of the data unnoticed.
    shields = [e for e, _n, _h in search._load("bases") if e.get("block")]
    assert len(shields) > 150
    keep = search._type_filter("shield")
    assert all(keep(e) for e in shields)
    assert {e["name"] for e in shields} >= {"Leather Buckler", "Splintered Tower Shield"}
    first = search.search_bases(item_type="shield")  # a short list shows every kind, lowest level first
    assert {b["itemType"] for b in first} == {"Buckler", "Targe", "Crest Shield", "Tower Shield"}
    assert [b["reqLevel"] for b in first] == sorted(b["reqLevel"] for b in first)
    assert search.search_bases("warstaff")[0]["itemType"] == "Quarterstaff"  # the older name still finds them
    buckler = search.search_bases("shield evasion", item_type="buckler", limit=1)  # by words too
    assert buckler and buckler[0]["itemType"] == "Buckler"


def test_no_kind_of_item_drops_out_of_the_bases():
    # A type Path of Building renames or splits must not vanish from the data: every base it lists as a weapon or
    # off-hand (by its own fields and tags, not its type) that can drop is there.
    folder = _default_pob_dir() / "src" / "Data" / "Bases"
    known = {e["name"] for e, _n, _h in search._load("bases")}
    held = re.compile(r"\btags = \{[^}]*\b(shield|focus|quiver|wand|sceptre|staff) = true")
    missing, looked_at = {}, 0
    for path in sorted(folder.glob("*.lua")):
        for block in path.read_text(encoding="utf-8").split("\nitemBases[")[1:]:
            name, kind = re.search(r'\n\tname = "([^"]+)"', block), re.search(r'\n\ttype = "([^"]+)"', block)
            wearable = "\n\tweapon = {" in block or held.search(block)
            if name and kind and wearable and "not_for_sale = true" not in block and "hidden = true" not in block:
                looked_at += 1
                if name[1] not in known:
                    missing.setdefault(kind[1], []).append(name[1])
    assert looked_at > 600  # Path of Building's files were there and read as expected
    assert not missing


def test_unknown_item_types_list_the_known_ones():
    with pytest.raises(ValueError, match="unknown item type 'Swrod'.*Two Hand Sword"):
        search.search_uniques(item_type="Swrod")


def test_bases_by_level_and_words():
    low = search.search_bases(item_type="Two Hand Sword", max_level=10, limit=100)
    assert low and all(b["reqLevel"] <= 10 for b in low)
    assert [b["reqLevel"] for b in low] == sorted(b["reqLevel"] for b in low)
    parry = search.search_bases("parry", limit=100)
    assert parry and all("Parry" in b.get("implicit", "") for b in parry)
    swords = search.search_bases(item_type="sword", limit=100)
    # bases that can't drop are left out (a unique-only Golden Blade; a droppable one has the same name)
    assert not any(b.get("implicit") == "+(16-24) to all Attributes" for b in swords)
    every = [e["name"] for e, _n, _h in search._load("bases")]
    assert len(every) == len(set(every))  # a rare names its base: each name means one base
    assert "Primordial Blade" not in every  # hidden (unique-only) bases are left out
