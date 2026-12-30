"""Importing Path of Building codes into a CandidateBuild (pob_import.py).

The round-trip tests score the imported build through the normal engine path and compare it with
PoB scoring the original code; they are skipped if Path of Building isn't set up.
"""

import base64
import json
import re
import zlib
from pathlib import Path

import pytest

from exalt_engine import pobcode
from exalt_engine.build_format import PATH_JEWEL_LOST, CandidateBuild
from exalt_engine.pob import PobEngine
from exalt_engine.pob_import import (
    IMPORTED_WHY,
    MAX_CODE_CHARS,
    PobImportError,
    import_pob_code,
    import_pob_xml,
)

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
EXAMPLE_CODES = ["candidate-build.pob.txt", "sample-pob-code.txt"]

engine = PobEngine()
needs_pob = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)


@pytest.fixture(scope="module", autouse=True)
def _close():
    yield
    engine.close()


def code(name: str) -> str:
    return (EXAMPLES / name).read_text()


# A hand-written build exercising what the importer drops or approximates.
FEATURES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
	<Build ascendClassName="Stormweaver" className="Sorceress" level="93" mainSocketGroup="2" characterLevelAutoMode="false" targetVersion="0_1">
		<PlayerStat stat="Life" value="1"/>
	</Build>
	<Import lastAccountHash="SECRETACCOUNT" lastCharacterHash="SECRETCHARACTER" lastRealm="PC"/>
	<Notes>Private notes for MyCharacterName</Notes>
	<Tree activeSpec="1">
		<Spec treeVersion="1_0" classId="7" ascendClassId="1" masteryEffects="" nodes="54447,40721,2857,7998,4059,8569,10382,56349,61403,111,222">
			<WeaponSet2 nodes="111,222"/>
			<Sockets><Socket nodeId="61403" itemId="5"/></Sockets>
			<Overrides><AttributeOverride strNodes="4059" dexNodes="" intNodes="8569,10382"/></Overrides>
		</Spec>
	</Tree>
	<Skills activeSkillSet="1">
		<SkillSet id="1">
			<Skill enabled="true" mainActiveSkill="1" slot="Weapon 1" source="Item:1:Adonia&apos;s Ego, Siphoning Wand">
				<Gem nameSpec="Power Siphon" skillId="PowerSiphonPlayer" level="11" quality="0" enabled="true"/>
				<Gem nameSpec="Controlled Destruction" skillId="SupportControlledDestructionPlayer" level="1" quality="0" enabled="true"/>
			</Skill>
			<Skill enabled="true" mainActiveSkill="1">
				<Gem nameSpec="Spark" skillId="SparkPlayer" level="21" quality="20" enabled="true" skillPart="2"/>
				<Gem nameSpec="Lightning Attunement" skillId="SupportAddedLightningDamagePlayer" level="1" quality="0" enabled="true"/>
				<Gem nameSpec="Lightning Exposure" skillId="SupportLightningExposurePlayer" level="1" quality="0" enabled="false"/>
			</Skill>
			<Skill enabled="true" source="Default Attack">
				<Gem nameSpec="Wand Strike" skillId="MeleeWandPlayer" level="20" quality="0" enabled="true"/>
			</Skill>
			<Skill enabled="true">
				<Gem nameSpec="Archmage" skillId="ArchmagePlayer" level="20" quality="0" enabled="true"/>
			</Skill>
			<Skill enabled="false">
				<Gem nameSpec="Frost Bomb" skillId="FrostBombPlayer" level="20" quality="0" enabled="true"/>
			</Skill>
		</SkillSet>
	</Skills>
	<Items activeItemSet="1" weaponSet="1">
		<Item id="1">
			Rarity: UNIQUE
Adonia&apos;s Ego
Siphoning Wand
Quality: 20
Implicits: 2
{range:0.8}Grants Skill: Level (1-20) Power Siphon
Grants Skill: Pinnacle of Power
{range:0.8}+(100-150) to maximum Mana
+3 to Level of all Spell Skills
		</Item>
		<Item id="2">
			Rarity: RARE
Storm Shroud
Silk Robe
Energy Shield: 314
Quality: 20
Sockets: S S
Rune: Glacial Rune
Rune: None
LevelReq: 22
Implicits: 2
{enchant}{rune}Bonded: +20 to maximum Mana
{enchant}{rune}+12% to Cold Resistance
{tags:defences}{range:0.3}+(20-40) to maximum Energy Shield
{crafted}+20% to Fire Resistance
{range:0.25}-(10-20)% increased Cast Speed
{range:0.5}+(-1-1) to Maximum Power Charges
{disabled}+10 to Intelligence
		</Item>
		<Item id="3">
			Rarity: RARE
Twin Loop
Sapphire Ring
Variant: Strength
Variant: Dexterity
Selected Variant: 1
Implicits: 0
{variant:1}+10 to Strength
{variant:2}+10 to Dexterity
+30% to Lightning Resistance
		</Item>
		<Item id="4">
			Rarity: MAGIC
Wide Belt of the Whale
Implicits: 0
{range:1}+(20-40) to maximum Life
Corrupted
		</Item>
		<Item id="5">
			Rarity: RARE
Glimmer Spark
Sapphire
Implicits: 0
10% increased Spell Damage
		</Item>
		<Item id="6">
			Rarity: RARE
Third Loop
Sapphire Ring
Implicits: 0
+10 to Intelligence
		</Item>
		<ItemSet id="1" title="Default">
			<Slot itemId="1" name="Weapon 1"/>
			<Slot itemId="2" name="Body Armour"/>
			<Slot itemId="3" name="Ring 1"/>
			<Slot itemId="0" name="Ring 2"/>
			<Slot itemId="6" name="Ring 3"/>
			<Slot itemId="4" name="Belt"/>
		</ItemSet>
	</Items>
	<Config activeConfigSet="2">
		<ConfigSet id="1">
			<Input name="useFrenzyCharges" boolean="true"/>
		</ConfigSet>
		<ConfigSet id="2">
			<Input name="usePowerCharges" boolean="true"/>
			<Input name="ChillStacks" number="2.5"/>
			<Input name="enemyIsBoss" string="None"/>
			<Input name="enemyLightningResist" number="0"/>
			<Placeholder name="enemyLevel" number="82"/>
			<CustomModifierBlock enabled="true" title="Default">+100 to maximum Life</CustomModifierBlock>
		</ConfigSet>
	</Config>
</PathOfBuilding2>
"""


def warned(result, *words: str) -> bool:
    return any(all(w.lower() in line.lower() for w in words) for line in result.warnings)


# -- bad input -------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "not a pob code!!",
        base64.urlsafe_b64encode(b"definitely not zlib").decode(),  # base64, not zlib
        pobcode.encode("this is not xml <<<"),
        pobcode.encode("<root/>"),
        pobcode.encode("<PathOfBuilding2><Skills/></PathOfBuilding2>"),  # no <Build>
        pobcode.encode('<PathOfBuilding2><Build className="Sorceress"/></PathOfBuilding2>'),  # no skills
        pobcode.encode(pobcode.decode(code("sample-pob-code.txt"))[:3000]),  # truncated XML
        code("sample-pob-code.txt")[:200],  # truncated code
        "https://pobb.in/abcdef",
    ],
)
def test_malformed_inputs_are_rejected_cleanly(bad):
    with pytest.raises(PobImportError):
        import_pob_code(bad)


def test_non_text_and_poe1_builds_are_rejected():
    with pytest.raises(PobImportError):
        import_pob_code(None)  # type: ignore[arg-type]
    with pytest.raises(PobImportError, match="Path of Exile 1"):
        import_pob_xml('<PathOfBuilding><Build className="Witch"/></PathOfBuilding>')


def test_oversized_inputs_are_rejected():
    with pytest.raises(PobImportError, match="too large"):
        import_pob_code("A" * (MAX_CODE_CHARS + 1))
    with pytest.raises(PobImportError, match="too large"):
        import_pob_xml("<PathOfBuilding2>" + " " * pobcode.MAX_XML_BYTES + "</PathOfBuilding2>")
    # A small code that inflates past the cap (zip bomb).
    bomb = base64.urlsafe_b64encode(zlib.compress(b"<PathOfBuilding2>" + b" " * (pobcode.MAX_XML_BYTES + 10), 9)).decode()
    assert len(bomb) < 100_000
    with pytest.raises(PobImportError, match="too large"):
        import_pob_code(bomb)


BILLION_LAUGHS = """<?xml version="1.0"?>
<!DOCTYPE lolz [
 <!ENTITY lol "lol">
 <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
 <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
 <!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">
]>
<PathOfBuilding2><Build className="Sorceress" level="90"/><Notes>&lol4;</Notes></PathOfBuilding2>"""

EXTERNAL_ENTITY = """<?xml version="1.0"?>
<!DOCTYPE x [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
<PathOfBuilding2><Build className="&secret;"/></PathOfBuilding2>"""


@pytest.mark.parametrize("xml", [BILLION_LAUGHS, EXTERNAL_ENTITY, '<!doctype PathOfBuilding2><PathOfBuilding2/>'])
def test_entity_declarations_are_rejected(xml):
    with pytest.raises(PobImportError, match="DOCTYPE"):
        import_pob_xml(xml)
    with pytest.raises(PobImportError, match="DOCTYPE"):
        import_pob_code(pobcode.encode(xml))


# -- the examples ----------------------------------------------------------------


@pytest.mark.parametrize("name", EXAMPLE_CODES)
def test_examples_import(name):
    result = import_pob_code(code(name))
    build = result.candidate()
    assert build.class_name == "Sorceress" and build.ascendancy == "Stormweaver" and build.level == 90
    assert build.main_skill.name == "Spark"
    assert build.name == "Spark Stormweaver"
    assert build.why == IMPORTED_WHY
    # Every allocated node is kept, the Stormweaver ones as ascendancy nodes.
    xml = pobcode.decode(code(name))
    nodes = {int(n) for n in re.search(r'nodes="([\d,]+)"', xml).group(1).split(",")}
    assert set(build.passives) | set(build.ascendancy_nodes) == nodes
    assert 2857 in build.ascendancy_nodes or 13673 in build.ascendancy_nodes
    assert all(isinstance(n, int) for n in build.passives)
    assert build.attribute_preference == "intelligence"
    assert {i.unique for i in build.items if i.unique} == {"Adonia's Ego"}
    # (these codes are from before rares had 20% quality)
    assert [w for w in result.warnings if "quality 0% becomes 20%" not in w] == []
    assert result.summary["main_skill"] == "Spark" and result.summary["keystones"] == ["Chaos Inoculation"]
    # The result is plain JSON that validates on its own.
    assert CandidateBuild.model_validate(json.loads(json.dumps(result.to_dict()["build"]))) == build


def test_example_details():
    build = import_pob_code(code("candidate-build.pob.txt")).candidate()
    assert [s for s in build.main_skill.supports] == [
        "Lightning Attunement", "Lightning Exposure", "Controlled Destruction", "Projectile Acceleration"
    ]
    # Item-granted (Adonia's Ego) and tree-granted (Elemental Storm) skills come back with their source.
    assert [g.gems for g in build.other_skills] == [["Archmage"]]
    rings = {i.slot: i for i in build.items if i.base == "Sapphire Ring"}
    assert rings["Ring 2"].name == "Spark Loop"
    assert rings["Ring 2"].mods == ["+30 to Dexterity", "+30% to Fire Resistance", "Adds 5 to 80 Lightning Damage to Spells"]
    # The notes text never reaches the build.
    assert "breaks the game" not in json.dumps(build.model_dump(by_alias=True))


# -- what is kept, dropped and approximated ------------------------------------


@pytest.fixture(scope="module")
def features():
    return import_pob_xml(FEATURES_XML)


def test_features_build_shape(features):
    build = features.candidate()
    assert (build.class_name, build.ascendancy, build.level) == ("Sorceress", "Stormweaver", 93)
    main = build.main_skill
    assert (main.name, main.level, main.quality) == ("Spark", 20, 20)  # corrupted level 21: set to what play reaches
    assert any("Spark level 21 quality 20% is set to at most level 20" in w for w in features.warnings)
    assert main.supports == ["Lightning Attunement"]
    assert [g.gems for g in build.other_skills] == [["Archmage"]]
    assert build.ascendancy_nodes == [2857, 7998]
    assert build.passives[0] == 56349  # keystones first
    assert set(build.passives) == {54447, 40721, 4059, 8569, 10382, 56349, 61403}
    assert build.attribute_preference == "intelligence"
    assert build.config == {"usePowerCharges": True, "ChillStacks": 2.5}


def test_features_items(features):
    items = {i.slot: i for i in features.candidate().items}
    assert set(items) == {"Weapon 1", "Body Armour", "Ring 1", "Belt"}
    assert items["Weapon 1"].unique == "Adonia's Ego" and not items["Weapon 1"].mods
    body = items["Body Armour"]
    assert (body.base, body.name) == ("Silk Robe", "Storm Shroud")
    # its rune is kept by name, not as the lines it gives (the optimizer fills sockets by its own rule)
    assert body.implicits == []
    assert features.candidate().runes == {"Body Armour": ["Glacial Rune"]} and features.summary["runes"] == 1
    # Ranges resolved, tags stripped, zero-value and disabled lines dropped.
    assert body.mods == ["+26 to maximum Energy Shield", "+20% to Fire Resistance", "13% reduced Cast Speed"]
    assert items["Ring 1"].mods == ["+10 to Strength", "+30% to Lightning Resistance"]  # selected variant only
    belt = items["Belt"]
    assert belt.base == "Wide Belt" and belt.name is None and belt.mods == ["+40 to maximum Life"]


def test_features_warnings(features):
    assert warned(features, "enemy settings", "enemyIsBoss", "enemyLightningResist")
    assert not warned(features, "enemyLevel")  # placeholders are PoB's defaults, not settings
    assert warned(features, "custom modifiers")
    assert warned(features, "disabled gems", "Lightning Exposure")
    assert warned(features, "disabled skill groups", "Frost Bomb")
    assert warned(features, "supports on item- or tree-granted", "Controlled Destruction")
    assert warned(features, "main skill settings", "skillPart")
    assert warned(features, "weapon set", "not kept")
    assert not warned(features, "attribute nodes")  # the split is kept: one Strength, the rest Intelligence
    build = features.candidate()
    assert build.attribute_preference == "intelligence" and build.attribute_split == {"strength": 1}
    # an attribute passive the import drops (here with the other weapon set's) isn't counted
    dropped = import_pob_xml(FEATURES_XML.replace('<WeaponSet2 nodes="111,222"/>', '<WeaponSet2 nodes="111,222,4059"/>'))
    assert (dropped.candidate().attribute_preference, dropped.candidate().attribute_split) == ("intelligence", None)
    assert warned(features, "tree jewels are kept as they rolled: a rare Sapphire")
    assert warned(features, "Third Loop", "Ring 3")
    assert not warned(features, "reset to PoB's average rolls")
    assert not warned(features, "Storm Shroud", "quality")  # 20%, as every rare armour piece has here
    assert warned(features, "runes and soul cores count in the build as imported")
    assert not warned(features, "Storm Shroud", "rune/enchant")
    assert warned(features, "Storm Shroud", "crafted")
    assert warned(features, "Storm Shroud", "lines not kept", "+10 to Intelligence")
    assert all("\n" not in w for w in features.warnings)
    assert features.summary["warnings"] == len(features.warnings)
    assert features.summary["items"] == 4 and features.summary["main_skill"] == "Spark"


# -- weapon sets --------------------------------------------------------------------

# a second weapon, in set 2's slot, with a rune: what a build that uses weapon set 2 is scored with
SET2_WAND = """		<Item id="7">
			Rarity: RARE
Doom Song
Withered Wand
Sockets: S
Rune: Storm Rune
Implicits: 0
+20 to Intelligence
		</Item>
		<ItemSet"""


def with_weapon_set(attribute: str | None) -> str:
    # the set is put on the <ItemSet> while <Items> keeps weaponSet="1": the active item set's value wins
    xml = FEATURES_XML.replace("		<ItemSet", SET2_WAND, 1)
    xml = xml.replace('<Slot itemId="1" name="Weapon 1"/>',
                      '<Slot itemId="1" name="Weapon 1"/>\n\t\t\t<Slot itemId="7" name="Weapon 1 Swap"/>')
    return xml.replace('<ItemSet id="1" title="Default">', f'<ItemSet id="1" title="Default"{attribute or ""}>')


SET2_WARNING = ("This build uses weapon set 2: its set-2 weapons are scored in the main weapon slots, and its set-1 "
                "weapons are kept as swap gear (not counted).")


@pytest.mark.parametrize("attribute", [' weaponSet="2"', ' useSecondWeaponSet="true"'])
def test_a_build_on_weapon_set_2_is_scored_with_its_set_2_weapons(attribute):
    result = import_pob_xml(with_weapon_set(attribute))
    items = {i.slot: i for i in result.candidate().items}
    assert items["Weapon 1"].name == "Doom Song" and items["Weapon 1"].base == "Withered Wand"
    assert items["Weapon 1 Swap"].unique == "Adonia's Ego"  # set 1's weapon, kept as swap gear
    # the set-2 weapon's rune is kept with it, in the slot it's scored in
    assert result.candidate().runes == {"Weapon 1": ["Storm Rune"], "Body Armour": ["Glacial Rune"]}
    assert SET2_WARNING in result.warnings
    # its own weapon-set passives are the ones kept
    assert warned(result, "2 weapon-set 2 passives are kept as ordinary passives")
    assert not warned(result, "other weapon set")
    assert {111, 222} <= set(result.candidate().to_driver()["passives"])


@pytest.mark.parametrize("attribute", [None, ' weaponSet="1"', ' useSecondWeaponSet="false"',
                                       ' weaponSet="1" useSecondWeaponSet="true"'])
def test_a_build_on_weapon_set_1_keeps_its_weapons(attribute):
    # weaponSet wins over the older useSecondWeaponSet, as in Path of Building
    result = import_pob_xml(with_weapon_set(attribute))
    items = {i.slot: i for i in result.candidate().items}
    assert items["Weapon 1"].unique == "Adonia's Ego" and items["Weapon 1 Swap"].name == "Doom Song"
    assert "Weapon 1" not in (result.candidate().runes or {})
    assert warned(result, "Doom Song", "runes in Weapon 1 Swap are not kept")
    assert not warned(result, "uses weapon set")
    assert warned(result, "2 passives of the other weapon set are not kept")


def test_weapon_set_3_is_said_and_scored_as_set_1():
    xml = with_weapon_set(' weaponSet="3"').replace('<WeaponSet2 nodes="111,222"/>',
                                                     '<WeaponSet1 nodes="111"/><WeaponSet3 nodes="222"/>')
    xml = xml.replace('<Slot itemId="4" name="Belt"/>', '<Slot itemId="4" name="Belt"/><Slot itemId="6" name="Weapon 1 Set 3"/>')
    result = import_pob_xml(xml)
    items = {i.slot: i for i in result.candidate().items}
    assert items["Weapon 1"].unique == "Adonia's Ego" and items["Weapon 1 Swap"].name == "Doom Song"
    assert "Third Loop" not in {i.name for i in result.candidate().items}  # the set-3 weapon slot isn't kept
    assert ("This build uses weapon set 3, which Exalt Engine doesn't support: its set-1 weapons and weapon-set "
            "passives are scored, and its set-3 weapons and passives are not kept.") in result.warnings
    # set 1's passives go with set 1's weapons
    passives = set(result.candidate().to_driver()["passives"])
    assert 111 in passives and 222 not in passives
    assert not warned(result, "uses weapon set 2")


def test_weapon_set_2_with_no_weapons_says_it_is_unarmed():
    result = import_pob_xml(FEATURES_XML.replace('<ItemSet id="1" title="Default">',
                                                 '<ItemSet id="1" title="Default" weaponSet="2">'))
    items = {i.slot: i for i in result.candidate().items}
    assert "Weapon 1" not in items and items["Weapon 1 Swap"].unique == "Adonia's Ego"
    assert warned(result, "weapon set 2, which has no weapons", "scored unarmed")
    assert SET2_WARNING not in result.warnings


@pytest.mark.parametrize("value", ["0", "4", "-2", "2.7", "two", "99999999999999999999"])
def test_a_weapon_set_path_of_building_does_not_have_is_set_1(value):
    result = import_pob_xml(with_weapon_set(f' weaponSet="{value}" useSecondWeaponSet="true"'))
    items = {i.slot: i for i in result.candidate().items}
    assert items["Weapon 1"].unique == "Adonia's Ego" and items["Weapon 1 Swap"].name == "Doom Song"
    assert not warned(result, "uses weapon set")
    assert warned(result, "2 passives of the other weapon set are not kept")


def test_a_very_old_build_on_set_2_keeps_its_slots_under_items():
    xml = with_weapon_set(None)
    xml = re.sub(r'<ItemSet id="1" title="Default">(.*?)</ItemSet>', r"\1", xml, flags=re.S)
    xml = xml.replace('<Items activeItemSet="1" weaponSet="1">', '<Items useSecondWeaponSet="true">')
    assert "<ItemSet" not in xml
    result = import_pob_xml(xml)
    items = {i.slot: i for i in result.candidate().items}
    assert items["Weapon 1"].name == "Doom Song" and items["Weapon 1 Swap"].unique == "Adonia's Ego"
    assert SET2_WARNING in result.warnings


@needs_pob
def test_a_set_2_import_scores_as_path_of_building_scores_it():
    """End to end: Path of Building scores a build on weapon set 2 with its set-2 weapon; so does its import."""
    made = CandidateBuild.model_validate({
        "name": "x", "class": "Warrior", "level": 90, "main_skill": {"name": "Boneshatter"},
        "items": [{"base": "Wooden Club", "slot": "Weapon 1"},
                  {"base": "Plated Mace", "slot": "Weapon 1 Swap", "mods": ["Adds 40 to 70 Physical Damage"]}],
    })
    xml = engine.score(made.to_driver())["xml"]
    set1 = engine.score_xml(xml)["stats"]["CombinedDPS"]
    assert xml.count('weaponSet="1"') == 2  # on <Items> and on its one <ItemSet>, as PoB saves them
    on_set2 = xml.replace('weaponSet="1"', 'weaponSet="2"')
    original = engine.score_xml(on_set2)
    assert original["stats"]["CombinedDPS"] > set1 * 1.5, "set 2's mace is the stronger weapon"
    imported = import_pob_xml(on_set2).candidate()
    assert {i.slot: i.base for i in imported.items} == {"Weapon 1": "Plated Mace", "Weapon 1 Swap": "Wooden Club"}
    rescored = engine.score(imported.to_driver())
    # set 1's club is kept as swap gear, which the driver says doesn't count
    assert [w for w in rescored["warnings"] if "swap slot" not in w] == []
    assert any("Wooden Club" in w and "swap slot" in w for w in rescored["warnings"])
    for stat in ROUND_TRIP_STATS:
        a, b = original["stats"][stat], rescored["stats"][stat]
        assert b == pytest.approx(a, rel=0.005), f"{stat}: original {a}, imported {b}"
    assert rescored["mainSkill"] == original["mainSkill"]


# Rigwald's Ferocity: 30% increased attack speed and 15% less damage in set 1, 10% reduced attack speed and 30%
# more damage in set 2.
RIGWALD_BUILD = {
    "name": "x", "class": "Warrior", "level": 90,
    "main_skill": {"name": "Boneshatter", "supports": ["Rigwald's Ferocity"]},
    "items": [{"base": "Plated Mace", "slot": "Weapon 1", "mods": ["Adds 40 to 70 Physical Damage"]},
              {"base": "Wooden Club", "slot": "Weapon 1 Swap"}],
    "runes": {"Weapon 1": ["Perfect Iron Rune"]},
}


@needs_pob
def test_an_import_keeps_the_number_of_the_weapon_set_it_is_used_in():
    """Rigwald's Ferocity gives other bonuses in each set: an import gets those of the set the code uses, and the
    code handed back is on that set too."""
    made = engine.score(CandidateBuild.model_validate(RIGWALD_BUILD).to_driver())
    scored = {}
    for number, xml in ((1, made["xml"]), (2, mirrored(made["xml"]))):
        original = engine.score_xml(xml)
        build = import_pob_xml(xml).candidate()
        assert build.weapon_set == (2 if number == 2 else None)
        assert {i.slot: i.base for i in build.items} == {"Weapon 1": "Plated Mace", "Weapon 1 Swap": "Wooden Club"}
        rescored = engine.score(build.to_driver())
        for stat in ROUND_TRIP_STATS:
            assert rescored["stats"][stat] == pytest.approx(original["stats"][stat], rel=0.005), (number, stat)
        assert {i["slot"] for i in rescored["items"]} == {"Weapon 1", "Weapon 1 Swap"}  # the engine's own names
        active = re.search(r'<ItemSet [^>]*weaponSet="(\d)"', rescored["xml"]).group(1)
        assert active == str(number)
        # the player's code and the one handed back list the weapon in use and its runes, not the other set's
        again = engine.score_xml(rescored["xml"])
        assert again["stats"]["CombinedDPS"] == pytest.approx(rescored["stats"]["CombinedDPS"], rel=0.0001)
        for result in (original, rescored, again):
            weapon = next(x for x in result["sockets"] if x["slot"] == "Weapon 1")
            assert "Plated Mace" in weapon["item"] and weapon["runes"] == ["Perfect Iron Rune"]
        assert import_pob_xml(rescored["xml"]).candidate().weapon_set == build.weapon_set
        scored[number] = rescored["stats"]
    assert scored[2]["Speed"] < scored[1]["Speed"] * 0.75
    assert scored[2]["CombinedDPS"] > scored[1]["CombinedDPS"] * 1.04
    # a build on set 2 leaves nothing behind for the next one
    after = engine.score(CandidateBuild.model_validate(RIGWALD_BUILD).to_driver())
    assert after["stats"] == made["stats"]


@needs_pob
def test_a_set_2_build_is_optimized_like_the_same_build_on_set_1():
    """The set changes nothing but Rigwald's Ferocity, which isn't among the best here: same weapon, runes, supports."""
    data = {**RIGWALD_BUILD, "main_skill": {"name": "Boneshatter"}}
    options = {"max_evaluations": 700, "top_n": 1}
    best = {}
    for number in (None, 2):
        build = CandidateBuild.model_validate({**data, "weapon_set": number})
        found = engine.optimize(build.to_driver(), dict(options))["variants"][0]
        result = found["result"]
        best[number] = (result["stats"]["CombinedDPS"], found["main_supports"],
                        sorted((i["name"], i["slot"]) for i in result["items"]),
                        [(s["slot"], s["runes"]) for s in result["sockets"]])
        assert any(s["slot"] == "Weapon 1" and s["runes"] for s in result["sockets"])
        assert re.search(r'<ItemSet [^>]*weaponSet="(\d)"', found["xml"]).group(1) == str(number or 1)
    assert best[2] == best[None] and "Rigwald's Ferocity" not in best[2][1]


# -- both weapon sets: Path of Building's Full DPS --------------------------------

SPARK_GROUP = '<Skill enabled="true" mainActiveSkill="1">\n\t\t\t\t<Gem nameSpec="Spark"'
ARCHMAGE_GROUP = '<Skill enabled="true">\n\t\t\t\t<Gem nameSpec="Archmage"'


def two_set_xml(active: str, archmage: str, *, full_dps: bool = True) -> str:
    """FEATURES_XML on weapon set `active`, Spark (the main skill) in Full DPS, Archmage with the set
    attributes `archmage` (and in Full DPS), and one passive of each weapon set (111 in set 1, 222 in set 2)."""
    xml = with_weapon_set(f' weaponSet="{active}"')
    xml = xml.replace('<WeaponSet2 nodes="111,222"/>', '<WeaponSet1 nodes="111"/><WeaponSet2 nodes="222"/>')
    assert xml.count(SPARK_GROUP) == 1 and xml.count(ARCHMAGE_GROUP) == 1
    xml = xml.replace(SPARK_GROUP, SPARK_GROUP.replace('mainActiveSkill="1"', 'mainActiveSkill="1" includeInFullDPS="true"'))
    flag = ' includeInFullDPS="true"' if full_dps else ""
    return xml.replace(ARCHMAGE_GROUP, ARCHMAGE_GROUP.replace('enabled="true"', f'enabled="true"{flag} {archmage}'))


def archmage_of(build: CandidateBuild):
    return next(g for g in build.other_skills if g.gems[0] == "Archmage")


def test_a_skill_of_the_other_weapon_set_in_full_dps_keeps_both_sets():
    result = import_pob_xml(two_set_xml("1", 'set1="false" set2="true"'))
    build = result.candidate()
    assert build.two_sets()
    assert build.main_skill.full_dps is True
    archmage = archmage_of(build)
    assert archmage.full_dps is True and archmage.weapon_sets == [2]
    # set 1's passive counts as set 1's; set 2's is kept apart, for set 2's skills only
    assert build.set1_passives == [111] and build.set2_passives == [222]
    assert 111 in build.passives and 222 not in build.passives
    assert warned(result, "1 weapon-set 2 passives are kept for its own skills (Full DPS)")
    assert not warned(result, "other weapon set are not kept")
    payload = build.to_driver()
    assert payload["set1_passives"] == [111] and payload["set2_passives"] == [222]
    group = next(g for g in payload["skills"] if g["gems"][0]["name"] == "Archmage")
    assert group["weapon_sets"] == [2] and group["full_dps"] is True
    assert payload["skills"][0]["full_dps"] is True


def test_a_build_on_weapon_set_2_numbers_its_own_set_1():
    # the active set is the one scored: PoB's set 2 becomes set 1, and PoB's set 1 the other set
    result = import_pob_xml(two_set_xml("2", 'set1="true" set2="false"'))
    build = result.candidate()
    assert build.two_sets() and archmage_of(build).weapon_sets == [2]
    assert build.set1_passives == [222] and build.set2_passives == [111]
    assert 222 in build.passives and 111 not in build.passives
    assert {i.slot: i.name for i in build.items if i.slot.startswith("Weapon")}["Weapon 1"] == "Doom Song"
    assert warned(result, "1 weapon-set 1 passives are kept for its own skills (Full DPS)")


@pytest.mark.parametrize(("archmage", "full_dps"), [
    ('set1="false" set2="true"', False),  # set 2's skill isn't in Full DPS
    ('set1="true" set2="true"', True),    # in both sets: nothing of set 2's own to score
    ('set2="false"', True),               # set 1 only
    ("", True),                           # no attributes: both sets
])
def test_a_build_without_a_set_2_skill_in_full_dps_is_scored_on_one_set(archmage, full_dps):
    result = import_pob_xml(two_set_xml("1", archmage, full_dps=full_dps))
    build = result.candidate()
    assert not build.two_sets()
    assert build.set1_passives == [] and build.set2_passives == []
    assert build.main_skill.full_dps is None and all(g.full_dps is None and g.weapon_sets is None
                                                     for g in build.other_skills)
    assert 111 in build.passives and 222 not in build.passives  # as before: set 1's kept, set 2's not
    assert warned(result, "1 passives of the other weapon set are not kept")
    payload = build.to_driver()
    assert "set2_passives" not in payload and all("weapon_sets" not in g and "full_dps" not in g
                                                  for g in payload["skills"])


def test_two_sets_without_set_2_passives_still_keep_set_1s_apart():
    # set 1's passives count only in set 1, so they don't raise set 2's skill
    result = import_pob_xml(two_set_xml("1", 'set1="false" set2="true"').replace('<WeaponSet2 nodes="222"/>', ""))
    build = result.candidate()
    assert build.two_sets() and build.set1_passives == [111] and build.set2_passives == []
    assert warned(result, "1 weapon-set 1 passives are kept for this set's skills")
    assert not warned(result, "kept as ordinary passives")


def test_a_main_skill_used_only_in_the_other_set_scores_one_set():
    # the main skill is scored in this set, so the sets' skills wouldn't be where Path of Building puts them
    xml = two_set_xml("1", 'set1="false" set2="true"').replace(
        'mainActiveSkill="1" includeInFullDPS="true"', 'mainActiveSkill="1" includeInFullDPS="true" set1="false" set2="true"')
    result = import_pob_xml(xml)
    build = result.candidate()
    assert not build.two_sets() and build.set2_passives == [] and archmage_of(build).weapon_sets is None
    assert warned(result, "the main skill is used only in the build's other weapon set")


def test_a_skill_group_used_only_in_weapon_set_3_is_not_kept():
    result = import_pob_xml(two_set_xml("1", 'set1="false" set2="false" set3="true"'))
    assert not any(g.gems[0] == "Archmage" for g in result.candidate().other_skills)
    assert warned(result, "skill groups used only in weapon set 3 are not kept: Archmage")


def test_a_main_skill_of_the_other_weapon_set_is_said():
    xml = two_set_xml("1", "").replace('mainActiveSkill="1" includeInFullDPS="true"',
                                        'mainActiveSkill="1" includeInFullDPS="true" set1="false" set2="true"')
    result = import_pob_xml(xml)
    assert result.candidate().main_skill.name == "Spark"
    assert warned(result, "the main skill is used only in the build's other weapon set")


# Lightning Arrow with a bow in set 1; Boneshatter, with a club, only in set 2; both in Full DPS. Feathered
# Fletching (a bow notable, 17 points, asked for by name) is set 1's; Heavy Weaponry (a mace notable, 12
# points) set 2's. Two attribute nodes give intelligence, the rest dexterity.
TWO_SET_BUILD = {
    "name": "x", "class": "Ranger", "level": 90,
    "main_skill": {"name": "Lightning Arrow", "full_dps": True},
    "other_skills": [{"gems": ["Boneshatter"], "full_dps": True, "weapon_sets": [2]}],
    "passives": ["Feathered Fletching"], "set1_passives": ["Feathered Fletching"], "set2_passives": [41512],
    "attribute_preference": "dexterity", "attribute_split": {"intelligence": 2},
    "items": [{"base": "Crude Bow", "slot": "Weapon 1", "mods": ["Adds 10 to 20 Lightning Damage"]},
              {"base": "Wooden Club", "slot": "Weapon 1 Swap", "mods": ["Adds 40 to 70 Physical Damage"]}],
}


def mirrored(xml: str) -> str:
    """The same build saved on weapon set 2: the sets' weapons, skill groups and passives swapped."""
    for a, b in (('set1="', 'set2="'), ("<WeaponSet1", "<WeaponSet2"), ('name="Weapon 1"', 'name="Weapon 1 Swap"'),
                 ('name="Weapon 2"', 'name="Weapon 2 Swap"')):
        xml = xml.replace(b, "\0").replace(a, b).replace("\0", a)
    assert xml.count('weaponSet="1"') == 2
    return xml.replace('weaponSet="1"', 'weaponSet="2"')


@needs_pob
@pytest.mark.parametrize("on_set_2", [False, True])
def test_full_dps_of_both_weapon_sets_matches_path_of_building(on_set_2):
    """End to end: Path of Building's Full DPS of a build with a skill in each weapon set, and set 2's own
    passives, is what its import gets; Boss DPS (the main skill alone) is unchanged by set 2."""
    made = engine.score(CandidateBuild.model_validate(TWO_SET_BUILD).to_driver())
    # each set's points are carved out of the normal ones: 17 + 12 used, 17 counted (PoB's rule)
    assert made["weaponSetPointsUsed"] == [17, 12] and made["weaponSetPointsAvailable"] == 24
    assert made["passivePointsUsed"] == 17
    # the intelligence nodes are the build's own (set 1's here), never set 2's
    sets = {int(n): ids.split(",") for n, ids in re.findall(r'<WeaponSet(\d) nodes="([^"]*)"', made["xml"])}
    intel = re.search(r'intNodes="([^"]*)"', made["xml"]).group(1).split(",")
    assert len(intel) == 2 and set(intel) <= set(sets[1]) and not set(intel) & set(sets[2])
    xml = mirrored(made["xml"]) if on_set_2 else made["xml"]
    original = engine.score_xml(xml)
    imported = import_pob_xml(xml).candidate()
    assert imported.two_sets() and len(imported.set2_passives) == 12 and 41512 in imported.set2_passives
    assert len(imported.set1_passives) == 17 and set(imported.set1_passives) <= set(imported.passives)
    assert imported.attribute_preference == "dexterity" and imported.attribute_split == {"intelligence": 2}
    rescored = engine.score(imported.to_driver())
    own, other = (2, 1) if on_set_2 else (1, 2)  # the sets keep their numbers in Path of Building
    assert rescored["weaponSetPointsUsed"] == ([12, 17] if on_set_2 else [17, 12])
    assert rescored["passivePointsUsed"] == 17
    assert [w for w in rescored["warnings"] if "swap slot" not in w] == []
    for stat in ("FullDPS", "Dex", "Int", *ROUND_TRIP_STATS):
        a, b = original["stats"][stat], rescored["stats"][stat]
        assert b == pytest.approx(a, rel=0.005), f"{stat}: original {a}, imported {b}"
    assert sorted(rescored["allocatedNodes"]) == sorted(original["allocatedNodes"])
    # the code handed back has each set's passives in the same set as the code it came from
    in_sets = lambda x: {n: set(ids.split(",")) for n, ids in re.findall(r'<WeaponSet(\d) nodes="([^"]*)"', x)}  # noqa: E731
    assert in_sets(rescored["xml"]) == in_sets(xml)
    full = rescored["fullDps"]
    assert full["sets"] == 2 and full["total"] == pytest.approx(original["stats"]["FullDPS"], rel=0.005)
    by_skill = {s["name"]: s for s in full["skills"]}
    assert by_skill["Boneshatter"]["set"] == other and by_skill["Lightning Arrow"]["set"] == own
    assert by_skill["Lightning Arrow"]["dps"] == pytest.approx(rescored["stats"]["CombinedDPS"], rel=0.005)
    # set 2's passives raise set 2's skill only
    without = engine.score(CandidateBuild.model_validate({**TWO_SET_BUILD, "set2_passives": []}).to_driver())
    plain = {s["name"]: s["dps"] for s in without["fullDps"]["skills"]}
    assert by_skill["Boneshatter"]["dps"] > plain["Boneshatter"] * 1.3
    assert by_skill["Lightning Arrow"]["dps"] == pytest.approx(plain["Lightning Arrow"], rel=0.005)
    assert without["stats"]["CombinedDPS"] == pytest.approx(rescored["stats"]["CombinedDPS"], rel=0.005)


@needs_pob
def test_a_skill_in_both_weapon_sets_is_not_given_a_set_it_may_not_be():
    # Path of Building's entries don't say which set each came from: a name used in both sets gets none
    both = {**TWO_SET_BUILD, "other_skills": [
        {"gems": ["Spark", "Controlled Destruction"], "full_dps": True, "weapon_sets": [1]},
        {"gems": ["Spark"], "full_dps": True, "weapon_sets": [2]}]}
    full = engine.score(CandidateBuild.model_validate(both).to_driver())["fullDps"]
    assert full["sets"] == 2
    assert [s.get("set") for s in full["skills"] if s["name"] == "Spark"] == [None, None]
    assert next(s for s in full["skills"] if s["name"] == "Lightning Arrow")["set"] == 1


@needs_pob
def test_a_build_written_by_hand_has_no_full_dps_of_both_sets():
    written = CandidateBuild.model_validate(TWO_SET_BUILD).without_import_only()
    assert written.set2_passives == [] and not written.two_sets()
    scored = engine.score(written.to_driver())
    assert scored.get("fullDps") is None and scored.get("weaponSetPointsUsed") is None


def test_account_and_notes_are_never_copied(features):
    text = json.dumps(features.to_dict())
    for secret in ("SECRETACCOUNT", "SECRETCHARACTER", "MyCharacterName", "Private notes"):
        assert secret not in text


def test_imported_build_reaches_the_driver(features):
    payload = features.candidate().to_driver()
    assert payload["passives"][:2] == [2857, 7998]
    assert payload["skills"][0]["gems"][0] == {"name": "Spark", "level": 20, "quality": 20}


# -- round trip through Path of Building ---------------------------------------

ROUND_TRIP_STATS = ("CombinedDPS", "Life", "EnergyShield")


def assert_round_trip(xml: str) -> tuple[dict, dict]:
    imported = import_pob_xml(xml)
    # its rare armour without quality gets 20% on import (tests/test_quality.py): given to the original too
    original = engine.score_xml(xml.replace("Quality: 0\n", "Quality: 20\n"))
    rescored = engine.score(imported.candidate().to_driver())
    assert rescored["warnings"] == []
    for stat in ROUND_TRIP_STATS:
        a, b = original["stats"][stat], rescored["stats"][stat]
        assert b == pytest.approx(a, rel=0.005), f"{stat}: original {a}, imported {b}"
    assert sorted(rescored["allocatedNodes"]) == sorted(original["allocatedNodes"])
    assert rescored["mainSkill"] == original["mainSkill"]
    return original, rescored


@needs_pob
@pytest.mark.parametrize("name", EXAMPLE_CODES)
def test_round_trip_examples(name):
    assert_round_trip(pobcode.decode(code(name)))


@needs_pob
def test_round_trip_rares_runes_and_magic_items():
    """A PoB-saved build with ranged, crafted and negative mods, a socketed rune and a magic item."""
    titan = CandidateBuild.model_validate(json.loads((EXAMPLES / "candidate-build-titan.json").read_text()))
    xml = engine.score(titan.to_driver())["xml"]
    weapon = "Implicits: 0\nAdds 40 to 70 Physical Damage\n20% increased Attack Speed"
    assert weapon in xml
    xml = xml.replace(
        weapon,
        "Implicits: 0\n{tags:physical_damage}{range:0.8}Adds (30-45) to (60-80) Physical Damage\n"
        "{crafted}{range:1}(15-25)% increased Attack Speed\n{range:0.25}-(10-20)% increased Attack Speed",
    )
    xml = re.sub(r"(Full Plate\n(?:.*\n)*?)Implicits: 0", r"\1Sockets: S S\nRune: Desert Rune\nRune: None\nImplicits: 0", xml, count=1)
    belt = (
        '<Item id="99">\nRarity: MAGIC\nHale Wide Belt of the Whale\nImplicits: 0\n'
        "{range:0.5}+(20-40) to maximum Life\n{range:0.3}+(10-20)% to Fire Resistance\nCorrupted\n</Item>\n<ItemSet"
    )
    xml = xml.replace("<ItemSet", belt, 1).replace('itemId="0" itemPbURL="" name="Belt"', 'itemId="99" itemPbURL="" name="Belt"')
    xml = re.sub(r"\s*<ModRange[^>]*/>", "", xml)
    # Let PoB load and save it, so the input is exactly what PoB writes (runes rebuilt, ranges tagged).
    saved = engine.score_xml(xml)["xml"]
    assert "Desert Rune" in saved and "Wide Belt" in saved
    original, rescored = assert_round_trip(saved)
    assert original["stats"]["FireResist"] == rescored["stats"]["FireResist"]


def test_huge_numbers_are_a_clean_import_error_or_default():
    assert 'level="93"' in FEATURES_XML and 'mainSocketGroup="' in FEATURES_XML
    xml = FEATURES_XML.replace('level="93"', 'level="1e999"', 1).replace('mainSocketGroup="', 'mainSocketGroup="inf" x="', 1)
    try:
        import_pob_xml(xml)
    except PobImportError:
        pass  # a clear error is fine; an OverflowError is not


@needs_pob
def test_round_trip_choice_options_and_an_attribute_split():
    # a code's choice passive options and its attribute split come back as they were, without warnings
    from exalt_engine.build_format import CandidateBuild

    made = CandidateBuild.model_validate({
        "name": "x", "class": "Duelist", "ascendancy": "Master at Arms", "level": 90,
        "main_skill": {"name": "Charged Slash"}, "items": [{"base": "Corroded Longsword", "slot": "Weapon 1"}],
        "ascendancy_nodes": ["Bait and Switch"], "passives": ["Heavy Blade"],
        "attribute_preference": "dexterity", "attribute_split": {"strength": 2},
    })
    xml = engine.score(made.to_driver())["xml"]
    imported = import_pob_xml(xml).candidate()
    assert "Defensive Styles: Bait and Switch" in imported.ascendancy_nodes
    assert not any("choice passive" in w for w in import_pob_xml(xml).warnings)
    original, rescored = assert_round_trip(xml)
    assert rescored["choices"] == original["choices"] == [
        {"choice": "Defensive Styles", "option": "Bait and Switch"},
        {"choice": "Formative Years", "option": "Blackguard Training"}]
    assert rescored["attributeNodes"] == original["attributeNodes"] == {"dexterity": 12, "strength": 2}
    assert imported.attribute_preference == "dexterity" and imported.attribute_split == {"strength": 2}


# -- nodes this Path of Building doesn't have (a code from a newer Path of Building) ------------------------

FEATURE_NODES = {54447, 40721, 2857, 7998, 4059, 8569, 10382, 56349, 61403, 111, 222}
NEWER_XML = FEATURES_XML.replace('8569,10382,56349,61403,111,222">', '8569,10382,56349,61403,111,222,99901,99902,99903">').replace(
    '<WeaponSet2 nodes="111,222"/>', '<WeaponSet1 nodes="99903,7998"/><WeaponSet2 nodes="111,222,99901"/>')


def _all_passives(result):
    build = result.candidate()
    return {p for p in [*build.passives, *build.ascendancy_nodes] if isinstance(p, int)}


def test_nodes_the_engines_path_of_building_lacks_are_left_out_with_one_warning():
    result = import_pob_xml(NEWER_XML, FEATURE_NODES)
    assert not _all_passives(result) & {99901, 99902, 99903}
    assert {7998, 54447} <= _all_passives(result)  # the known ones, the active weapon set's too, are kept
    notes = [w for w in result.warnings if "aren't in Exalt Engine's Path of Building" in w]
    assert len(notes) == 1 and notes[0].startswith("3 passive nodes aren't ") and "newer Path of Building" in notes[0]
    assert result.warnings[0] == notes[0]  # first, so a list cut short still shows it
    # the same through a code
    assert _all_passives(import_pob_code(pobcode.encode(NEWER_XML), FEATURE_NODES)) == _all_passives(result)


@pytest.mark.parametrize("known", [None, set(), frozenset()])
def test_without_a_node_list_every_node_is_kept(known):
    result = import_pob_xml(NEWER_XML, known)
    assert {99902, 99903} <= _all_passives(result)
    assert not any("aren't in Exalt Engine's Path of Building" in w for w in result.warnings)


def test_a_build_with_only_known_nodes_gets_no_warning():
    assert not any("aren't in Exalt Engine's Path of Building" in w
                   for w in import_pob_xml(FEATURES_XML, FEATURE_NODES).warnings)


def test_one_unknown_node_gets_a_singular_warning():
    one = FEATURES_XML.replace("61403,111,222\">", "61403,111,222,99902\">")
    notes = [w for w in import_pob_xml(one, FEATURE_NODES).warnings if "Exalt Engine's Path of Building" in w]
    assert len(notes) == 1 and notes[0].startswith("1 passive node isn't ") and "it is not kept" in notes[0]


def test_quest_reward_passives_are_left_to_the_engine(monkeypatch):
    """Every build is scored with the usual campaign quest rewards, so an imported one's own aren't kept as passives."""
    from exalt_engine import pob_import

    quest = [{"id": 99801, "name": "Skull", "usual": True}, {"id": 99802, "name": "Vial", "usual": True},
             {"id": 99803, "name": "Clan Relics", "usual": False}]
    monkeypatch.setattr(pob_import, "_meta", lambda: {"treeVersion": "1_0", "questNodes": quest})
    known = frozenset(FEATURE_NODES) | {q["id"] for q in quest}

    def imported(*ids):
        extra = "".join(f",{i}" for i in ids)
        result = import_pob_xml(FEATURES_XML.replace('61403,111,222">', f'61403,111,222{extra}">'), known)
        assert not _all_passives(result) & {q["id"] for q in quest}
        return [w for w in result.warnings if "quest rewards" in w]

    assert imported() == [] == imported(99801, 99802)  # none (an older code), or just the usual ones
    assert len(imported(99801)) == 1 and "not kept" not in imported(99801)[0]
    assert imported(99801, 99802, 99803)[0].endswith("not kept: Clan Relics")
    # stored under a weapon set (Path of Building does that in its weapon-set mode): not that set's passives
    for tag in ("WeaponSet1", "WeaponSet2"):
        spec = FEATURES_XML.replace("</Spec>", f'<{tag} nodes="99801,99802"/></Spec>', 1)
        result = import_pob_xml(spec, known)
        plain = import_pob_xml(FEATURES_XML, known)
        assert (result.build, result.warnings) == (plain.build, plain.warnings)


@needs_pob
def test_the_engine_lists_its_trees_nodes_once():
    ids = engine.tree_node_ids()
    assert len(ids) > 3000 and 54447 in ids and 99901 not in ids
    assert engine.tree_node_ids() is ids  # asked once


@needs_pob
def test_the_node_list_is_the_latest_trees_even_after_scoring_an_older_tree():
    latest = engine.tree_node_ids()
    engine._tree_nodes = None
    try:
        engine.score_xml(FEATURES_XML.replace('treeVersion="1_0"', 'treeVersion="0_1"'))
        assert engine.tree_node_ids() == latest
    finally:
        engine._tree_nodes = latest


def test_a_failed_node_list_is_not_asked_for_again(monkeypatch):
    from exalt_engine.pob import PobError

    fresh, calls = PobEngine(), []

    def broken(op, **kw):
        calls.append(op)
        raise PobError("no tree")

    monkeypatch.setattr(fresh, "request", broken)
    with pytest.raises(PobError):
        fresh.tree_node_ids()
    assert fresh.tree_node_ids() == frozenset() and calls == ["tree_nodes"]  # an empty set: no list, no wait


def test_a_crash_while_listing_nodes_is_asked_again(monkeypatch):
    from exalt_engine.pob import PobCrash

    fresh, calls = PobEngine(), []

    def crashing(op, **kw):
        calls.append(op)
        raise PobCrash("PoB timed out")

    monkeypatch.setattr(fresh, "request", crashing)
    for _ in range(2):
        with pytest.raises(PobCrash):
            fresh.tree_node_ids()
    assert calls == ["tree_nodes", "tree_nodes"]


def test_the_node_list_is_asked_for_only_when_the_code_has_passives():
    asked = []

    def nodes():
        asked.append(1)
        return FEATURE_NODES

    no_passives = re.sub(r'(<Spec [^>]*)nodes="[^"]*"', r'\1nodes=""', NEWER_XML)
    no_passives = re.sub(r"<WeaponSet\d[^>]*/>", "", no_passives)
    import_pob_xml(no_passives, nodes)
    assert not asked
    result = import_pob_xml(NEWER_XML, nodes)
    assert asked == [1] and not _all_passives(result) & {99901, 99902, 99903}


def test_nodes_an_older_tree_had_get_their_own_reason():
    old = NEWER_XML.replace('treeVersion="1_0"', 'treeVersion="0_3"')
    note = next(w for w in import_pob_xml(old, FEATURE_NODES).warnings if "Exalt Engine's Path of Building" in w)
    assert "taken out of the passive tree" in note and "newer Path of Building" not in note


def test_up_to_the_cap_unknown_nodes_are_left_out_and_more_is_refused():
    from exalt_engine.pob_import import MAX_UNKNOWN_NODES

    def with_unknown(n):
        extra = ",".join(str(99000 + i) for i in range(n))
        return FEATURES_XML.replace('61403,111,222">', f'61403,111,222,{extra}">')

    note = import_pob_xml(with_unknown(MAX_UNKNOWN_NODES), FEATURE_NODES).warnings[0]
    assert note.startswith(f"{MAX_UNKNOWN_NODES} passive nodes aren't ")
    assert "spirit, life or resistances" in note and "may be a little low" in note
    with pytest.raises(PobImportError, match="newer Path of Building, and Exalt Engine needs an update"):
        import_pob_xml(with_unknown(MAX_UNKNOWN_NODES + 1), FEATURE_NODES)
    with pytest.raises(PobImportError, match="too old to read"):
        import_pob_xml(with_unknown(MAX_UNKNOWN_NODES + 1).replace('treeVersion="1_0"', 'treeVersion="0_3"'),
                       FEATURE_NODES)


# -- tree jewels that let passives be taken without a path --------------------------

WRAPPED = "Passives in Radius of Resonance can be Allocated\nwithout being connected to your tree"  # the game's text
SPLIT_TEXT = "Can Allocate Passive Skills from the Shadow's starting point"


def with_tree_jewel(name: str, base: str, text: str, *, socket: int = 61403, head: str = "") -> str:
    """FEATURES_XML with this jewel in a socket of its tree (61403 is one its tree takes)."""
    item = f'<Item id="77">\nRarity: UNIQUE\n{name}\n{base}\n{head}Implicits: 0\n{text}\nCorrupted\n</Item>\n'
    xml = FEATURES_XML.replace('<Socket nodeId="61403" itemId="5"/>', f'<Socket nodeId="{socket}" itemId="77"/>')
    return xml.replace('<Item id="1">', item + '<Item id="1">', 1)


def test_the_two_path_jewels_are_kept():
    result = import_pob_xml(with_tree_jewel("From Nothing", "Diamond", WRAPPED))
    assert [j.model_dump() for j in result.candidate().path_jewels] == [
        {"jewel": "From Nothing", "of": "Resonance", "socket": 61403}]
    assert warned(result, "From Nothing jewel (Resonance) is kept") and not warned(result, "jewels are not kept")
    result = import_pob_xml(with_tree_jewel("Split Personality", "Ruby", SPLIT_TEXT))
    assert [(j.jewel, j.of) for j in result.candidate().path_jewels] == [("Split Personality", "Shadow")]
    # Path of Building's own text lists every version and says which is chosen
    versions = "Variant: Blood Magic\nVariant: Resonance\nSelected Variant: 2\n"
    lines = "\n".join(f"{{variant:{i}}}Passives in radius of {k} can be Allocated without being connected to your tree"
                      for i, k in ((1, "Blood Magic"), (2, "Resonance")))
    result = import_pob_xml(with_tree_jewel("From Nothing", "Diamond", lines, head=versions))
    assert result.candidate().path_jewels[0].of == "Resonance"


def test_a_path_jewel_that_cannot_be_kept_is_said_first():
    ring = "Only affects Passives in Medium Ring\nPassives in Radius can be Allocated without being connected to your tree"
    both = WRAPPED + "\nPassives in radius of Blood Magic can be Allocated without being connected to your tree"
    for name, text in (("Controlled Metamorphosis", ring), ("From Nothing", both),
                       ("From Nothing", WRAPPED.replace("Resonance", "Nowhere"))):
        result = import_pob_xml(with_tree_jewel(name, "Diamond", text))
        assert result.candidate().path_jewels == []
        assert result.warnings[0].startswith(PATH_JEWEL_LOST) and name in result.warnings[0]
        assert warned(result, "tree jewels are not kept", name)


def test_a_path_jewel_in_a_socket_the_tree_does_not_take_does_nothing():
    result = import_pob_xml(with_tree_jewel("From Nothing", "Diamond", WRAPPED, socket=34483))
    assert result.candidate().path_jewels == [] and not warned(result, PATH_JEWEL_LOST)


@needs_pob
@pytest.mark.parametrize("jewel, passives, points, without", [
    ({"jewel": "From Nothing", "of": "Resonance", "socket": 34483}, [34483, "Event Horizon", "Chakra of Thought"], 22, 46),
    ({"jewel": "Split Personality", "of": "Shadow", "socket": 11753}, [11753, "Flow Like Water"], 17, 33)])
def test_a_build_with_a_path_jewel_keeps_its_points(jewel, passives, points, without):
    """End to end: scored, exported, imported and scored again, the tree is the same one, at the same cost."""
    data = {"name": "x", "class": "Mercenary", "level": 90, "main_skill": {"name": "Spark"}, "passives": passives}
    assert engine.score(CandidateBuild.model_validate(data).to_driver())["passivePointsUsed"] == without
    made = engine.score(CandidateBuild.model_validate({**data, "path_jewels": [jewel]}).to_driver())
    assert made["passivePointsUsed"] == points and made["warnings"] == []
    assert made["pathJewels"] == [{**jewel, "equipped": True}]
    if jewel["jewel"] == "From Nothing":  # what each cost, not the length of the path it didn't need
        assert {t["name"]: t["cost"] for t in made["pathedTargets"][1:]} == {"Event Horizon": 1, "Chakra of Thought": 1}
    original = engine.score_xml(made["xml"])
    assert original["passivePointsUsed"] == points
    imported = import_pob_xml(made["xml"]).candidate()
    assert [j.model_dump() for j in imported.path_jewels] == [jewel]
    again = engine.score(imported.to_driver())
    assert sorted(again["allocatedNodes"]) == sorted(original["allocatedNodes"])
    assert again["stats"] == pytest.approx(original["stats"], rel=0.005)


@needs_pob
def test_the_driver_takes_only_path_jewels_a_character_can_have():
    data = {"name": "x", "class": "Mercenary", "level": 90, "main_skill": {"name": "Spark"}, "passives": [34483]}
    jewel = {"jewel": "From Nothing", "of": "Resonance", "socket": 34483}
    payload = CandidateBuild.model_validate(data).to_driver()
    for bad in ({**jewel, "of": "Everything (QoL Test Variant)"}, {**jewel, "of": "Nowhere"}, {**jewel, "socket": 1},
                {**jewel, "jewel": "Megalomaniac"}):
        got = engine.score({**payload, "path_jewels": [bad]})
        assert got.get("pathJewels") is None and any("a character can't have it there" in w for w in got["warnings"])
    twice = engine.score({**payload, "path_jewels": [jewel, {**jewel, "of": "Blood Magic", "socket": 11753}]})
    assert [j["of"] for j in twice["pathJewels"]] == ["Resonance"]
    # without its socket the jewel does nothing, and the result says so
    none = engine.score({**payload, "passives": ["Event Horizon"], "path_jewels": [jewel]})
    assert none["pathJewels"][0]["equipped"] is False and "From Nothing" not in none["xml"]
    # no path is bought to the jewel's passives before its socket is taken, however far the socket is
    ring = {**payload, "passives": ["Event Horizon", "Chakra of Thought", 34483], "path_jewels": [jewel]}
    for cls, points in (("Monk", 28), ("Sorceress", 36), ("Druid", 37), ("Mercenary", 22)):
        got = engine.score({**ring, "class": cls})
        assert got["passivePointsUsed"] == points == sum(t["cost"] for t in got["pathedTargets"]), cls
    # both jewels at once
    both = engine.score({**payload, "passives": [34483, 11753], "path_jewels": [
        jewel, {"jewel": "Split Personality", "of": "Shadow", "socket": 11753}]})
    assert all(j["equipped"] for j in both["pathJewels"]) and "Split Personality" in both["xml"]
