// In-browser tests for the share card (sharecard.js). Open viewer/tests/sharecard.html from a
// local server that serves the repository root (the tests fetch ../../examples/*.pob.txt).
// Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

import { decodePobCode } from '../js/pob.js';
import {
  CARD_WIDTH,
  CARD_HEIGHT,
  cleanText,
  fitText,
  fitList,
  pickCardStats,
  fitProjection,
  layoutChips,
  shareCardModel,
  shareCardFileName,
  drawShareCard,
  shareCardBlob,
  SITE_ADDRESS,
} from '../js/sharecard.js';
import { headlineStats } from '../js/pob.js';

const results = [];

async function test(name, fn) {
  try {
    const note = await fn();
    results.push({ name, ok: true, note: typeof note === 'string' ? note : '' });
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
  if (!cond) throw new Error(label);
}

// One "pixel" per code point keeps the text-fitting tests independent of fonts.
const charMeasure = (s) => Array.from(s).length * 10;

async function fetchText(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`could not fetch ${url}: HTTP ${r.status}`);
  return r.text();
}

function loadImage(src, crossOrigin) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    if (crossOrigin) img.crossOrigin = crossOrigin;
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error(`image failed to load: ${src}`));
    img.src = src;
  });
}

async function pngInfo(blob) {
  const head = new Uint8Array(await blob.slice(0, 8).arrayBuffer());
  const bmp = await createImageBitmap(blob);
  const info = { type: blob.type, signature: Array.from(head), width: bmp.width, height: bmp.height };
  bmp.close();
  return info;
}

const PNG_SIGNATURE = [137, 80, 78, 71, 13, 10, 26, 10];

/** Count pixels in a region close to the allocated-node gold. */
function goldPixels(canvas, x, y, w, h) {
  const data = canvas.getContext('2d').getImageData(x, y, w, h).data;
  let n = 0;
  for (let i = 0; i < data.length; i += 4) {
    const [r, g, b] = [data[i], data[i + 1], data[i + 2]];
    if (r > 180 && g > 130 && b < 120 && r > b + 80) n++;
  }
  return n;
}

const [treeData, candidate, sample] = await Promise.all([
  fetch('../data/tree.json').then((r) => r.json()),
  fetchText('../../examples/candidate-build.pob.txt').then(decodePobCode),
  fetchText('../../examples/sample-pob-code.txt').then(decodePobCode),
]);

const FULL_STATS = new Map([
  ['CombinedDPS', 1234567],
  ['Life', 3000],
  ['EnergyShield', 4000],
  ['Mana', 1500],
  ['Spirit', 100],
  ['TotalEHP', 50000],
  ['Armour', 1000],
  ['Evasion', 2000],
  ['FireResist', 75],
  ['ColdResist', 75],
  ['LightningResist', 60],
  ['ChaosResist', -10],
  ['EffectiveMovementSpeedMod', 1.2],
]);

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

await test('fitText leaves short text alone and truncates long text with an ellipsis', () => {
  eq(fitText('hello', 100, charMeasure), 'hello');
  eq(fitText('hello world', 60, charMeasure), 'hello…');
  eq(fitText('hello world', 5, charMeasure), '', 'nothing fits');
  eq(fitText('', 100, charMeasure), '');
  eq(fitText(null, 100, charMeasure), '');
});

await test('fitText never splits a surrogate pair', () => {
  eq(fitText('😀😀😀😀', 30, charMeasure), '😀😀…');
  eq(fitText('稲妻の魔術師ストームウィーバー', 50, charMeasure), '稲妻の魔…');
});

await test('fitList adds "+N more" for names that do not fit', () => {
  const names = ['Alpha', 'Beta', 'Gamma'];
  eq(fitList(names, 200, charMeasure), 'Alpha · Beta · Gamma');
  eq(fitList(names, 150, charMeasure), 'Alpha · +2 more');
  eq(fitList([], 150, charMeasure), '');
  const first = fitList(['A very long keystone name indeed', 'B'], 160, charMeasure);
  ok(charMeasure(first) <= 160 && first.endsWith('+1 more'), `first name truncated: ${first}`);
});

await test('cleanText removes control and direction-override characters and caps length', () => {
  eq(cleanText('  Spark\n\tStorm\u202eweaver\u0000  '), 'Spark Stormweaver');
  eq(cleanText('x'.repeat(500), 20).length, 20);
  ok(cleanText('x'.repeat(500), 20).endsWith('…'), 'ellipsis');
  eq(cleanText(undefined), '');
  ok(!/[\ud800-\udbff](?![\udc00-\udfff])/.test(cleanText('😀'.repeat(100), 20)), 'no lone surrogate');
});

await test('pickCardStats: DPS and defences first, then resistances, capped at 8', () => {
  const picked = pickCardStats(headlineStats(FULL_STATS));
  eq(
    picked.map((s) => s.label),
    ['DPS', 'Life', 'Energy Shield', 'Effective HP', 'Fire res.', 'Cold res.', 'Lightning res.', 'Chaos res.']
  );
  eq(pickCardStats(headlineStats(FULL_STATS), { max: 12 }).length, 12);
});

await test('pickCardStats fills the first row with other stats when some are missing', () => {
  const stats = new Map([
    ['EnergyShield', 4000],
    ['Mana', 1500],
    ['Spirit', 100],
    ['Armour', 1000],
    ['FireResist', 75],
  ]);
  eq(pickCardStats(headlineStats(stats)).map((s) => s.label), ['Energy Shield', 'Spirit', 'Mana', 'Armour', 'Fire res.']);
  eq(pickCardStats([]), []);
  eq(pickCardStats(undefined), []);
});

await test('fitProjection fits and centres points in a box', () => {
  const p = fitProjection([{ x: 0, y: 0 }, { x: 3000, y: 1500 }], { x: 10, y: 20, w: 300, h: 300 }, { pad: 0, minExtent: 0 });
  eq(p.scale, 0.1);
  eq(p.project(0, 0), [10, 95]);
  eq(p.project(3000, 1500), [310, 245]);
  const one = fitProjection([{ x: 500, y: -500 }], { x: 0, y: 0, w: 200, h: 100 }, { pad: 0, minExtent: 1000 });
  eq(one.project(500, -500), [100, 50], 'single point centred');
  eq(one.scale, 0.1, 'minExtent stops a single node from filling the box');
  eq(fitProjection([], { x: 0, y: 0, w: 10, h: 10 }), null);
  eq(fitProjection([{ x: NaN, y: 1 }], { x: 0, y: 0, w: 10, h: 10 }), null);
  eq(fitProjection([{ x: 1, y: 1 }], { x: 0, y: 0, w: 0, h: 10 }), null);
});

await test('layoutChips wraps rows and makes room for a "+N" chip', () => {
  const all = layoutChips([100, 100, 100], 250, { gap: 10, maxRows: 2 });
  eq(all.chips.map((c) => [c.x, c.row]), [[0, 0], [110, 0], [0, 1]]);
  eq(all.more, null);
  eq(all.rows, 2);
  const over = layoutChips([100, 100, 100, 100, 100], 250, { gap: 10, maxRows: 2, moreWidth: () => 40 });
  eq(over.chips.length, 3);
  eq(over.more, { count: 2, x: 110, row: 1, w: 40 });
  eq(layoutChips([], 250).rows, 0);
});

await test('shareCardFileName is a safe slug', () => {
  eq(shareCardFileName({ mainSkill: { name: 'Spark' }, ascendancy: 'Stormweaver' }), 'spark-stormweaver.png');
  eq(shareCardFileName({ className: 'Sorceress' }), 'sorceress.png');
  eq(shareCardFileName({ mainSkill: { name: 'Électrique / ../..\\Lich' } }), 'electrique-lich-unknown-class.png');
  eq(shareCardFileName({ mainSkill: { name: '稲妻' }, ascendancy: 'ストーム' }), 'exalt-engine-build.png');
  eq(shareCardFileName(null), 'unknown-class.png');
  ok(shareCardFileName({ className: 'x'.repeat(500) }).length <= 64, 'length capped');
});

await test('shareCardModel on the decoded candidate build', () => {
  const m = shareCardModel(candidate.build, { treeData });
  ok(m.title.endsWith('Stormweaver'), `title: ${m.title}`);
  eq(m.title, `${candidate.build.mainSkill.name} Stormweaver`);
  ok(m.meta.includes('Level 90') && m.meta.includes('Sorceress (Stormweaver)'), `meta: ${m.meta}`);
  eq(m.stats[0].label, 'DPS');
  ok(m.skill && m.skill.supports.length > 0, 'main skill has supports');
  ok(m.passives && m.passives.points > 0, 'passive points counted');
  eq(shareCardModel(candidate.build, { treeData, title: 'My  build\n' }).title, 'My build');
});

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------

await test('drawShareCard draws the candidate build at 1200x630 with a tree thumbnail', () => {
  const canvas = document.getElementById('preview');
  const r = drawShareCard(canvas, candidate.build, { treeData });
  canvas.style.maxWidth = '100%';
  eq([canvas.width, canvas.height], [CARD_WIDTH, CARD_HEIGHT]);
  eq([r.tree, r.portrait], [true, false]);
  const gold = goldPixels(canvas, 776, 214, 376, 346);
  ok(gold > 200, `allocated nodes/edges visible in the thumbnail (${gold} gold pixels)`);
});

await test('drawShareCard draws the sample build, and scale 2 gives 2400x1260', () => {
  const canvas = document.createElement('canvas');
  const r = drawShareCard(canvas, sample.build, { treeData, scale: 2 });
  eq([canvas.width, canvas.height], [2400, 1260]);
  eq([r.width, r.height, r.tree], [2400, 1260, true]);
});

await test('drawShareCard without tree data skips the thumbnail', () => {
  const canvas = document.createElement('canvas');
  const r = drawShareCard(canvas, candidate.build, {});
  eq(r.tree, false);
  // The stat tiles stretch across the whole card: a tile (panel colour), not the tree panel, is here.
  eq(Array.from(canvas.getContext('2d').getImageData(1100, 180, 1, 1).data), [21, 26, 35, 255], 'tile at the right edge');
  const withTree = document.createElement('canvas');
  drawShareCard(withTree, candidate.build, { treeData });
  eq(Array.from(withTree.getContext('2d').getImageData(1100, 180, 1, 1).data), [11, 13, 18, 255], 'tree panel there instead');
});

await test('drawShareCard copes with empty and hostile builds', () => {
  const longName = 'Ш'.repeat(5000);
  const builds = [
    {},
    null,
    undefined,
    { className: '', level: 0, stats: new Map(), skills: { groups: [] }, mainSkill: null, items: [], tree: null },
    {
      className: longName,
      ascendancy: '\u202eإعصار العاصفة 稲妻の魔術師 😀'.repeat(50),
      level: NaN,
      stats: new Map([
        ['CombinedDPS', Infinity],
        ['Life', NaN],
        ['FireResist', -Infinity],
      ]),
      skills: {
        groups: [
          {
            index: 1,
            enabled: true,
            gems: Array.from({ length: 16 }, (_, i) => ({ name: `${'Support'.repeat(20)} ${i}\n<script>`, support: i > 0, enabled: true })),
          },
          { index: 2, enabled: true, gems: [{ name: 'Другое умение', support: false, enabled: true }] },
        ],
      },
      mainSkill: { groupIndex: 1, name: longName, gem: { level: 20, quality: 20 } },
      tree: { classId: 999, nodes: new Set([1, 2, 3, 999999]) },
    },
    { tree: { classId: 7, nodes: new Set() }, stats: 'not a map', skills: { groups: [null, { gems: null }] } },
  ];
  for (const [i, b] of builds.entries()) {
    for (const opts of [{}, { treeData }]) {
      const canvas = document.createElement('canvas');
      const r = drawShareCard(canvas, b, opts);
      eq([canvas.width, canvas.height], [CARD_WIDTH, CARD_HEIGHT], `build ${i}`);
      eq(r.tree, false, `build ${i} has no drawable tree`);
    }
  }
});

await test('drawShareCard draws a loaded portrait and ignores unusable ones', async () => {
  const img = await loadImage('portrait-fixture.svg');
  const canvas = document.createElement('canvas');
  eq(drawShareCard(canvas, candidate.build, { treeData, portrait: img }).portrait, true);
  eq(drawShareCard(canvas, candidate.build, { portrait: new Image() }).portrait, false, 'unloaded image');
  eq(drawShareCard(canvas, candidate.build, { portrait: {} }).portrait, false, 'not an image');
});

await test('drawShareCard draws a loaded skill icon before the main skill, and ignores unusable ones', async () => {
  const img = await loadImage('portrait-fixture.svg');
  const canvas = document.createElement('canvas');
  const r = drawShareCard(canvas, candidate.build, { treeData, skillIcon: img });
  eq([r.skillIcon, r.portrait], [true, false], 'the icon alone');
  eq(drawShareCard(canvas, candidate.build, { skillIcon: new Image() }).skillIcon, false, 'unloaded image');
  eq(drawShareCard(canvas, candidate.build, { skillIcon: {} }).skillIcon, false, 'not an image');
  const noSkill = { ...candidate.build, mainSkill: null };
  eq(drawShareCard(canvas, noSkill, { skillIcon: img }).skillIcon, false, 'no main skill, no icon');
});

await test('drawShareCard draws the logo in the footer, beside the site\'s address, and ignores unusable ones', async () => {
  eq(SITE_ADDRESS, 'exaltengine.com');
  const logo = await loadImage('../img/logo-96.jpg');
  const canvas = document.createElement('canvas');
  eq(drawShareCard(canvas, candidate.build, { treeData, logo }).logo, true);
  // the logo takes the diamond's place at the footer's left: a 30px square from (48, 593)
  const square = (c) => c.getContext('2d').getImageData(48, 593, 30, 30).data.join(',');
  const withLogo = square(canvas);
  const plain = document.createElement('canvas');
  eq(drawShareCard(plain, candidate.build, { treeData }).logo, false, 'no logo given');
  ok(square(plain) !== withLogo, 'the logo changes the footer');
  eq(drawShareCard(plain, candidate.build, { logo: new Image() }).logo, false, 'unloaded image');
  eq(drawShareCard(plain, candidate.build, { logo: {} }).logo, false, 'not an image');
  eq(drawShareCard(plain, candidate.build, null).logo, false, 'no options at all');
  // the viewer's own logo leaves the canvas exportable (shareCardBlob would quietly drop a tainting one)
  canvas.toDataURL();
});

await test('the share image\'s footer says exaltengine.com, with or without the logo', async () => {
  const logo = await loadImage('../img/logo-96.jpg');
  for (const opts of [{ treeData, logo }, { treeData }]) {
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    const drawn = [];
    const fillText = ctx.fillText.bind(ctx);
    ctx.fillText = (str, ...rest) => {
      drawn.push(str);
      return fillText(str, ...rest);
    };
    drawShareCard(canvas, candidate.build, opts);
    const made = drawn.lastIndexOf('Exalt Engine');
    ok(made > 0 && drawn[made - 1] === 'Made with ', `"Made with Exalt Engine" (${opts.logo ? 'logo' : 'diamond'})`);
    eq(drawn[made + 1], `  ·  ${SITE_ADDRESS}`, opts.logo ? 'logo' : 'diamond');
  }
});

await test('shareCardBlob returns a 1200x630 PNG (2400x1260 with scale 2)', async () => {
  const blob = await shareCardBlob(candidate.build, { treeData });
  const info = await pngInfo(blob);
  eq(info, { type: 'image/png', signature: PNG_SIGNATURE, width: 1200, height: 630 });
  const big = await pngInfo(await shareCardBlob(sample.build, { treeData, scale: 2 }));
  eq([big.width, big.height], [2400, 1260]);
  const empty = await pngInfo(await shareCardBlob({}, {}));
  eq([empty.type, empty.width], ['image/png', 1200]);
});

await test('shareCardBlob with a same-origin portrait keeps it', async () => {
  const img = await loadImage('portrait-fixture.svg');
  const info = await pngInfo(await shareCardBlob(candidate.build, { treeData, portrait: img }));
  eq([info.width, info.height], [1200, 630]);
});

await test('cross-origin portrait: canvas is tainted, shareCardBlob redraws without it', async () => {
  const host = location.hostname;
  const other = host === '127.0.0.1' ? 'localhost' : host === 'localhost' ? '127.0.0.1' : '';
  if (!other) return 'skipped: open the page on localhost or 127.0.0.1 to run it';
  const url = new URL('portrait-fixture.svg', location.href);
  url.hostname = other;
  const img = await loadImage(url.href); // no crossOrigin: drawing it taints the canvas
  const canvas = document.createElement('canvas');
  eq(drawShareCard(canvas, candidate.build, { treeData, portrait: img }).portrait, true);
  let tainted = false;
  try {
    canvas.toDataURL();
  } catch (e) {
    tainted = e.name === 'SecurityError';
  }
  ok(tainted, 'expected the cross-origin image to taint the canvas');
  const info = await pngInfo(await shareCardBlob(candidate.build, { treeData, portrait: img }));
  eq([info.type, info.width, info.height], ['image/png', 1200, 630]);
  const icon = await pngInfo(await shareCardBlob(candidate.build, { treeData, skillIcon: img }));
  eq([icon.type, icon.width, icon.height], ['image/png', 1200, 630], 'a cross-origin skill icon too');
  const logo = await pngInfo(await shareCardBlob(candidate.build, { treeData, logo: img }));
  eq([logo.type, logo.width, logo.height], ['image/png', 1200, 630], 'a cross-origin logo too');
  return '';
});

const failed = results.filter((r) => !r.ok);
const list = document.getElementById('results');
for (const r of results) {
  const li = document.createElement('li');
  li.textContent = `${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.ok ? (r.note ? ` (${r.note})` : '') : ` - ${r.msg}`}`;
  li.style.color = r.ok ? '#6fd38a' : '#ff6b6b';
  list.append(li);
}
document.getElementById('summary').textContent = `${results.length - failed.length}/${results.length} passed`;
document.title = failed.length ? 'FAIL' : 'PASS';
window.__testResults = results;
