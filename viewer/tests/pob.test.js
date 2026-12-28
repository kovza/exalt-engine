// Minimal in-browser tests for the pure parsing helpers. Open viewer/tests/ from a local server.
// Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

import {
  PobError,
  normalizeInput,
  base64ToBytes,
  applyRanges,
  stripTags,
  parseItemText,
  headlineStats,
  parseStatValue,
  formatNumber,
  isSupportGem,
  pickMainSkill,
  parseSkillSource,
  decodePobCode,
  cleanNotes,
  parseXml,
  parseBuild,
  LIMITS,
} from '../js/pob.js';
import { shortArc } from '../js/tree.js';

const results = [];

async function test(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
  } catch (e) {
    results.push({ name, ok: false, msg: e && e.message ? e.message : String(e) });
  }
}

function eq(actual, expected, label = '') {
  const a = JSON.stringify(actual);
  const b = JSON.stringify(expected);
  if (a !== b) throw new Error(`${label} expected ${b}, got ${a}`);
}

async function rejects(promiseFn, label) {
  try {
    await promiseFn();
  } catch (e) {
    if (e instanceof PobError) return e;
    throw new Error(`${label}: expected PobError, got ${e && e.name}: ${e && e.message}`);
  }
  throw new Error(`${label}: expected an error`);
}

async function encode(xml) {
  const stream = new Blob([new TextEncoder().encode(xml)]).stream().pipeThrough(new CompressionStream('deflate'));
  const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
  let bin = '';
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

const ITEM = `Rarity: UNIQUE
Adonia's Ego
Siphoning Wand
League: Dawn of the Hunt
Quality: 20
LevelReq: 65
Implicits: 2
{range:0.5}Grants Skill: Level (1-20) Power Siphon
Grants Skill: Pinnacle of Power
{range:0.5}+(100-150) to maximum Mana
+3 to Level of all Spell Skills
{range:0.5}(15-30)% increased Cast Speed
-10% to all Elemental Resistances per Power Charge
{range:0.5}+(-1-1) to Maximum Power Charges`;

const XML = `<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
  <Build className="Sorceress" ascendClassName="Stormweaver" level="90" mainSocketGroup="2">
    <PlayerStat stat="CombinedDPS" value="1234567.8"/>
    <PlayerStat stat="Life" value="1"/>
    <PlayerStat stat="FireResist" value="75"/>
    <PlayerStat stat="ChaosMaximumHitTaken" value="inf"/>
  </Build>
  <Items activeItemSet="1">
    <Item id="1">${ITEM.replace(/'/g, '&apos;')}<ModRange id="1" range="0.5"/></Item>
    <ItemSet id="1"><Slot name="Weapon 1" itemId="1"/><Slot name="Helmet" itemId="0"/></ItemSet>
  </Items>
  <Skills activeSkillSet="1">
    <SkillSet id="1">
      <Skill enabled="true" source="Item:1:Adonia&apos;s Ego, Siphoning Wand" slot="Weapon 1">
        <Gem nameSpec="Power Siphon" gemId="Metadata/Items/Gems/SkillGemPowerSiphon" skillId="PowerSiphonPlayer" level="11" quality="0" enabled="true"/>
      </Skill>
      <Skill enabled="true" mainActiveSkill="1">
        <Gem nameSpec="Spark" gemId="Metadata/Items/Gems/SkillGemSpark" skillId="SparkPlayer" level="20" quality="20" enabled="true"/>
        <Gem nameSpec="Controlled Destruction" gemId="Metadata/Items/Gems/SupportGemControlledDestruction" skillId="SupportControlledDestructionPlayer" level="1" quality="0" enabled="false"/>
      </Skill>
    </SkillSet>
  </Skills>
  <Tree activeSpec="1">
    <Spec classId="7" ascendClassId="1" treeVersion="1_0" nodes="54447,40721,61985">
      <Overrides><AttributeOverride intNodes="722" dexNodes="" strNodes=""/><VariantOverride nodeId="57008" effectId="25284"/><VariantOverride nodeId="0" effectId="5"/></Overrides>
    </Spec>
  </Tree>
  <Notes>^7Hello ^xFF0000world</Notes>
</PathOfBuilding2>`;

await test('a corrupted gem shows the level it plays at', () => {
  const levels = [['true', '1', 21], ['true', '-1', 19], ['true', '0', 20], ['true', 'nil', 20], ['true', '99', 22],
    ['false', '1', 20], ['nil', '1', 20]];
  for (const [corrupted, change, want] of levels) {
    const xml = XML.replace('level="20" quality="20"', `level="20" quality="20" corrupted="${corrupted}" corruptLevel="${change}"`);
    eq(parseBuild(parseXml(xml)).skills.groups[1].gems[0].level, want);
  }
});

await test('normalizeInput trims and strips whitespace', () => {
  eq(normalizeInput('  ab c\n d  '), 'abcd');
});

await test('normalizeInput extracts #build= from a share link', () => {
  eq(normalizeInput('https://example.org/viewer/#build=eNqrVg'), 'eNqrVg');
});

await test('normalizeInput rejects pobb.in links with a friendly error', async () => {
  const e = await rejects(() => normalizeInput('https://pobb.in/abc123'), 'pobb');
  if (!/paste/i.test(e.message)) throw new Error('message should tell the user to paste the code');
});

await test('base64ToBytes accepts url-safe, standard and unpadded input', () => {
  eq(Array.from(base64ToBytes('-_8')), [251, 255]);
  eq(Array.from(base64ToBytes('+/8=')), [251, 255]);
  eq(Array.from(base64ToBytes('AQID')), [1, 2, 3]);
});

await test('base64ToBytes rejects junk', async () => {
  await rejects(() => base64ToBytes('hello world!*'), 'junk');
  await rejects(() => base64ToBytes('abcde'), 'bad length');
});

await test('stripTags removes PoB inline tags', () => {
  const r = stripTags('{range:0.5}{crafted}{tags:life}+10 to maximum Life');
  eq(r.text, '+10 to maximum Life');
  eq(r.tags, { range: '0.5', crafted: true, tags: 'life' });
});

await test('applyRanges computes the rolled value like PoB', () => {
  eq(applyRanges('+(100-150) to maximum Mana', 0.5), '+125 to maximum Mana');
  eq(applyRanges('Grants Skill: Level (1-20) Power Siphon', 0.5), 'Grants Skill: Level 11 Power Siphon');
  eq(applyRanges('+(-1-1) to Maximum Power Charges', 0), '-1 to Maximum Power Charges');
  eq(applyRanges('(0.5-1.5)% of Damage Leeched', 1), '1.5% of Damage Leeched');
});

await test('parseItemText splits implicits and explicits and drops metadata', () => {
  const it = parseItemText(ITEM);
  eq(it.rarity, 'UNIQUE');
  eq(it.name, "Adonia's Ego");
  eq(it.base, 'Siphoning Wand');
  eq(
    it.implicits.map((m) => m.text),
    ['Grants Skill: Level 11 Power Siphon', 'Grants Skill: Pinnacle of Power']
  );
  eq(it.explicits.length, 5);
  eq(it.explicits[0].text, '+125 to maximum Mana');
});

await test('parseItemText handles magic items and variants', () => {
  const it = parseItemText(
    'Rarity: MAGIC\nSapphire Ring of Haste\nSelected Variant: 2\nImplicits: 1\n{variant:1}Old implicit\n{variant:2}+(20-30)% to Cold Resistance\n{crafted}+10 to Intelligence\nCorrupted'
  );
  eq(it.base, 'Sapphire Ring of Haste');
  eq(it.name, '');
  eq(it.implicits.length, 0, 'variant-1 implicit hidden');
  eq(it.explicits.map((m) => m.text), ['+25% to Cold Resistance', '+10 to Intelligence']);
  eq(it.explicits[1].kind, 'crafted');
  eq(it.flags, ['Corrupted']);
});

await test('stat values: inf and formatting', () => {
  eq(parseStatValue('inf'), Infinity);
  eq(formatNumber(1234567.8), '1.23M');
  eq(formatNumber(12345.6), '12,346');
  eq(formatNumber(288.93), '289');
  eq(formatNumber(82.18), '82.2');
  eq(formatNumber(Infinity), '∞');
});

await test('headlineStats picks DPS fallback, resist tones and movement speed', () => {
  const stats = new Map([
    ['TotalDPS', 100],
    ['FireResist', 75],
    ['ColdResist', 10],
    ['LightningResist', -50],
    ['EffectiveMovementSpeedMod', 1.1],
  ]);
  const list = headlineStats(stats);
  eq(list[0].stat, 'TotalDPS');
  eq(list.find((s) => s.stat === 'FireResist').tone, 'good');
  eq(list.find((s) => s.stat === 'ColdResist').tone, 'warn');
  eq(list.find((s) => s.stat === 'LightningResist').tone, 'bad');
  eq(list.find((s) => s.stat === 'EffectiveMovementSpeedMod').text, '+10%');
  eq(list.some((s) => s.stat === 'Life'), false, 'absent stats skipped');
});

await test('support detection and skill sources', () => {
  eq(isSupportGem('Metadata/Items/Gems/SupportGemFoo', 'Foo'), true);
  eq(isSupportGem('Metadata/Items/Gems/SkillGemSpark', 'SupportThing'), true);
  eq(isSupportGem('Metadata/Items/Gems/SkillGemSpark', 'SparkPlayer'), false);
  eq(parseSkillSource("Item:1:Adonia's Ego, Siphoning Wand").label, "Adonia's Ego, Siphoning Wand");
});

await test('pickMainSkill uses mainSocketGroup and mainActiveSkill', () => {
  const groups = [
    { index: 1, label: '', mainActiveSkill: 1, gems: [{ name: 'A', support: false, enabled: true }] },
    {
      index: 2,
      label: '',
      mainActiveSkill: 2,
      gems: [
        { name: 'Sup', support: true, enabled: true },
        { name: 'B', support: false, enabled: true },
        { name: 'C', support: false, enabled: true },
      ],
    },
  ];
  eq(pickMainSkill(groups, 2).name, 'C');
  eq(pickMainSkill(groups, 9).name, 'A');
});

await test('cleanNotes strips colour codes', () => {
  eq(cleanNotes('^7Hello ^xFF0000world'), 'Hello world');
});

await test('decodePobCode round trip', async () => {
  const code = await encode(XML);
  const { build } = await decodePobCode(`\n  ${code}  \n`);
  eq(build.className, 'Sorceress');
  eq(build.ascendancy, 'Stormweaver');
  eq(build.level, 90);
  eq(build.mainSkill.name, 'Spark');
  eq(build.skills.groups[0].source.kind, 'item');
  eq(build.skills.groups[1].gems[1].enabled, false);
  eq(build.items.length, 1);
  eq(build.items[0].slot, 'Weapon 1');
  eq(build.items[0].implicits.length, 2);
  eq(Array.from(build.tree.nodes), [54447, 40721, 61985]);
  eq(build.tree.attrOverrides.get(722), 'Intelligence');
  eq([...build.tree.variantOverrides], [[57008, 25284]], 'a choice passive\'s option; a broken one is skipped');
  eq(build.stats.get('ChaosMaximumHitTaken'), Infinity);
  eq(build.notes, 'Hello world');
});

await test('decodePobCode rejects truncated and garbage codes with PobError', async () => {
  const code = await encode(XML);
  await rejects(() => decodePobCode(code.slice(0, Math.floor(code.length / 2))), 'truncated');
  await rejects(() => decodePobCode('not a code at all'), 'garbage text');
  await rejects(() => decodePobCode('AAAAAAAAAAAAAAAA'), 'valid base64, not zlib');
  await rejects(async () => decodePobCode(await encode('<PathOfBuilding><Build/></PathOfBuilding>')), 'PoE1');
  await rejects(async () => decodePobCode(await encode('<!DOCTYPE x [<!ENTITY a "b">]><PathOfBuilding2/>')), 'DTD');
});

await test('shortArc picks the shorter direction', () => {
  const r = shortArc(1, 0, 0, 1, 0, 0); // 0 -> 90 degrees, clockwise on screen
  eq([Math.round(r.a1 * 100) / 100, Math.round(r.a2 * 100) / 100, r.ccw], [0, 1.57, false]);
  const w = shortArc(-1, 0.01, -1, -0.01, 0, 0); // across the +/-pi seam
  if (Math.abs(w.a2 - w.a1) > 0.1) throw new Error('arc should be short across the seam');
});

await test('one item in many slots is parsed once and slots are capped', () => {
  const lines = Array.from({ length: 2000 }, (_, i) => `+${i} to Strength`).join('\n');
  const slots = Array.from({ length: 500 }, (_, i) => `<Slot name="S${i}" itemId="1"/><Slot name="S${i}" itemId="1"/>`).join('');
  const xml = `<PathOfBuilding2><Build/><Items activeItemSet="1"><Item id="1">Rarity: RARE\nX\nGold Ring\n${lines}</Item><ItemSet id="1">${slots}</ItemSet></Items></PathOfBuilding2>`;
  const t0 = performance.now();
  const build = parseBuild(parseXml(xml));
  eq(build.items.length, LIMITS.slots);
  if (build.items[0].explicits.length > LIMITS.itemLines) throw new Error('item lines not capped');
  if (performance.now() - t0 > 2000) throw new Error('too slow');
});

await test('variant rules follow PoB (alt variants, versions, disabled, Requires Class)', () => {
  const item = parseItemText(['Rarity: UNIQUE', 'Thing', 'Gold Ring', 'Selected Variant: 1', 'Has Alt Variant: true',
    'Selected Alt Variant: 3', 'Selected Version: 2', 'Implicits: 1', 'Requires Class Witch', '{variant:1}Implicit A',
    '{variant:2}Not shown', '{variant:3}Alt shown', '{version:1}Old version', '{version:2}New version',
    '{disabled}Disabled rune', 'Twice Corrupted'].join('\n'));
  eq(item.implicits.map((m) => m.text), ['Implicit A']);
  eq(item.explicits.map((m) => m.text), ['Alt shown', 'New version']);
  eq(item.flags, ['Twice Corrupted']);
});

await test('huge numbers and out-of-range activeSpec', () => {
  eq(formatNumber(1e308), '1.00e+308');
  const xml = '<PathOfBuilding2><Build/><Tree activeSpec="9"><Spec nodes="1"/><Spec nodes="2,3"/></Tree></PathOfBuilding2>';
  eq([...parseBuild(parseXml(xml)).tree.nodes], [2, 3]);
});

const failed = results.filter((r) => !r.ok);
const list = document.getElementById('results');
for (const r of results) {
  const li = document.createElement('li');
  li.textContent = `${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.ok ? '' : ` - ${r.msg}`}`;
  li.style.color = r.ok ? '#6fd38a' : '#ff6b6b';
  list.append(li);
}
document.getElementById('summary').textContent = `${results.length - failed.length}/${results.length} passed`;
document.title = failed.length ? 'FAIL' : 'PASS';
window.__testResults = results;
