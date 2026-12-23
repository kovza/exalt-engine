// In-browser tests for compare.js (two-build comparison).
// Fixtures are copies of examples/sample-pob-code.txt (A) and examples/candidate-build.pob.txt (B).
// Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

import { decodePobCode, parseBuild, parseXml } from '../js/pob.js';
import {
  buildHeader,
  compareBuilds,
  compareGear,
  compareStats,
  diffStat,
  parseCompareHash,
  splitNames,
  GEAR_STATUS_TEXT,
} from '../js/compare.js';
import { allocatedSummary } from '../js/tree.js';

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

function ok(cond, label) {
  if (!cond) throw new Error(label || 'expected true');
}

async function text(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.text();
}

let A;
let B;
let tree;
await test('fixtures load (two real PoB codes and the tree data)', async () => {
  A = (await decodePobCode(await text('fixtures/sample-pob-code.txt'))).build;
  B = (await decodePobCode(await text('fixtures/candidate-build.pob.txt'))).build;
  tree = await (await fetch('../data/tree.json')).json();
  ok(A && B && tree.nodes, 'loaded');
});

const cmp = A && B && tree ? compareBuilds(A, B, tree) : null;

await test('headers: title, class/ascendancy, level', () => {
  eq(cmp.headers[0].title, 'Spark Stormweaver');
  eq(cmp.headers[1].title, 'Spark Stormweaver');
  eq(cmp.headers[0].meta, 'Level 90 · Sorceress (Stormweaver) · Main skill: Spark');
  eq(cmp.headers[1].level, 90);
});

await test('headline stats side by side with differences', () => {
  const by = Object.fromEntries(cmp.stats.map((s) => [s.label, s]));
  eq(cmp.stats[0].label, 'DPS', 'DPS first');
  eq(by.DPS.a.text, '289');
  eq(by.DPS.b.text, '6,616');
  eq(by.DPS.diff.better, 'b');
  eq(by.DPS.diff.text, '▲ +2,190% (+6,327)');
  eq(by['Fire res.'].a.text, '-20%');
  eq(by['Fire res.'].diff.text, '▲ +35 pts', 'resists diff in points, not %');
  eq(by['Fire res.'].diff.better, 'b');
  eq(by.Life.diff, { delta: 0, text: '= same', better: 'same' });
  eq(by['Energy Shield'].diff.better, 'b');
  eq(by.Mana.diff.better, 'b', 'B has more mana');
});

await test('main skill and supports: only in A / only in B / shared', () => {
  const s = cmp.skills;
  eq(s.a.name, 'Spark');
  eq(s.b.name, 'Spark');
  eq(s.sameSkill, true);
  eq(s.a.supports.map((g) => g.name), ['Controlled Destruction']);
  eq(s.supports.shared, ['Controlled Destruction']);
  eq(s.supports.onlyA, []);
  eq(s.supports.onlyB, ['Lightning Attunement', 'Lightning Exposure', 'Projectile Acceleration']);
});

await test('a choice passive shows the option it was set to', () => {
  // Master at Arms' Defensive Styles, set to Bait and Switch
  const chosen = allocatedSummary(tree, new Set([57008]), new Map([[57008, 25284]])).ascendancy[0];
  eq(chosen.name, 'Defensive Styles: Bait and Switch');
  ok(chosen.stats.some((l) => l.includes('Deflect')), 'its stats');
  eq(allocatedSummary(tree, new Set([57008])).ascendancy[0].name, 'Defensive Styles', 'no option: the passive');
  eq(allocatedSummary(tree, new Set([57008]), {}).ascendancy[0].name, 'Defensive Styles', 'not a map');
});

await test('campaign quest rewards are free: not passive points', () => {
  const small = { n: 'Life', t: 'Normal', s: [] };
  const made = { nodes: { 1: small, 2: { n: 'Gembloom Skull', t: 'Normal', s: ['+30 to Spirit'], q: true } } };
  const sum = allocatedSummary(made, new Set([1, 2]));
  eq([sum.points, sum.ascPoints, sum.missing], [1, 0, []]);
});

await test('keystones and notables: only in A / only in B / shared', () => {
  const p = cmp.passives;
  const sumA = allocatedSummary(tree, A.tree.nodes);
  const sumB = allocatedSummary(tree, B.tree.nodes);
  eq(p.points, [sumA.points, sumB.points]);
  for (const key of ['keystones', 'notables', 'ascendancy']) {
    const d = p[key];
    eq(d.onlyA.length + d.shared.length, sumA[key].length, `${key} A`);
    eq(d.onlyB.length + d.shared.length, sumB[key].length, `${key} B`);
    const namesB = new Set(sumB[key].map((n) => n.name));
    ok(d.onlyA.every((n) => !namesB.has(n)), `${key} onlyA not in B`);
    ok(d.shared.every((n) => namesB.has(n)), `${key} shared in B`);
  }
  ok(p.notables.onlyB.length > 0, 'B has notables A lacks');
});

await test('gear by slot, marking slots that differ', () => {
  const rows = Object.fromEntries(cmp.gear.map((r) => [r.slot, r]));
  eq(cmp.gear.map((r) => r.slot), ['Weapon 1', 'Body Armour', 'Ring 1', 'Ring 2'], 'canonical slot order');
  eq(rows['Weapon 1'].status, 'same');
  eq(rows['Weapon 1'].a.name, "Adonia's Ego");
  eq(rows['Body Armour'].status, 'onlyB');
  eq(rows['Body Armour'].a, null);
  eq(rows['Body Armour'].b, { name: 'Storm Shroud', base: 'Silk Robe', rarity: 'rare' });
  eq(rows['Ring 1'].status, 'different');
  eq([rows['Ring 1'].a.name, rows['Ring 1'].b.name], ['Exalt Target', 'Cold Loop']);
  eq(rows['Ring 2'].status, 'onlyB');
  for (const r of cmp.gear) ok(GEAR_STATUS_TEXT[r.status], 'status text');
});

await test('a build compared with itself is all "same"', () => {
  const self = compareBuilds(B, B, tree);
  ok(self.stats.every((s) => s.diff.better === 'same'), 'stats');
  ok(self.gear.every((r) => r.status === 'same'), 'gear');
  eq(self.skills.supports.onlyA.length + self.skills.supports.onlyB.length, 0);
  eq(self.passives.notables.onlyA.length + self.passives.notables.onlyB.length, 0);
});

await test('without tree data: passives are null and the header uses the build ascendancy', () => {
  const c = compareBuilds(A, B, null);
  eq(c.passives, null);
  eq(c.headers[0].title, 'Spark Stormweaver');
  eq(c.gear.length, 4);
});

await test('diffStat: percentages, signs, infinity, zero base and missing values', () => {
  eq(diffStat('num', 100, 112), { delta: 12, text: '▲ +12% (+12)', better: 'b' });
  eq(diffStat('num', 1000, 950), { delta: -50, text: '▼ -5% (-50)', better: 'a' });
  eq(diffStat('big', 1e6, 2.5e6).text, '▲ +150% (+1.5M)');
  eq(diffStat('num', 0, 50), { delta: 50, text: '▲ +50', better: 'b' }, 'no % from zero');
  eq(diffStat('num', -10, 5).text, '▲ +15', 'no % from a negative base');
  eq(diffStat('num', 5, Infinity).text, '▲ higher');
  eq(diffStat('num', Infinity, Infinity).better, 'same');
  eq(diffStat('num', null, 5), { delta: null, text: '–', better: '' });
  eq(diffStat('resist', 75, 60), { delta: -15, text: '▼ -15 pts', better: 'a' });
  eq(diffStat('resist', 75, 75.2).better, 'same', 'rounds to zero');
  eq(diffStat('movespeed', 1, 1.1).text, '▲ +10 pts');
});

await test('compareStats keeps stats present on only one side', () => {
  const rows = compareStats(new Map([['Life', 100]]), new Map([['EnergyShield', 50], ['TotalDPS', 10]]));
  eq(rows.map((r) => r.label), ['DPS', 'Life', 'Energy Shield']);
  eq(rows[0].a, null);
  eq(rows[1].b, null);
  eq(rows[1].diff.better, '');
});

await test('splitNames is case-insensitive and keeps order', () => {
  eq(splitNames(['Spark', 'Arc', 'arc'], ['ARC', 'Frost']), { onlyA: ['Spark'], onlyB: ['Frost'], shared: ['Arc'] });
});

await test('gear: same base with different mods, and jewel sockets keyed by node', () => {
  const xml = (mod, jewelNode) => `<PathOfBuilding2><Build/><Items activeItemSet="1">
    <Item id="1">Rarity: RARE\nGrim Band\nGold Ring\n${mod}</Item>
    <Item id="2">Rarity: MAGIC\nRuby of Life</Item>
    <ItemSet id="1"><Slot name="Ring 1" itemId="1"/></ItemSet></Items>
    <Tree activeSpec="1"><Spec nodes="1"><Sockets><Socket nodeId="${jewelNode}" itemId="2"/></Sockets></Spec></Tree></PathOfBuilding2>`;
  const a = parseBuild(parseXml(xml('+10 to Strength', 26196)));
  const b = parseBuild(parseXml(xml('+20 to Strength', 61834)));
  const rows = compareGear(a, b, null);
  eq(rows.map((r) => [r.slot, r.status]), [
    ['Ring 1', 'mods'],
    ['Jewel socket', 'onlyA'],
    ['Jewel socket', 'onlyB'],
  ]);
});

await test('parseCompareHash', () => {
  eq(parseCompareHash('#compare=abc,def'), ['abc', 'def']);
  eq(parseCompareHash('https://x.org/viewer/#compare=ab-_c,d%2Cx'), null, 'encoded comma gives three parts');
  eq(parseCompareHash('#compare=ab%2Dc,de'), ['ab-c', 'de']);
  eq(parseCompareHash('#compare=abc'), null);
  eq(parseCompareHash('#compare=abc,'), null);
  eq(parseCompareHash('#compare=a,b,c'), null);
  eq(parseCompareHash('#build=abc'), null);
  eq(parseCompareHash(''), null);
});

await test('buildHeader falls back to the class name', () => {
  eq(buildHeader({ className: 'Witch', ascendancy: '', level: 0, mainSkill: null, tree: null }, null).title, 'Witch');
  eq(buildHeader({ className: '', ascendancy: '', level: 0, mainSkill: null, tree: null }, null).title, 'Unknown class');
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
