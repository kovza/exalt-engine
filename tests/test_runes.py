"""Runes in item sockets: one rule for every build (lua/runes.lua), filled by the optimizer."""

import re
from pathlib import Path

import pytest

from exalt_engine import server
from exalt_engine.build_format import CandidateBuild
from exalt_engine.pob import PobEngine

engine = PobEngine()
pytestmark = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

DUELIST = {"name": "x", "class": "Duelist", "ascendancy": "Master at Arms", "level": 90,
           "main_skill": {"name": "Charged Slash"}}
SWORD = {"base": "Corroded Longsword", "slot": "Weapon 1"}  # two-handed
# the rule's runes: a common family at the best tier there is (Tempered has no Perfect tier)
RULE_RUNE = re.compile(r"^(Perfect|Greater) (Adept|Body|Desert|Glacial|Inspiration|Iron|Mind|Rebirth|Resolve|"
                       r"Robust|Stone|Storm|Tempered|Vision) Rune$")


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def score(items, runes=None, **extra):
    data = {**DUELIST, **extra, "items": items, **({"runes": runes} if runes else {})}
    return engine.score(CandidateBuild.model_validate(data).to_driver())


def sockets(result):
    return {s["slot"]: s for s in result.get("sockets") or []}


def test_the_socket_rule_gives_each_item_what_artificers_orbs_can():
    # uncorrupted: 2 on a two-handed weapon and body armour, 1 on any other weapon, armour piece or shield;
    # jewellery none
    cases = [
        ([{"base": "Shortsword", "slot": "Weapon 1"}, {"base": "Splintered Tower Shield", "slot": "Weapon 2"},
          {"base": "Rusted Greathelm", "slot": "Helmet"}, {"base": "Golden Hoop", "slot": "Ring 1"}],
         {"Weapon 1": 1, "Weapon 2": 1, "Helmet": 1}),
        ([SWORD, {"base": "Silk Robe", "slot": "Body Armour"}], {"Weapon 1": 2, "Body Armour": 2}),
        ([{"base": "Withered Wand", "slot": "Weapon 1"}, {"base": "Twig Focus", "slot": "Weapon 2"}],
         {"Weapon 1": 1, "Weapon 2": 1}),
        ([{"base": "Ashen Staff", "slot": "Weapon 1"}], {"Weapon 1": 2}),
        ([{"base": "Wrapped Quarterstaff", "slot": "Weapon 1"}], {"Weapon 1": 2}),
        # a unique keeps its own: sockets in its data, or "Has 4 Augment Sockets" (not modelled by Path of Building)
        ([SWORD, {"unique": "Morior Invictus", "slot": "Body Armour"}], {"Weapon 1": 2, "Body Armour": 4}),
        ([SWORD, {"unique": "The Bringer of Rain", "slot": "Helmet"}], {"Weapon 1": 2, "Helmet": 4}),
    ]
    for items, want in cases:
        got = {slot: s["sockets"] for slot, s in sockets(score(items)).items()}
        assert got == want, items


def test_runes_past_the_sockets_and_unknown_names_are_left_out_with_a_warning():
    r = score([{"base": "Shortsword", "slot": "Weapon 1"}],
              {"Weapon 1": ["Perfect Iron Rune", "Perfect Iron Rune", "Nonsense Rune"]})
    assert sockets(r)["Weapon 1"]["runes"] == ["Perfect Iron Rune"]
    assert any("has 1 socket by the socket rule" in w and "corruption's extra socket" in w for w in r["warnings"])
    assert "unknown rune 'Nonsense Rune' in Weapon 1 isn't counted" in r["warnings"]
    bare = score([{"base": "Shortsword", "slot": "Weapon 1"}])
    assert r["stats"]["TotalDPS"] > bare["stats"]["TotalDPS"]  # 20% increased Physical Damage counts
    assert not sockets(bare)["Weapon 1"]["rule"] and sockets(r)["Weapon 1"]["rule"]
    # a soul core counts as given, but isn't the rule's
    core = score([SWORD], {"Weapon 1": ["Soul Core of Ticaba", "Perfect Iron Rune"]})
    assert sockets(core)["Weapon 1"]["rule"] is False
    assert server._socket_problems(server._summarise(core)) == [
        "Weapon 1 (Exalt Engine Target, Corroded Longsword): 2 rune(s) in 2 socket(s) "
        "(Soul Core of Ticaba, Perfect Iron Rune)"]


def test_uniques_that_count_their_sockets_and_a_shamans_bonded_runes_work():
    # Morior Invictus: a bonus per socket filled, which Path of Building counts
    bare = score([SWORD, {"unique": "Morior Invictus", "slot": "Body Armour"}])
    filled = score([SWORD, {"unique": "Morior Invictus", "slot": "Body Armour"}],
                   {"Body Armour": ["Perfect Body Rune"] * 4})
    assert filled["stats"]["Spirit"] > bare["stats"]["Spirit"]  # +Spirit per socket filled
    assert filled["stats"]["Life"] > bare["stats"]["Life"] + 4 * 90  # the runes' life, and more per socket
    # The Bringer of Rain takes runes as though it were body armour (a Body Rune gives life there)
    rain = score([SWORD, {"unique": "The Bringer of Rain", "slot": "Helmet"}], {"Helmet": ["Perfect Body Rune"] * 4})
    rain_bare = score([SWORD, {"unique": "The Bringer of Rain", "slot": "Helmet"}])
    assert rain["stats"]["Life"] >= rain_bare["stats"]["Life"] + 4 * 90
    # Atziri's Splendour takes only soul cores, which the rule leaves out: no sockets, and said so
    atziri = score([SWORD, {"unique": "Atziri's Splendour", "slot": "Body Armour"}], {"Body Armour": ["Perfect Body Rune"]})
    body = sockets(atziri)["Body Armour"]
    assert (body["sockets"], body["runes"], body["note"], body["rule"]) == (0, [], "soul cores only", True)
    assert any("takes only soul cores" in w for w in server._summarise(atziri)["warnings"])
    # an import's own soul cores stay in it, as it was built (its number as imported), but don't follow the rule
    cored = score([SWORD, {"unique": "Atziri's Splendour", "slot": "Body Armour"}],
                  {"Body Armour": ["Soul Core of Tacati", "Soul Core of Tacati"]})
    body = sockets(cored)["Body Armour"]
    assert (body["runes"], body["rule"]) == (["Soul Core of Tacati"] * 2, False)
    assert server._socket_problems(server._summarise(cored))
    # Darkness Enthroned's sockets are a belt's, outside the rule: empty, and said so
    belt = score([SWORD, {"unique": "Darkness Enthroned", "slot": "Belt"}])
    assert sockets(belt)["Belt"]["note"] == "outside the rule" and sockets(belt)["Belt"]["rule"] is True
    assert any("Darkness Enthroned's sockets are outside the socket rule" in w
               for w in server._summarise(belt)["warnings"])
    # a Shaman's Wisdom of the Maji: a rune's bonded modifier counts (a weapon's Perfect Body Rune: 5% increased
    # maximum Life, added to the build's other increases)
    shaman = {"class": "Druid", "ascendancy": "Shaman"}
    plain = score([SWORD], {"Weapon 1": ["Perfect Body Rune"]}, **shaman)
    bonded = score([SWORD], {"Weapon 1": ["Perfect Body Rune"]}, ascendancy_nodes=["Wisdom of the Maji"], **shaman)
    assert plain["stats"]["Life"] * 1.03 < bonded["stats"]["Life"] <= plain["stats"]["Life"] * 1.05


def test_a_caster_weapons_runes_give_their_caster_effect():
    spark = {"class": "Sorceress", "ascendancy": "Stormweaver", "main_skill": {"name": "Spark"}}
    wand = [{"unique": "Adonia's Ego", "slot": "Weapon 1"}]
    bare = score(wand, **spark)
    iron = score(wand, {"Weapon 1": ["Perfect Iron Rune"]}, **spark)  # on a wand: increased Spell Damage
    assert sockets(iron)["Weapon 1"]["sockets"] == 1 and sockets(iron)["Weapon 1"]["rule"]
    assert iron["stats"]["CombinedDPS"] > bare["stats"]["CombinedDPS"] * 1.1


def test_the_optimizer_fills_every_socket_by_the_rule_and_replaces_a_builds_own():
    data = {**DUELIST, "items": [SWORD, {"base": "Silk Robe", "slot": "Body Armour"}],
            "runes": {"Weapon 1": ["Soul Core of Ticaba", "Lesser Iron Rune"]}}
    build = CandidateBuild.model_validate(data)
    result = engine.optimize(build.to_driver(), {"top_n": 1, "max_evaluations": 400, "sustain_evaluations": 0})
    best = result["variants"][0]
    assert set(best["runes"]) >= {"Weapon 1", "Body Armour"}
    assert len(best["runes"]["Weapon 1"]) == 2 and len(best["runes"]["Body Armour"]) == 2
    assert all(RULE_RUNE.match(n) for names in best["runes"].values() for n in names), best["runes"]
    assert "Soul Core of Ticaba" not in str(best["runes"])
    assert all(s["rule"] for s in best["result"]["sockets"])
    line = next(c for c in best["changes"] if c.startswith("Runes (the same rule for every build): "))
    assert "Weapon 1: " in line and "Body Armour: " in line
    # the variant's build carries them, and scores the same through the normal path
    from exalt_engine.optimize import apply_variant

    again = engine.score(apply_variant(build, best).to_driver())
    assert again["stats"]["TotalDPS"] == pytest.approx(best["result"]["stats"]["TotalDPS"], rel=1e-6)
    assert [s["runes"] for s in again["sockets"]] == [s["runes"] for s in best["result"]["sockets"]]


def test_a_re_tuned_imported_build_has_its_own_runes_replaced_too():
    xml = (EXAMPLES / "sample-build.xml").read_text()
    result = engine.optimize_xml(xml, {"top_n": 1, "max_evaluations": 300, "sustain_evaluations": 0})
    for variant in result["variants"]:
        assert all(s["rule"] for s in variant["result"].get("sockets") or []), variant["result"].get("sockets")
        assert all(RULE_RUNE.match(n) for names in (variant.get("runes") or {}).values() for n in names)
