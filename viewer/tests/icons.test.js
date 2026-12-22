// In-browser tests for icons.js (skill icons and support gem colours). Open viewer/tests/icons.html from a
// local server. Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

import {
  DEFAULT_CREDIT,
  emptyIconManifest,
  gemMarker,
  iconFor,
  iconManifest,
  parseIconManifest,
  preloadIcons,
  safeIconUrl,
  supportColour,
} from '../js/icons.js';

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

function ok(value, label) {
  if (!value) throw new Error(`${label}: expected a truthy value, got ${JSON.stringify(value)}`);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(check, label, ms = 3000) {
  const end = Date.now() + ms;
  for (;;) {
    const v = check();
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${label}`);
    await sleep(10);
  }
}

const VIEWER = new URL('../', location.href).href;
// a real 4x4 WebP (the real icons are Path of Exile art, made on the player's computer)
const WEBP = 'data:image/webp;base64,UklGRh4AAABXRUJQVlA4TBEAAAAvA8AAAAdQlEIVtP+BiOh/AAA=';

const manifest = parseIconManifest({
  credit: '  Art (c)\n  GGG ',
  skills: { SparkPlayer: 'icons/sorceressspark.webp', FireballPlayer: 'icons/sorceressgreaterfireball.webp' },
  names: { Spark: 'icons/sorceressspark.webp', '  Ice   Nova ': 'icons/icenova-12.webp' },
  supports: { 'Lightning Penetration': 'int', 'Martial Tempo': 'dex', Brutality: 'str', Odd: 'purple' },
  supportIds: { SupportBrutalityPlayer: 'str' },
});

await test('safeIconUrl takes only same-origin icons/<name>.webp paths', () => {
  eq(safeIconUrl('icons/sorceressspark.webp'), `${VIEWER}icons/sorceressspark.webp`);
  eq(safeIconUrl('icons/ice-nova-12.webp'), `${VIEWER}icons/ice-nova-12.webp`);
  const bad = [null, '', 42, 'https://web.poecdn.com/icons/x.webp', '//evil.example/icons/x.webp', '/icons/x.webp',
    'icons/../x.webp', 'icons/X.webp', 'icons/x.png', 'icons/x.webp?y', 'icons/sub/x.webp', 'icons/-x.webp',
    'data:image/webp;base64,AAAA', 'javascript:alert(1)', 'icons/x.webp\n'];
  for (const url of bad) eq(safeIconUrl(url), null, String(url));
});

await test('parseIconManifest keeps the good entries and drops the rest', () => {
  eq(manifest.credit, 'Art (c) GGG');
  eq([...manifest.skills.keys()], ['SparkPlayer', 'FireballPlayer']);
  eq([...manifest.names.keys()], ['spark', 'ice nova'], 'names fold case and spaces');
  eq([...manifest.labels], [['spark', 'Spark'], ['ice nova', 'Ice Nova']], 'and keep how they are written');
  eq([...manifest.supports], [['lightning penetration', 'int'], ['martial tempo', 'dex'], ['brutality', 'str']]);
  eq([...manifest.supportIds], [['SupportBrutalityPlayer', 'str']]);
  const bad = parseIconManifest({
    skills: { A: 'https://x.example/a.webp', B: 7, ['C'.repeat(121)]: 'icons/c.webp' },
    names: ['icons/a.webp'], supports: 'int', supportIds: null, credit: 5,
  });
  eq([bad.credit, bad.skills.size, bad.names.size, bad.labels.size, bad.supports.size, bad.supportIds.size],
    [DEFAULT_CREDIT, 0, 0, 0, 0, 0]);
  const twice = parseIconManifest({ names: { spark: 'icons/a.webp', Spark: 'icons/b.webp', Arc: 'https://x/a.webp' } });
  eq([...twice.labels], [['spark', 'spark']], 'one label a name, never one without a good icon');
  for (const input of ['{nope', '[]', 'null', null, 3, []]) {
    const m = parseIconManifest(input);
    eq([m.credit, m.skills.size, m.supports.size], [DEFAULT_CREDIT, 0, 0], String(input));
  }
  const many = {};
  for (let i = 0; i < 6000; i += 1) many[`S${i}`] = 'icons/x.webp';
  eq(parseIconManifest({ skills: many }).skills.size, 5000, 'capped');
});

await test('iconFor finds a skill by its id, else by its name; never a support', () => {
  eq(iconFor({ skillId: 'FireballPlayer', name: 'Spark' }, manifest), `${VIEWER}icons/sorceressgreaterfireball.webp`, 'id first');
  eq(iconFor({ skillId: 'Unknown', name: '  spark ' }, manifest), `${VIEWER}icons/sorceressspark.webp`, 'by name');
  eq(iconFor({ name: 'ICE NOVA' }, manifest), `${VIEWER}icons/icenova-12.webp`);
  eq(iconFor({ name: 'Spark', support: true }, manifest), null, 'support');
  eq(iconFor({ name: 'Nothing' }, manifest), null);
  eq([iconFor(null, manifest), iconFor({}, manifest)], [null, null]);
  eq(iconFor({ name: 'Spark' }, emptyIconManifest()), null, 'empty manifest');
});

await test('supportColour by skill id, else by name', () => {
  eq(supportColour({ skillId: 'SupportBrutalityPlayer', name: 'Lightning Penetration' }, manifest), 'str', 'id first');
  eq(supportColour({ name: 'lightning  penetration' }, manifest), 'int');
  eq(supportColour({ name: 'Martial Tempo' }, manifest), 'dex');
  eq([supportColour({ name: 'Odd' }, manifest), supportColour({ name: 'x' }, manifest), supportColour(null, manifest)],
    [null, null, null]);
});

await test('gemMarker gives supports a dot coloured by their attribute, and plain dots without data', () => {
  const cases = [
    [{ name: 'Lightning Penetration', support: true }, 'gem-dot gem-dot-int', 'Intelligence'],
    [{ name: 'Martial Tempo', support: true }, 'gem-dot gem-dot-dex', 'Dexterity'],
    [{ skillId: 'SupportBrutalityPlayer', name: 'Brutality', support: true }, 'gem-dot gem-dot-str', 'Strength'],
    [{ name: 'Unknown Support', support: true }, 'gem-dot', ''],
    [{ name: 'Unknown Skill' }, 'gem-dot', ''],
  ];
  for (const [gem, className, title] of cases) {
    const el = gemMarker(gem, { manifest });
    eq([el.tagName, el.className, el.title, el.getAttribute('aria-hidden')], ['SPAN', className, title, 'true'], gem.name);
  }
  const plain = gemMarker({ name: 'Lightning Penetration', support: true }, { manifest: emptyIconManifest() });
  eq(plain.className, 'gem-dot', 'no colours on the public site without data');
  eq(gemMarker({ name: 'Spark' }).className, 'gem-dot', 'the module manifest before preloading');
});

await test('gemMarker shows a skill icon, decorative, and fires iconchange once it loads', async () => {
  const el = gemMarker({ name: 'Spark' }, { manifest, size: 40 });
  eq([el.className, el.style.width, el.getAttribute('aria-hidden')], ['gem-icon', '40px', 'true']);
  const img = el.querySelector('img');
  eq([img.alt, img.width, img.referrerPolicy, img.getAttribute('src')],
    ['', 40, 'no-referrer', `${VIEWER}icons/sorceressspark.webp`]);
  // an icon that fails to load becomes the dot (a broken picture stands in for a missing file)
  img.src = 'data:image/webp;base64,AAAA';
  document.body.append(el);
  const parent = el.parentNode;
  await until(() => !el.isConnected, 'the fallback');
  const dot = parent.lastElementChild;
  eq(dot.className, 'gem-dot', 'a plain dot in its place');
  dot.remove();

  const loaded = gemMarker({ name: 'Spark' }, { manifest });
  let events = 0;
  document.body.addEventListener('iconchange', () => { events += 1; }, { once: true });
  document.body.append(loaded);
  loaded.querySelector('img').src = WEBP; // stands in for an icon the server has
  await until(() => loaded.classList.contains('gem-icon-loaded'), 'loaded');
  eq(events, 1, 'one bubbling iconchange');
  ok(loaded.isConnected, 'still shown');
  loaded.remove();

  // fallback: false (beside a title, where there was never a dot): a failed icon just goes
  const head = document.createElement('div');
  const titled = gemMarker({ name: 'Spark' }, { manifest, fallback: false });
  titled.querySelector('img').src = 'data:image/webp;base64,AAAA';
  head.append(titled);
  document.body.append(head);
  await until(() => !titled.isConnected, 'removed');
  eq(head.children.length, 0, 'nothing in its place');
  head.remove();
});

await test('the shipped data/icons.json has no icons: the public site shows dots', async () => {
  eq(iconManifest().skills.size, 0, 'empty before loading');
  const m = await preloadIcons();
  eq(await preloadIcons(), m, 'fetched once');
  eq([m.credit, m.skills.size, m.names.size], [DEFAULT_CREDIT, 0, 0]);
  eq(iconManifest(), m);
});

// ---------------------------------------------------------------------------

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
