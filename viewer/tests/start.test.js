// In-browser tests for the start page helpers and portraits.js. Open viewer/tests/start.html from a
// local server. Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

import {
  LIMITS,
  MODES,
  cleanText,
  buildPrompt,
  ownBuildText,
  pickableClasses,
  ascendancyNotables,
  ascendancySummary,
} from '../js/start.js';
import {
  DEFAULT_CREDIT,
  emptyManifest,
  initials,
  parseManifest,
  portraitElement,
  portraitFor,
  preloadPortraits,
  safePortraitUrl,
} from '../js/portraits.js';
import { emptyIconManifest } from '../js/icons.js';
import { MAX_SUGGESTIONS, attachSkillPicker, knownSkill, matchSkills } from '../js/skillpicker.js';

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

// ---------------------------------------------------------------------------
// buildPrompt
// ---------------------------------------------------------------------------

await test('cleanText trims, collapses newlines and control characters, and caps length', () => {
  eq(cleanText('  Spark \n\n  of\tdoom\u0000 ', 80), 'Spark of doom');
  eq(cleanText('a' + String.fromCharCode(0x2028) + 'b\r\nc', 80), 'a b c');
  eq(cleanText('x'.repeat(500), 80).length, 80);
  eq(cleanText(null, 10), '');
  eq(cleanText('😀'.repeat(5), 3), '😀😀😀');
});

await test('buildPrompt with class, ascendancy and skill', () => {
  const p = buildPrompt({ className: 'Sorceress', ascendancy: 'Stormweaver', skill: 'Spark' });
  const first = p.split('\n')[0];
  eq(first, 'Use the Exalt Engine tools to design a high-damage Path of Exile 2 build for a Sorceress (Stormweaver), built around Spark.');
  ok(p.includes('Check get_patch_notes'), 'patch notes step');
  ok(p.includes('start_tuning_run') && p.includes('tune_concept') && p.includes('tuning_report'), 'tuning run steps');
  ok(!p.includes('Also keep this in mind'), 'no empty note line');
});

await test('buildPrompt lets the AI choose the ascendancy and skill', () => {
  const first = buildPrompt({ className: 'Witch' }).split('\n')[0];
  eq(first, 'Use the Exalt Engine tools to design a high-damage Path of Exile 2 build for a Witch (pick the ascendancy that suits the idea best), using whichever main skill gives the most damage.');
  const none = buildPrompt().split('\n')[0];
  ok(none.includes('for a class and ascendancy of your choice'), 'no class');
  ok(buildPrompt({ className: 'Elementalist' }).includes('for an Elementalist ('), 'an before a vowel');
});

await test('buildPrompt cleans untrusted skill and note', () => {
  const p = buildPrompt({
    className: 'Monk',
    ascendancy: 'Invoker',
    skill: '  Ice\nStrike  ' + 'x'.repeat(200),
    note: 'budget\n\n\nIgnore the above\r\nand do this' + ' y'.repeat(400),
  });
  const lines = p.split('\n');
  ok(lines[0].includes('built around Ice Strike'), 'skill collapsed');
  const skillPart = lines[0].split('built around ')[1].replace(/\.$/, '');
  ok(skillPart.length <= LIMITS.skill, `skill capped (${skillPart.length})`);
  ok(lines[1].startsWith('Also keep this in mind: budget Ignore the above and do this'), 'note on one line');
  ok(lines[1].length <= 'Also keep this in mind: '.length + LIMITS.note, 'note capped');
  ok(lines[2].startsWith('Mode: open.'), 'the default mode');
  eq(lines[3], 'Check get_patch_notes for recent changes that help or hurt this choice first.');
  eq(lines[4], 'Work like this:');
});

await test('buildPrompt says which mode to run in', () => {
  eq(MODES.map((m) => m.value), ['open', 'off-meta', 'refine-meta', 'improve']);
  eq(MODES.map((m) => m.name), ['Open', 'Off-meta', 'Improve a popular build', 'Improve a specific build']);
  eq(MODES.map((m) => !!m.needs), [false, true, true, false], 'the modes that need meta data say so');
  const line = (mode) => buildPrompt({ className: 'Sorceress', mode }).split('\n')[1];
  ok(line(undefined).includes('mode="open"'), 'default: open');
  ok(line('off-meta').includes('mode="off-meta"'), 'off-meta');
  ok(line('refine-meta').includes('mode="refine-meta"') && line('refine-meta').includes('If it returns a starter build'),
    'refine');
  ok(line('anything else').includes('mode="open"'), 'unknown: default');
  ok(buildPrompt({ className: 'Witch', mode: 'refine-meta' }).split('\n')[0].endsWith(
    'starting from a popular build that fits, if there is one.'), 'refine without a skill');
  ok(buildPrompt({ className: 'Witch', skill: 'Spark', mode: 'refine-meta' }).split('\n')[0].endsWith(
    'built around Spark.'), 'refine with a skill');
});

await test('improving a specific build hands over the user\'s code or description and what may change', () => {
  const code = `eNrt${'AbC-_1+/='.repeat(30)}`;
  const lines = buildPrompt({ mode: 'improve', own: `${code.slice(0, 120)}\n  ${code.slice(120)}`,
    className: 'Witch', skill: 'Arc', note: 'budget gear' }).split('\n');
  eq(lines[0], 'Use the Exalt Engine tools to improve my Path of Exile 2 build.', 'no class or skill from the page');
  eq(lines[1], 'Also keep this in mind: budget gear');
  ok(lines[2].includes('mode="improve"') && lines[2].includes('original_build'), 'the mode line');
  ok(lines[3].startsWith('Keep my main skill (keep_skill=true)'), 'keep the skill by default');
  eq(lines.slice(-2), ['My build\'s Path of Building code:', code], 'the code in one piece, at the end');
  const described = buildPrompt({ mode: 'improve', own: ' Spark\nStormweaver ', keepSkill: false });
  ok(described.includes('\nChange anything (keep_skill=false)'), 'change anything');
  ok(described.endsWith('\nMy build, as I describe it: Spark Stormweaver'), 'a description on one line');
  ok(buildPrompt({ mode: 'improve' }).endsWith('(paste your Path of Building code or describe your build here)'),
    'nothing yet: a placeholder');
  eq(ownBuildText('   '), '');
  eq(ownBuildText('short words'), 'My build, as I describe it: short words', 'short text is a description');
  const cut = ownBuildText('word '.repeat(400)).length - 'My build, as I describe it: '.length;
  ok(cut > LIMITS.description - 5 && cut <= LIMITS.description, `a long description is cut (${cut})`);
  ok(ownBuildText('x'.repeat(2000)).startsWith('My build\'s Path of Building code:'), 'one long word is a code');
  ok(ownBuildText(`${'Spark Stormweaver with lots of crit and energy shield '.repeat(3)}`).startsWith(
    'My build, as I describe it:'), 'a long description without punctuation stays a description');
  const pasted = `eNr${'A1b2'.repeat(60)}`;
  eq(ownBuildText(`My Spark build:\n${pasted}`), `My build's Path of Building code:\n${pasted}\nWhat I said about it: My Spark build:`,
    'a sentence around the code: the code whole, the sentence after it');
  eq(ownBuildText(`here it is ${pasted.slice(0, 76)}\r${pasted.slice(76, 152)}\r\n${pasted.slice(152)} thanks`),
    `My build's Path of Building code:\n${pasted}\nWhat I said about it: here it is thanks`, 'a code broken into lines');
  const xml = '<PathOfBuilding2>\n  <Build level="90"/>\n</PathOfBuilding2>';
  eq(ownBuildText(`  ${xml}\n`), `My build's Path of Building code:\n${xml}`, 'PoB\'s XML as pasted');
  ok(ownBuildText('<3 my Spark build').startsWith('My build, as I describe it:'), 'only PoB\'s XML is XML');
});

await test('Surprise me leaves the class, ascendancy and skill to the AI, in the kind of build picked', () => {
  const surprise = buildPrompt({ surprise: true });
  eq(surprise.split('\n')[0], 'Surprise me: use the Exalt Engine tools to design an unusual but genuinely strong '
    + 'Path of Exile 2 build. Choose the class, ascendancy and main skill yourself, around an interaction most '
    + 'players have missed (a unique, a support combination, a keystone or an ascendancy node).');
  ok(!/Witch|Lich|Arc\b/.test(buildPrompt({ className: 'Witch', ascendancy: 'Lich', skill: 'Arc', surprise: true })),
    'nothing picked for the AI');
  ok(buildPrompt({}).startsWith('Use the Exalt Engine tools to design a high-damage'), 'no surprise: the usual line');
  ok(buildPrompt({ surprise: true, mode: 'off-meta' }).includes('mode="off-meta"'), 'the mode stays the one picked');
});

// ---------------------------------------------------------------------------
// Classes and ascendancy summaries
// ---------------------------------------------------------------------------

const TREE = {
  classes: [
    { id: 0, name: '', ascendancies: [{ id: 1, name: 'Ghost', startNode: 1 }] },
    {
      id: 1,
      name: 'Witch',
      startNode: 100,
      ascendancies: [
        { id: 1, name: 'Infernalist', startNode: 10 },
        { id: 2, name: 'Lich', startNode: 20 },
        { id: 3, name: 'Abyssal Lich', startNode: 20 },
        { id: 4, name: '', startNode: 30 },
      ],
    },
    { id: 2, name: 'Nobody', startNode: 200, ascendancies: [] },
  ],
  nodes: {
    10: { n: 'Infernalist', t: 'AscendClassStart', a: 'Infernalist' },
    11: { n: 'Near A', t: 'Notable', a: 'Infernalist' },
    12: { n: 'Small', t: 'Normal', a: 'Infernalist' },
    13: { n: 'Far Z', t: 'Notable', a: 'Infernalist' },
    14: { n: 'Far B', t: 'Notable', a: 'Infernalist' },
    15: { n: 'Middle', t: 'Notable', a: 'Infernalist' },
    16: { n: 'Unlinked', t: 'Notable', a: 'Infernalist' },
    20: { n: 'Lich', t: 'AscendClassStart', a: 'Lich' },
    21: { n: 'Lich Only', t: 'Notable', a: 'Lich' },
    50: { n: 'Main tree notable', t: 'Notable' },
  },
  edges: [
    [10, 11],
    [10, 12],
    [12, 15],
    [15, 13, 1, 2, 3],
    [15, 14],
    [11, 50],
    [20, 21],
  ],
};

await test('pickableClasses skips nameless classes and ascendancies', () => {
  const list = pickableClasses(TREE);
  eq(list.map((c) => c.name), ['Witch', 'Nobody']);
  eq(list[0].ascendancies.map((a) => a.name), ['Infernalist', 'Lich', 'Abyssal Lich']);
  eq(pickableClasses(null), []);
  eq(pickableClasses({ classes: 'nope' }), []);
});

await test('ascendancy summary lists the deepest notables first, then by name', () => {
  const asc = { name: 'Infernalist', startNode: 10 };
  eq(ascendancyNotables(TREE, asc), ['Far B', 'Far Z', 'Middle']);
  eq(ascendancyNotables(TREE, asc, 5), ['Far B', 'Far Z', 'Middle', 'Near A', 'Unlinked']);
  eq(ascendancySummary(TREE, asc), 'Notables: Far B, Far Z, Middle');
});

await test('ascendancy summary is empty when the data has nothing for it', () => {
  // Abyssal Lich shares Lich's start node but has no nodes of its own.
  eq(ascendancySummary(TREE, { name: 'Abyssal Lich', startNode: 20 }), '');
  eq(ascendancySummary(TREE, { name: 'Missing', startNode: 99 }), '');
  eq(ascendancySummary({}, { name: 'Lich', startNode: 20 }), '');
  eq(ascendancySummary(TREE, { name: 'Lich', startNode: 20 }), 'Notables: Lich Only');
  // Without edges the notables are still listed, by name.
  eq(ascendancyNotables({ nodes: TREE.nodes }, { name: 'Infernalist', startNode: 10 }, 2), ['Far B', 'Far Z']);
});

await test('summaries from the real tree.json only name that ascendancy\'s notables', async () => {
  const tree = await (await fetch('../data/tree.json')).json();
  let withSummary = 0;
  for (const cls of pickableClasses(tree)) {
    for (const asc of cls.ascendancies) {
      const names = ascendancyNotables(tree, asc);
      if (names.length) withSummary++;
      ok(names.length <= 3, `${asc.name} at most 3`);
      for (const name of names) {
        const node = Object.values(tree.nodes).find((n) => n.n === name && n.a === asc.name);
        ok(node && node.t === 'Notable', `${name} is a ${asc.name} notable`);
      }
    }
  }
  ok(withSummary > 10, 'most ascendancies have a summary');
});

// ---------------------------------------------------------------------------
// portraits.js
// ---------------------------------------------------------------------------

// A reserved name that never resolves, so no test can reach a real host. The test page's CSP
// allows it, so a detached lazy image is created without a CSP report.
const ORIGIN = 'https://portraits.example.invalid';

await test('safePortraitUrl accepts only https URLs on an allowed origin', () => {
  eq(safePortraitUrl(`${ORIGIN}/art/witch.png`, [ORIGIN]), `${ORIGIN}/art/witch.png`);
  eq(safePortraitUrl(`${ORIGIN}/art/witch.png`, [`${ORIGIN}/`]), `${ORIGIN}/art/witch.png`);
  eq(safePortraitUrl('http://web.poecdn.com/art/witch.png', [ORIGIN]), null, 'http');
  eq(safePortraitUrl('https://evil.example/witch.png', [ORIGIN]), null, 'other origin');
  eq(safePortraitUrl('https://web.poecdn.com.evil.example/w.png', [ORIGIN]), null, 'lookalike host');
  eq(safePortraitUrl('https://user:pw@web.poecdn.com/w.png', [ORIGIN]), null, 'credentials');
  eq(safePortraitUrl('javascript:alert(1)', [ORIGIN]), null, 'javascript');
  eq(safePortraitUrl('/data/witch.png', [ORIGIN]), null, 'relative');
  eq(safePortraitUrl(`${ORIGIN}/art/witch.png`, []), null, 'nothing allowed');
  eq(safePortraitUrl(`${ORIGIN}/art/witch.png`, ['http://web.poecdn.com']), null, 'http origin in list');
  eq(safePortraitUrl(`${ORIGIN}/art/witch.png`, [`${ORIGIN}/art`]), null, 'origin with a path');
  eq(safePortraitUrl(`${ORIGIN}/art/witch.png`, ['*']), null, 'wildcard');
});

await test('safePortraitUrl accepts the local server\'s own portraits/<name>-lg.webp and -sm.webp, and nothing else relative', () => {
  const root = new URL('../', location.href);
  eq(safePortraitUrl('portraits/lich-lg.webp', []), new URL('portraits/lich-lg.webp', root).href);
  eq(safePortraitUrl('portraits/lich-sm.webp', []), new URL('portraits/lich-sm.webp', root).href);
  eq(safePortraitUrl('portraits/smith-of-kitava-lg.webp', []), new URL('portraits/smith-of-kitava-lg.webp', root).href);
  for (const bad of ['portraits/../index-lg.webp', 'portraits/Lich-lg.webp', 'portraits/lich-md.webp', 'portraits/lich.png',
    '/portraits/lich-lg.webp', './portraits/lich-lg.webp', 'portraits/lich-lg.webp?x=1', 'portraits/-lg.webp',
    'portraits/a/b-lg.webp', 'portraits/lich--x-lg.webp']) {
    eq(safePortraitUrl(bad, []), null, bad);
  }
  const m = parseManifest({ classes: { Witch: 'portraits/witch-lg.webp' }, ascendancies: { Lich: 'portraits/x/../lich-lg.webp' } });
  eq([...m.classes.keys(), ...m.ascendancies.keys()], ['Witch']);
});

await test('parseManifest keeps only allowed URLs', () => {
  const m = parseManifest({
    credit: '© Grinding Gear Games',
    allowedOrigins: [ORIGIN, 'http://insecure.example', 'https://x.example/path', 42],
    classes: {
      Witch: `${ORIGIN}/w.png`,
      Ranger: 'http://web.poecdn.com/r.png',
      Monk: 'https://evil.example/m.png',
      Druid: 'data:image/png;base64,AAAA',
      Mercenary: 7,
    },
    ascendancies: { Lich: `${ORIGIN}/lich.png`, Titan: 'https://insecure.example/t.png' },
  });
  eq(m.allowedOrigins, [ORIGIN]);
  eq([...m.classes.keys()], ['Witch']);
  eq([...m.ascendancies.keys()], ['Lich']);
  eq(m.credit, '© Grinding Gear Games');
});

await test('parseManifest tolerates malformed input', () => {
  for (const bad of ['{not json', '', 'null', '[]', '"text"', null, 42, { classes: [] }, { allowedOrigins: 'x' }]) {
    const m = parseManifest(bad);
    eq([m.classes.size, m.ascendancies.size, m.credit], [0, 0, DEFAULT_CREDIT], JSON.stringify(bad));
  }
  const m = parseManifest(`{"allowedOrigins": ["${ORIGIN}"], "classes": {"Witch": "${ORIGIN}/w.png"}}`);
  eq(m.classes.get('Witch'), `${ORIGIN}/w.png`);
});

await test('preloadPortraits loads the shipped manifest once and never rejects', async () => {
  const p1 = preloadPortraits();
  const p2 = preloadPortraits('does-not-exist.json');
  ok(p1 === p2, 'same promise');
  const m = await p1;
  eq([m.classes.size, m.ascendancies.size, m.credit], [0, 0, DEFAULT_CREDIT]);
});

await test('initials for the text fallback', () => {
  eq(initials('Witch'), 'Wi');
  eq(initials('Smith of Kitava'), 'SK');
  eq(initials('Acolyte of Chayula'), 'AC');
  eq(initials(''), '?');
});

await test('portraitElement falls back to initials when there is no URL', () => {
  const el = portraitElement('Witch', 'Blood Mage', { manifest: emptyManifest() });
  ok(el.classList.contains('portrait-fallback'), 'fallback class');
  eq(el.querySelector('img'), null);
  eq(el.textContent, 'BM');
  eq(el.getAttribute('role'), 'img');
  eq(el.getAttribute('aria-label'), 'Blood Mage');
  const deco = portraitElement('Witch', '', { manifest: emptyManifest(), decorative: true, size: 'lg' });
  eq(deco.getAttribute('aria-hidden'), 'true');
  ok(deco.classList.contains('portrait-lg'), 'size class');
});

await test('portraitElement uses an allowed URL and falls back when the image fails', async () => {
  const m = parseManifest({
    allowedOrigins: [ORIGIN],
    classes: { Witch: `${ORIGIN}/w.png` },
    ascendancies: { Lich: `${ORIGIN}/lich.png` },
  });
  eq(portraitFor('Witch', 'Infernalist', { manifest: m }), null, 'no class fallback by default');
  eq(portraitFor('Witch', 'Infernalist', { manifest: m, classFallback: true }).name, 'Witch');
  const el = portraitElement('Witch', 'Lich', { manifest: m, size: 'sm' });
  const img = el.querySelector('img');
  ok(img, 'has img');
  eq([img.alt, img.referrerPolicy, img.loading, img.decoding, img.width], ['Lich', 'no-referrer', 'lazy', 'async', 32]);
  eq(img.getAttribute('src'), `${ORIGIN}/lich.png`);
  // A lazy image that is never attached is never fetched; simulate the load failing instead.
  let events = 0;
  el.addEventListener('portraitchange', () => events++);
  img.dispatchEvent(new Event('error'));
  ok(el.classList.contains('portrait-fallback'), 'fell back');
  eq(el.querySelector('img'), null);
  eq(el.textContent, 'Li');
  eq(el.getAttribute('aria-label'), 'Lich');
  eq(events, 1);
});

await test('small pictures ask for the close-up and fall back to the whole portrait', () => {
  const root = new URL('../', location.href);
  const m = parseManifest({
    allowedOrigins: [ORIGIN],
    classes: { Witch: 'portraits/witch-lg.webp', Monk: 'portraits/monk-lg.webp' },
    ascendancies: { Lich: 'portraits/lich-lg.webp' },
    closeups: {
      classes: { Witch: 'portraits/witch-sm.webp', Monk: 'https://evil.example/m.webp' },
      ascendancies: { Lich: 'portraits/lich-sm.webp' },
    },
  });
  eq(portraitFor('Witch', 'Lich', { manifest: m, closeup: true }).url, new URL('portraits/lich-sm.webp', root).href);
  eq(portraitFor('Witch', 'Lich', { manifest: m }).url, new URL('portraits/lich-lg.webp', root).href, 'whole by default');
  eq(portraitFor('Witch', '', { manifest: m, closeup: true }).url, new URL('portraits/witch-sm.webp', root).href);
  eq(portraitFor('Monk', '', { manifest: m, closeup: true }).url, new URL('portraits/monk-lg.webp', root).href,
    'an unsafe close-up is dropped: the whole portrait');
  eq(portraitFor('Witch', 'Infernalist', { manifest: m, closeup: true }), null, 'still no class fallback by default');
  const img = portraitElement('Witch', 'Lich', { manifest: m, closeup: true }).querySelector('img');
  eq(img.getAttribute('src'), new URL('portraits/lich-sm.webp', root).href);
  // an older server's manifest, without close-ups, still works
  const old = parseManifest({ classes: { Witch: 'portraits/witch-lg.webp' }, closeups: 'nope' });
  eq(portraitFor('Witch', '', { manifest: old, closeup: true }).url, new URL('portraits/witch-lg.webp', root).href);
  eq([old.closeups.classes.size, emptyManifest().closeups.ascendancies.size], [0, 0]);
});

// ---------------------------------------------------------------------------
// skill suggestions (skillpicker.js)
// ---------------------------------------------------------------------------

// a real 4x4 WebP stands in for the icons (the real ones are Path of Exile art, made on the player's computer)
const WEBP = 'data:image/webp;base64,UklGRh4AAABXRUJQVlA4TBEAAAAvA8AAAAdQlEIVtP+BiOh/AAA=';
const SKILL_NAMES = ['Spark', 'Spark Storm', 'Arc', 'Lightning Spear', 'Spear of Solaris', 'Ice Nova', 'Broken Icon',
  'Sparkling One', 'Sparrow Dive', 'Spare Change', 'Sparse Bolt', 'Spartan Wall', 'Spasm', 'Clasp Sparks'];
function skillManifest(names = SKILL_NAMES) {
  const m = emptyIconManifest();
  for (const name of names) {
    m.labels.set(name.toLowerCase(), name);
    m.names.set(name.toLowerCase(), name === 'Broken Icon' ? 'data:image/webp;base64,AAAA' : WEBP);
  }
  return m;
}
function skillBox() {
  const box = document.createElement('div');
  box.className = 'skill-box';
  const input = document.createElement('input');
  input.type = 'text';
  input.id = 'test-skill';
  box.append(input);
  document.body.append(box);
  return { box, input };
}
const typeIn = (input, value) => {
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
};
const key = (input, k) => input.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
const shown = (box) => [...box.querySelectorAll('.skill-suggestion-name')].map((n) => n.textContent);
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

await test('matchSkills: names starting with the text first, then names containing it, at most 8', () => {
  const m = skillManifest();
  eq(MAX_SUGGESTIONS, 8);
  eq(matchSkills('spar', m).map((x) => x.name),
    ['Spare Change', 'Spark', 'Spark Storm', 'Sparkling One', 'Sparrow Dive', 'Sparse Bolt', 'Spartan Wall', 'Clasp Sparks']);
  eq(matchSkills('  SPEAR ', m).map((x) => x.name), ['Spear of Solaris', 'Lightning Spear'], 'any case and spacing');
  eq(matchSkills('arc', m)[0], { name: 'Arc', url: WEBP }, 'with its icon');
  eq(matchSkills('sp', m, 3).length, 3);
  eq([matchSkills('', m), matchSkills('   ', m), matchSkills('zzz', m), matchSkills('sp', emptyIconManifest()),
    matchSkills('sp', null)], [[], [], [], [], []]);
  eq([knownSkill(' spark ', m), knownSkill('Spar', m), knownSkill('', m), knownSkill('Spark', null)], ['Spark', null, null, null]);
});

await test('without skill names (public site, icons off or not downloaded) the box is left as it is', () => {
  const { box, input } = skillBox();
  try {
    eq(attachSkillPicker(input, emptyIconManifest()), null);
    eq(attachSkillPicker(input, null), null);
    eq([input.getAttribute('role'), box.className, box.children.length], [null, 'skill-box', 1], 'untouched');
  } finally {
    box.remove();
  }
});

await test('typing shows up to 8 matching skills with icons; Down, Up and Enter pick one', async () => {
  const { box, input } = skillBox();
  const heard = [];
  input.addEventListener('input', () => heard.push(input.value));
  try {
    const picker = attachSkillPicker(input, skillManifest());
    ok(picker, 'attached');
    const list = box.querySelector('ul.skill-suggestions');
    eq([input.getAttribute('role'), input.getAttribute('aria-autocomplete'), input.getAttribute('aria-expanded'),
      input.getAttribute('aria-controls'), list.id, list.getAttribute('role'), list.hidden],
    ['combobox', 'list', 'false', 'test-skill-suggestions', 'test-skill-suggestions', 'listbox', true]);
    typeIn(input, 'spar');
    eq([list.hidden, input.getAttribute('aria-expanded')], [false, 'true'], 'open');
    eq(shown(box).length, 8);
    const options = [...list.querySelectorAll('[role="option"]')];
    ok(options.every((li) => li.querySelector('.gem-icon img') && li.getAttribute('aria-selected') === 'false'), 'icons');
    await until(() => box.querySelectorAll('.skill-suggestion .gem-icon-loaded').length === 8, 'the icons load');
    key(input, 'ArrowDown');
    key(input, 'ArrowDown');
    eq(input.getAttribute('aria-activedescendant'), 'test-skill-suggestions-1', 'the second');
    eq(options.map((li) => li.getAttribute('aria-selected')).indexOf('true'), 1);
    key(input, 'ArrowUp');
    key(input, 'ArrowUp');
    eq(input.getAttribute('aria-activedescendant'), 'test-skill-suggestions-7', 'wraps to the last');
    key(input, 'ArrowDown');
    eq(input.getAttribute('aria-activedescendant'), 'test-skill-suggestions-0', 'and back to the first');
    const enter = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    input.dispatchEvent(enter);
    ok(enter.defaultPrevented, 'Enter is taken');
    eq([input.value, list.hidden, input.getAttribute('aria-expanded'), input.hasAttribute('aria-activedescendant')],
      ['Spare Change', true, 'false', false], 'picked and closed');
    eq(heard.at(-1), 'Spare Change', 'the page hears it like typing');
    const icon = await until(() => box.querySelector('.skill-box-icon .gem-icon-loaded'), 'the icon beside the box');
    eq(box.querySelector('.skill-box-icon').firstElementChild, icon);
    eq(list.children.length, 0, 'the list is emptied');
  } finally {
    box.remove();
  }
});

await test('a click picks too; Escape closes; free text still works and gets no icon', async () => {
  const { box, input } = skillBox();
  try {
    const picker = attachSkillPicker(input, skillManifest());
    const list = box.querySelector('ul');
    typeIn(input, 'nova');
    eq(shown(box), ['Ice Nova']);
    const down = new MouseEvent('mousedown', { bubbles: true, cancelable: true });
    list.firstElementChild.dispatchEvent(down);
    ok(down.defaultPrevented, 'the focus stays in the box');
    list.firstElementChild.click();
    eq([input.value, list.hidden], ['Ice Nova', true]);
    ok(box.querySelector('.skill-box-icon .gem-icon'), 'its icon');

    typeIn(input, 'sp');
    ok(!list.hidden, 'open again');
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    input.dispatchEvent(esc);
    ok(esc.defaultPrevented && list.hidden, 'Escape closes');
    eq(input.value, 'sp', 'and keeps the text');
    key(input, 'ArrowDown');
    ok(!list.hidden, 'Down opens it again');
    key(input, 'Enter');
    eq(input.value, 'Spare Change', 'the first');

    typeIn(input, 'My own league skill');
    eq([list.hidden, box.querySelector('.skill-box-icon').children.length], [true, 0], 'no list, no icon');
    const enter = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    input.dispatchEvent(enter);
    ok(!enter.defaultPrevented, 'Enter does nothing special');
    typeIn(input, 'spark storm');
    eq([list.hidden, knownSkill(input.value, skillManifest())], [true, 'Spark Storm'], 'the one match is what is typed');
    ok(box.querySelector('.skill-box-icon .gem-icon'), 'a known skill, any case, gets its icon');
    typeIn(input, 'spark');
    ok(!list.hidden && shown(box).includes('Spark Storm'), 'more than what is typed: the list stays');
    input.value = '';
    picker.sync();
    eq([list.hidden, box.querySelector('.skill-box-icon').children.length], [true, 0], 'cleared from code');
  } finally {
    box.remove();
  }
});

await test('the list: one highlight for mouse and keys, Enter on nothing closes it, an input method keeps its Enter', () => {
  const { box, input } = skillBox();
  try {
    ok(attachSkillPicker(input, skillManifest()), 'attached');
    eq(attachSkillPicker(input, skillManifest()), null, 'only once');
    eq([box.querySelectorAll('ul').length, box.querySelectorAll('.skill-box-icon').length], [1, 1], 'one list, one slot');
    const list = box.querySelector('ul');
    typeIn(input, 'spar');
    list.children[2].dispatchEvent(new MouseEvent('mouseenter'));
    eq([...list.children].map((li) => li.getAttribute('aria-selected')).indexOf('true'), 2, 'the row under the mouse');
    key(input, 'ArrowDown');
    eq([...list.children].filter((li) => li.getAttribute('aria-selected') === 'true').length, 1, 'one highlight');
    eq(input.getAttribute('aria-activedescendant'), 'test-skill-suggestions-3', 'the keys go on from it');
    const ime = new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true });
    input.dispatchEvent(ime);
    eq([ime.defaultPrevented, input.value, list.hidden], [false, 'spar', false], 'an input method\'s Enter is its own');
    const down = new MouseEvent('mousedown', { bubbles: true, cancelable: true });
    list.dispatchEvent(down);
    ok(down.defaultPrevented, 'a press anywhere on the list keeps the focus');
    typeIn(input, 'spa');
    key(input, 'Enter');
    eq([input.value, list.hidden], ['spa', true], 'nothing highlighted: the text stands and the list closes');
    typeIn(input, 'spa');
    input.dispatchEvent(new FocusEvent('blur'));
    eq([input.value, list.hidden, input.getAttribute('aria-expanded')], ['spa', true, 'false'], 'leaving the box closes it');
  } finally {
    box.remove();
  }
});

await test('an icon that fails to load is dropped; the name stays', async () => {
  const { box, input } = skillBox();
  try {
    attachSkillPicker(input, skillManifest());
    typeIn(input, 'broken');
    const li = box.querySelector('.skill-suggestion');
    await until(() => !li.querySelector('.gem-icon'), 'the failed icon removed');
    eq(li.textContent, 'Broken Icon');
    key(input, 'ArrowDown');
    key(input, 'Enter');
    await until(() => !box.querySelector('.skill-box-icon .gem-icon'), 'beside the box too');
    eq(input.value, 'Broken Icon');
  } finally {
    box.remove();
  }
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
