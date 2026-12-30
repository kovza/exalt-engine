// In-browser tests for the in-chat build card (src/exalt_engine/build_card.html). This page plays the AI app
// (the MCP Apps host): it loads the card in a frame, answers its JSON-RPC messages and sends it tool results.
// Open viewer/tests/card.html from a local server started at the repository root. Sets document.title to
// "PASS" or "FAIL" so headless runs can check the outcome.

const CARD_URL = '../../src/exalt_engine/build_card.html';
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
// a concept row's name or status: its own text, without the status line or the Winner badge
const nameOf = (n) => [...n.childNodes].filter((x) => x.nodeType === 3).map((x) => x.textContent).join('').trim();

async function until(fn, label, timeout = 3000) {
  const end = Date.now() + timeout;
  for (;;) {
    const v = fn();
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${label}`);
    await sleep(10);
  }
}

// ---------------------------------------------------------------------------
// A tiny MCP Apps host
// ---------------------------------------------------------------------------

/** Load the card; `answers` maps a request method (or "tools/call:<name>") to a result or a function. */
async function mount(answers = {}, hostContext = { theme: 'light' }, { opaque = false } = {}) {
  answers = { 'tools/call:card_build_links': linksAnswer, ...answers };
  const frame = document.createElement('iframe');
  // Real AI apps load the card from another origin; `opaque` does the same (the page can't look inside).
  frame.setAttribute('sandbox', opaque ? 'allow-scripts' : 'allow-scripts allow-same-origin');
  frame.style.width = '560px';
  frame.style.height = '700px';
  const messages = [];
  const host = { frame, messages, win: null, doc: null };
  function onMessage(event) {
    if (event.source !== frame.contentWindow) return;
    const msg = event.data;
    messages.push(msg);
    if (msg.id === undefined || !msg.method) return;
    let answer;
    if (msg.method === 'ui/initialize') {
      answer = { protocolVersion: '2026-01-26', hostInfo: { name: 'test-host', version: '1' }, hostCapabilities: {}, hostContext };
    } else {
      const key = msg.method === 'tools/call' ? `tools/call:${msg.params.name}` : msg.method;
      answer = key in answers ? answers[key] : {};
    }
    const reply = (value) => {
      const out = value && value.__error ? { jsonrpc: '2.0', id: msg.id, error: { code: -1, message: value.__error } }
        : { jsonrpc: '2.0', id: msg.id, result: value };
      frame.contentWindow.postMessage(out, '*');
    };
    if (typeof answer === 'function') Promise.resolve(answer(msg.params)).then(reply);
    else reply(answer);
  }
  window.addEventListener('message', onMessage);
  host.close = () => {
    window.removeEventListener('message', onMessage);
    frame.remove();
  };
  host.send = (method, params) => frame.contentWindow.postMessage({ jsonrpc: '2.0', method, params }, '*');
  host.request = (id, method, params) => frame.contentWindow.postMessage({ jsonrpc: '2.0', id, method, params }, '*');
  host.sendResult = (data) => host.send('ui/notifications/tool-result', {
    content: [{ type: 'text', text: JSON.stringify(data) }],
  });
  host.find = (method) => messages.filter((m) => m.method === method);
  host.calls = (name) => messages.filter((m) => m.method === 'tools/call' && m.params.name === name);
  host.$ = (id) => host.doc.getElementById(id);
  host.visible = (id) => !host.$(id).classList.contains('hidden');
  document.getElementById('frames').append(frame);
  frame.src = CARD_URL;
  await until(() => host.find('ui/notifications/initialized').length, 'the initialized notification');
  host.win = frame.contentWindow;
  host.doc = opaque ? null : frame.contentDocument;
  return host;
}

// ---------------------------------------------------------------------------
// Fixtures shaped like the server's tool results
// ---------------------------------------------------------------------------

const BUILD = {
  name: 'Storm Spark', class: 'Sorceress', ascendancy: 'Stormweaver', level: 90,
  main_skill: { name: 'Spark', supports: ['Lightning Penetration', { name: 'Overcharge', level: 3 }] },
};
const SKILLS = { boss: 'Spark', clear: null };

function report(overrides = {}) {
  return {
    run_id: 'run-1', phase: 'finished', goal: {}, request: {}, calls_used: 11, rounds_left: 0,
    result: {
      concept_id: 'c2', concept: 'Storm Spark', idea: 'x', skills: SKILLS, round: 3, score: 41000,
      stats: { combined_dps: 41234.5, life: 2100, energy_shield: 3800, effective_hp: 9000,
        fire_res: 75, cold_res: 40, lightning_res: 75, chaos_res: -20 },
      build: BUILD, build_id: 'b0000000000a1',
      conditions_flagged: [], conditions_enabled: [], warnings: [],
      mode: 'off-meta', meta: { label: 'off-meta' }, untested_in_play: 'Nobody plays this yet.',
      verify: ['it relies on a configuration condition the server flagged'],
      ...overrides,
    },
    runners_up: [],
    concepts: [
      { concept_id: 'c1', name: 'Frost Wall', status: 'dropped', reason: 'under half', best_so_far: 9000 },
      { concept_id: 'c2', name: 'Storm Spark', status: 'stopped', reason: 'stop', best_so_far: 41000 },
      { concept_id: 'c3', name: 'Arc Totems', status: 'stopped', reason: 'stop', best_so_far: 30000 },
    ],
  };
}

const SURVIVABLE = {
  from_concept: 'c2', score: 33000, stats: { combined_dps: 33000, life: 3100, fire_res: 75, cold_res: 75, lightning_res: 75 },
  trade: { summary: '-20% DPS, +1,000 life' }, build_id: 'b0000000000a2', build: { ...BUILD, name: 'Storm Spark' },
  constraints_met: true, glass_cannon: { score: 41000, stats: {} },
  chaos_note: 'chaos resistance is -20%, which hurts against chaos damage',
};

const SAVED = {
  id: 'storm-spark-1', build: BUILD, summary: { stats: { combined_dps: 40000, life: 2000 } },
  build_id: 'b0000000000a3', note: 'league starter',
};

const asResult = (data) => ({ content: [{ type: 'text', text: JSON.stringify(data, null, 2) }] });

// What card_build_links returns, by build id: results carry only the id, and the card asks for the code and link.
const LINKS = {
  b0000000000a1: { build_id: 'b0000000000a1', pob_code: 'eNrtCODE', viewer_url: 'http://127.0.0.1:47615/b/b0000000000a1' },
  b0000000000a2: { build_id: 'b0000000000a2', pob_code: 'eNrtSTURDY', viewer_url: 'http://127.0.0.1:47615/b/b0000000000a2' },
  b0000000000a3: { build_id: 'b0000000000a3', pob_code: 'eNrtSAVED', viewer_url: 'https://kovza.github.io/exalt-engine/#build=ghi' },
};
function linksAnswer(params) {
  const found = LINKS[params.arguments.build_id];
  return found ? asResult(found) : { isError: true, content: [{ type: 'text', text: 'no build with that id' }] };
}

// What the server's tools really return (tests/test_build_card.py keeps these in step with the server).
async function fixture(name) {
  const res = await fetch(`fixtures/card-${name}.json`);
  if (!res.ok) throw new Error(`fixture ${name}: ${res.status}`);
  return res.json();
}
const REAL = {
  report: await fixture('report'),
  survivable: await fixture('survivable'),
  save: await fixture('save'),
  saved: await fixture('saved'),
  links: await fixture('links'),
};
LINKS[REAL.links.build_id] = REAL.links;

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

await test('handshake: ui/initialize with the protocol version, then initialized', async () => {
  const h = await mount();
  try {
    const init = h.find('ui/initialize')[0];
    eq(init.params.protocolVersion, '2026-01-26', 'protocol');
    ok(init.params.appInfo && init.params.appInfo.name, 'app info');
    ok(h.messages.indexOf(init) < h.messages.indexOf(h.find('ui/notifications/initialized')[0]), 'order');
    ok(h.$('status').textContent.includes('Waiting'), 'waiting text');
  } finally {
    h.close();
  }
});

await test('applies the host theme and style variables, ignoring bad names', async () => {
  const h = await mount({}, {
    theme: 'dark', locale: 'de-DE',
    styles: { variables: { '--color-text-primary': 'rgb(1, 2, 3)', 'color': 'red', '--x;y': 'z' } },
  });
  try {
    eq(h.doc.documentElement.dataset.theme, 'dark', 'theme');
    eq(h.doc.documentElement.style.colorScheme, 'dark', 'color scheme follows the host, not the computer');
    eq(h.doc.documentElement.style.getPropertyValue('--color-text-primary'), 'rgb(1, 2, 3)', 'variable');
    eq(h.doc.documentElement.style.getPropertyValue('color'), '', 'non-variable ignored');
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    ok(h.$('stats').textContent.includes('41.235'), `German number format in ${h.$('stats').textContent}`);
    h.send('ui/notifications/host-context-changed', { theme: 'light' });
    await until(() => h.doc.documentElement.dataset.theme === 'light', 'the theme change');
  } finally {
    h.close();
  }
});

await test('renders a tuning report: title, class, skills, stats, resistances, labels, notes, concepts', async () => {
  const h = await mount();
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, 'Storm Spark', 'title');
    eq(h.$('sub').textContent, 'Sorceress · Stormweaver, level 90', 'sub');
    eq(h.$('badge').textContent, 'St', 'initials of one word');
    eq(h.$('skills').textContent, 'Spark with Lightning Penetration, Overcharge', 'skills');
    ok(h.$('stats').textContent.includes('Boss DPS') && h.$('stats').textContent.includes('41,235'), 'dps');
    ok(h.$('stats').textContent.includes('Energy shield'), 'es');
    const low = [...h.$('res').querySelectorAll('.low')].map((n) => n.textContent);
    eq(low, ['Cold 40%', 'Chaos -20%'], 'low resistances');
    eq([...h.$('tags').children].map((n) => n.textContent), ['Off-meta run', 'Off-meta'], 'tags');
    const notes = [...h.$('notes').children].map((n) => n.textContent);
    ok(notes[0].startsWith('Verify:') && h.$('notes').children[0].classList.contains('note-warn'), 'verify first');
    ok(notes.includes('Untested: Nobody plays this yet.'), 'untested');
    ok(!h.visible('warnings'), 'no warnings: no empty box');
    eq(h.$('notes').getAttribute('aria-label'), 'Notes', 'one labelled panel');
    eq(h.$('notes').children[0].querySelector('.note-label').textContent, 'Verify: ', 'a label column');
    ok(h.visible('concepts-box'), 'concepts shown');
    const bars = [...h.$('concepts').children];
    eq(bars.length, 3, 'bars');
    eq(bars.map((b) => nameOf(b.querySelector('.bar-name'))), ['Storm Spark', 'Arc Totems', 'Frost Wall'],
      'highest score first');
    ok(bars[2].classList.contains('bar-out'), 'dropped is greyed');
    ok(bars[0].classList.contains('bar-answer'), 'the answer is marked');
    eq(bars[0].querySelector('.bar-fill').style.width, '100%', 'the best is full width');
    ok(h.$('concepts-box').textContent.includes('same gear rules'), 'the gear rules every concept shares');
    ok(!h.visible('switch'), 'no switch yet');
    ok(h.visible('sturdy-btn') && h.visible('save-btn'), 'report actions');
  } finally {
    h.close();
  }
});

await test('honest bars: the answer stands out even if collapsed, retries are one row, setup errors have no bar', async () => {
  const h = await mount();
  try {
    // A Duelist test run: the answer (c3) collapsed after two broken rounds; c1 and c2 never worked.
    const data = report({ concept_id: 'c3', tuned: false,
      untuned_note: 'Untuned: none of its 2 tuning rounds gave a better playable build, so this is its first-pass build.',
      assumptions: ['Assumes: Is the enemy Shocked? yes',
        "Path of Building doesn't count part of Worldcutter, so Boss DPS leaves it out: 150% more Damage per additional Stage"],
      not_modelled: [{ gem: 'Herald of Blood', lines: ['Buff grants 26% increased Magnitude of Bleeding you inflict'] }] });
    data.concepts = [
      { concept_id: 'c1', name: 'Worldcutter', status: 'dropped', best_so_far: 0, skills: { boss: 'Worldcutter' },
        outcome: 'setup_error', outcome_text: 'setup error: it never produced a working build', merged_into: 'c3' },
      { concept_id: 'c2', name: 'Frost Wall', status: 'dropped', best_so_far: 0, skills: { boss: 'Frost Wall' },
        outcome: 'setup_error', outcome_text: 'setup error: it never produced a working build' },
      { concept_id: 'c3', name: 'Worldcutter (with sword)', status: 'collapsed', best_so_far: 165787,
        outcome: 'answer', outcome_text: 'the answer, untuned', earlier_failed_attempts: 1 },
      { concept_id: 'c4', name: 'Perforate', status: 'stopped', best_so_far: 151124, outcome: 'tuned', outcome_text: 'tuned' },
      { concept_id: 'c5', name: 'Charged Slash', status: 'dropped', best_so_far: 57238,
        outcome: 'too_weak', outcome_text: 'too weak (35% of the best)' },
    ];
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const bars = [...h.$('concepts').children];
    eq(bars.map((b) => nameOf(b.querySelector('.bar-name'))),
      ['Worldcutter (with sword)', 'Perforate', 'Charged Slash', 'Frost Wall'],
      'the failed Worldcutter is folded into its retry; by score, setup errors last');
    const answer = bars[0];
    ok(answer.classList.contains('bar-answer') && !answer.classList.contains('bar-out'), 'the answer is highlighted, not greyed');
    // the badge says "the answer"; the line keeps the rest
    eq(nameOf(answer.querySelector('.bar-status')).replace(/ \u00b7$/, ''), 'untuned (after 1 failed setup)', 'answer status');
    eq(answer.querySelector('.bar-status').textContent, 'Winner: untuned (after 1 failed setup) \u00b7 Selected', 'read as one line');
    eq(answer.querySelector('.bar-status .bar-badge').textContent, 'Winner', 'the winner, as a badge first on that line');
    eq(answer.querySelector('.bar-fill').style.width, '100%', 'full bar');
    ok(!bars[1].classList.contains('bar-answer') && !bars[1].classList.contains('bar-out'), 'the runner-up is plain');
    ok(bars[3].classList.contains('bar-error') && !bars[3].querySelector('.bar-fill'), 'a setup error has no bar');
    eq(bars[3].querySelector('.bar-value').textContent, '–', 'and no 0');
    eq(bars[2].querySelector('.bar-status').textContent, 'too weak (35% of the best)', 'too weak is not a setup error');
    ok([...h.$('tags').children].some((t) => t.textContent === 'Untuned' && t.classList.contains('tag-untuned')), 'untuned tag');
    ok(h.$('warnings').children[0].textContent.startsWith('Untuned: none of its 2'), 'untuned note first');
    ok(h.$('warnings').compareDocumentPosition(h.$('notes')) & Node.DOCUMENT_POSITION_FOLLOWING, 'warnings above the notes');
    const rows = [...h.$('notes').children];
    const herald = rows.find((n) => n.querySelector('.note-text').firstChild.textContent
      === "Path of Building doesn't count some of Herald of Blood's effects.");
    ok(herald && herald.querySelector('.note-label').textContent === 'PoB: ', 'not modelled, as one plain line');
    const pill = herald.querySelector('button.pill');
    eq(pill.textContent, 'PoB detail', 'with a PoB detail pill');
    eq(pill.getAttribute('aria-label'), 'PoB detail for Herald of Blood', 'named for its gem');
    pill.click();
    eq(herald.querySelector('.pill-detail').textContent, 'Buff grants 26% increased Magnitude of Bleeding you inflict',
      'whose detail has the lines');
    const gap = rows.find((n) => n.textContent.includes("doesn't count some of Worldcutter's effects."));
    ok(gap, "the main skill's gap is a note now");
    ok(!gap.textContent.includes('likely higher'), "no 'likely higher' without the Likely understated tag");
    gap.querySelector('button.pill').click();
    eq(gap.querySelector('.pill-detail').textContent, '150% more Damage per additional Stage', 'its lines in the pill');
    ok(h.visible('assumptions'), 'assumptions shown');
    const items = [...h.$('assumptions').children];
    eq(items.map((n) => n.textContent), ['Is the enemy Shocked? yes'], 'only the assumptions stay there');
    ok(h.$('assumptions').compareDocumentPosition(h.$('stats')) & Node.DOCUMENT_POSITION_PRECEDING, 'under Boss DPS');
    ok(!h.visible('unplayable'), 'playable: no banner');
  } finally {
    h.close();
  }
});

await test('a build that is not playable as built gets a red banner, and Fix it asks the AI', async () => {
  const h = await mount({ 'ui/message': {} });
  try {
    h.sendResult({ ...SAVED, summary: { ...SAVED.summary, playability: { playable: false, problems: [
      { kind: 'passive_points', text: 'the passive tree uses 147 points, but a level 90 character has 114: remove 33' },
      { kind: 'cost', text: 'Worldcutter costs 495 mana per use, but only 449 mana is free to pay it' }] } } });
    await until(() => h.visible('card'), 'the card');
    ok(h.visible('unplayable'), 'banner');
    ok(h.$('unplayable-text').textContent.includes('remove 33; Worldcutter costs 495 mana'), 'what failed');
    h.$('fix-btn').click();
    const msg = await until(() => h.find('ui/message')[0], 'ui/message');
    eq(msg.params.role, 'user', 'role');
    ok(msg.params.content[0].text.startsWith('Make "Storm Spark" playable as built') &&
      msg.params.content[0].text.includes('remove 33'), msg.params.content[0].text);
    await until(() => h.$('action-status').textContent.includes('Asked the AI'), 'the message');
    ok(h.$('fix-btn').disabled, 'asked once');
    h.sendResult(SAVED);
    await until(() => !h.visible('unplayable'), 'no banner for a playable build');
  } finally {
    h.close();
  }
});

await test('the last line says which Exalt Engine made the result', async () => {
  const h = await mount();
  const REST = 'Numbers from Path of Building. Exalt Engine is unofficial and not affiliated with Grinding Gear Games.';
  const foot = () => h.$('version').parentElement.textContent;
  try {
    for (const [i, data] of [report(), SURVIVABLE, SAVED].entries()) {
      h.sendResult({ ...data, exalt_engine_version: `0.1.${i}` });
      await until(() => h.visible('card') && foot() === `Made with Exalt Engine 0.1.${i}. ${REST}`, `version ${i}`);
    }
    for (const v of [undefined, 14, '', 'newest', '<img src=x>', '0.1.4 is broken']) { // from before it was kept, or not a version
      h.sendResult({ ...SAVED, exalt_engine_version: '0.1.4' });
      await until(() => foot() !== REST, 'a version first');
      h.sendResult({ ...SAVED, exalt_engine_version: v });
      await until(() => foot() === REST, `nothing for ${v}`);
    }
  } finally {
    h.close();
  }
});

await test('each view names the Exalt Engine that made it', async () => {
  const h = await mount({ 'tools/call:make_survivable': asResult({ ...SURVIVABLE, exalt_engine_version: '0.1.4' }) });
  const version = () => h.$('version').textContent;
  try {
    for (const [older, line] of [['0.1.3', 'Made with Exalt Engine 0.1.3. '], [undefined, '']]) { // made before an update
      h.sendResult({ ...report(), exalt_engine_version: older });
      await until(() => h.visible('card') && !h.visible('switch') && version() === line, 'the older one');
      h.$('sturdy-btn').click();
      await until(() => h.visible('switch'), 'the survivable version');
      eq(version(), 'Made with Exalt Engine 0.1.4. ', 'made now');
      h.$('show-glass').click();
      eq(version(), line, 'back on the first');
      h.$('show-sturdy').click();
      eq(version(), 'Made with Exalt Engine 0.1.4. ', 'and again');
    }
  } finally {
    h.close();
  }
});

await test('a newer Exalt Engine is said in a banner above the build, as text', async () => {
  const h = await mount();
  try {
    const line = 'Exalt Engine 0.1.4 is out: it brings Path of Building 0.27.0. Restart Exalt Engine to get it: '
      + 'run /mcp and reconnect exalt-engine, or start a new Claude Code session.';
    h.sendResult({ ...SAVED, update: { version: '0.1.4', text: line } });
    await until(() => h.visible('card'), 'the card');
    ok(h.visible('update'), 'banner');
    eq(h.$('update').textContent, line, 'the server\'s line');
    h.sendResult({ ...SAVED, update: { version: '0.1.4', text: '<img src=x onerror=alert(1)>' } });
    await until(() => h.$('update').textContent.startsWith('<img'), 'as text');
    eq(h.$('update').querySelectorAll('img').length, 0, 'no element');
    h.sendResult(SAVED);
    await until(() => !h.visible('update'), 'none without one');
  } finally {
    h.close();
  }
});

await test('Fix it says so when the app refuses the message, and can be tried again', async () => {
  const h = await mount({ 'ui/message': { isError: true } });
  try {
    h.sendResult({ ...SAVED, summary: { ...SAVED.summary, playability: { playable: false, problems: [
      { kind: 'cost', text: 'Worldcutter costs 495 mana per use' }] } } });
    await until(() => h.visible('card'), 'the card');
    h.$('fix-btn').click();
    await until(() => h.$('action-status').textContent.includes('Could not ask the AI'), 'the refusal');
    ok(h.$('action-status').textContent.includes('Ask it in the chat'), 'what to do instead');
    ok(!h.$('fix-btn').disabled, 'can try again');
  } finally {
    h.close();
  }
});

await test('the survivable version keeps what the Boss DPS assumes', async () => {
  const h = await mount({ 'tools/call:make_survivable': asResult(SURVIVABLE) });
  try {
    h.sendResult(report({ assumptions: ['Assumes: Is the enemy Shocked? yes',
      "Path of Building doesn't count part of Spark, so Boss DPS leaves it out: 2 more Projectiles"] }));
    await until(() => h.visible('card'), 'the card');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    ok(h.visible('assumptions'), 'assumptions on the survivable view');
    eq([...h.$('assumptions').children].map((n) => n.textContent), ['Is the enemy Shocked? yes'], 'from the glass cannon');
    const gap = [...h.$('notes').children].find((n) => n.textContent.includes("doesn't count some of Spark's effects."));
    ok(gap, 'and so is its PoB line');
    gap.querySelector('button.pill').click();
    eq(gap.querySelector('.pill-detail').textContent, '2 more Projectiles', 'with its detail');
  } finally {
    h.close();
  }
});

await test('a higher but unverified build is shown beside the answer, not as it', async () => {
  const h = await mount();
  try {
    const data = report({ concept: 'Worldcutter' });
    data.unverified_rivals = [{ concept_id: 'c1', concept: 'Eviscerate', score: 347214, build_id: 'b0000000000a3',
      unverified: "Path of Building doesn't count Eviscerate's Frenzy Charge cost (it scores it as if used nonstop), "
        + 'and this build has no way to gain Frenzy Charges' }];
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, 'Worldcutter', 'the answer is the counted build');
    const note = [...h.$('notes').children].find((n) => n.textContent.startsWith('Higher: Eviscerate'));
    ok(note && note.textContent.includes('Frenzy Charge cost'), 'the rival and why');
  } finally {
    h.close();
  }
});

await test('a build made for several totems says so, on the answer and its survivable version', async () => {
  const note = 'Made for 5 totems: one totem deals 1,500 and it can keep up 5, as your build does. '
    + 'A version for one totem deals 2,000 but can keep up only 1, so with all its totems up this one deals more. '.repeat(3).trim();
  const h = await mount({ 'tools/call:make_survivable': asResult({ ...SURVIVABLE, totem_versions_note: note }) });
  try {
    h.sendResult(report({ totem_versions_note: note }));
    await until(() => h.visible('card'), 'the card');
    ok([...h.$('notes').children].some((n) => n.textContent === `Totems: ${note}`), 'the answer says it, whole');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    ok([...h.$('notes').children].some((n) => n.textContent === `Totems: ${note}`), 'and so does the survivable one');
  } finally {
    h.close();
  }
});

await test('what paying for its mana cost cost is shown, on the answer and its survivable version', async () => {
  const fix = 'The most damaging build found was 452.6 a second short of paying its main skill\'s cost; paying for it '
    + 'cost 19.6% of Boss DPS (5,871 -> 4,720)';
  const h = await mount({ 'tools/call:make_survivable': asResult({ ...SURVIVABLE, sustain_fix: fix }) });
  try {
    h.sendResult(report({ concept: 'Spark', sustain_fix: fix }));
    await until(() => h.visible('card'), 'the card');
    ok([...h.$('notes').children].some((n) => n.textContent === `Mana fix: ${fix}`), 'the answer says what it cost');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    ok([...h.$('notes').children].some((n) => n.textContent === `Mana fix: ${fix}`), 'and so does the survivable one');
  } finally {
    h.close();
  }
});

await test('the rune rule and an import\'s as-imported number are said, on the answer and its survivable version', async () => {
  const rule = 'Runes: common runes at the best tier, filled by the same rule for every concept. Not counted: soul cores, '
    + 'named runes, talismans, idols, corrupted extra sockets. Adding yours in game can push damage higher.';
  const asImported = 'As imported: 9,100 Boss DPS. Under engine rules: 8,400 (tuned, with every socket filled by the rule). Your runes and soul cores were replaced '
    + 'for a fair comparison.';
  const h = await mount({ 'tools/call:make_survivable': asResult({ ...SURVIVABLE, runes_note: rule }) });
  try {
    const data = report({ concept: 'Spark', runes_note: rule, as_imported: asImported });
    data.result.vs_original = { gain: '+12%', original: '8,400', original_note: asImported };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const lines = [...h.$('notes').children].map((n) => n.textContent);
    ok(lines.includes(rule), 'the rune rule');
    ok(lines.includes(asImported), 'the as-imported number');
    ok(lines.includes(`Original: ${asImported}`), 'and the original\'s');
    ok(!lines.some((l) => l.startsWith('Runes: Runes:')), 'not labelled twice');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    ok([...h.$('notes').children].some((n) => n.textContent === rule), 'the survivable one says the rule too');
  } finally {
    h.close();
  }
});

await test('better supports for the user\'s own build are one whole line in the notes', async () => {
  const h = await mount();
  try {
    const swap = 'Some Long Support Name III -> Another Long Support Name III';
    const summary = `A smaller step: change ${Array(5).fill(swap).join('; ')} on its main skill, Spark. ${'Keep any you need. '.repeat(20)}The two don't add up.`;
    const data = report({ concept: 'Spark' });
    data.totem_rivals = [{ concept: 'The re-tuned build', score: 199324, note: 'Shown beside, not first: one of its totems hits harder.' }];
    data.result.own_supports = { summary, details: 'only for the AI' };
    data.result.own_lasting = { summary: 'Your own build can also pay for its mana.', details: 'only for the AI' };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const lines = [...h.$('notes').children].map((n) => n.textContent);
    ok(summary.length > 700 && lines.includes(`Your build: ${summary}`), 'the line, uncut');
    ok(lines.includes('Your build, mana paid for: Your own build can also pay for its mana.'), 'and the one whose mana lasts');
    ok(!lines.some((l) => l.includes('only for the AI')), 'without the details');
    ok(lines.includes('One totem: The re-tuned build (199,324). Shown beside, not first: one of its totems hits harder.'),
      'and a build that hits harder with one totem, with why it is not first');
  } finally {
    h.close();
  }
});

await test('concept bars carry tags whose reason opens on a tap, the answer says why, and Boss DPS is split', async () => {
  const h = await mount();
  try {
    const data = report({ concept: 'Worldcutter', concept_id: 'c2',
      damage_split: { parts: [{ part: 'Hit', dps: 233564 }, { part: 'Bleeding', dps: 82085 }], culling_multiplier: 1.1 } });
    data.concepts = [
      { concept_id: 'c1', name: 'Eviscerate', status: 'stopped', best_so_far: 347214, outcome: 'unverified',
        outcome_text: "unverified: a cost of its skill isn't counted",
        tags: [{ label: 'Unverified', kind: 'warn', text: "Unverified: PoB doesn't count its Frenzy Charge cost." }] },
      { concept_id: 'c2', name: 'Worldcutter', status: 'stopped', best_so_far: 221249, outcome: 'answer',
        outcome_text: 'the answer', picked_because: 'no build whose mana lasts is over 1% stronger than your own version that lasts, and the text goes on',
        tags: [{ label: 'Likely understated', kind: 'info', text: "Path of Building doesn't count part of Worldcutter." }] },
    ];
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const bars = [...h.$('concepts').children];
    ok(bars[0].classList.contains('bar-out'), 'the unverified rival is greyed, though its bar is longest');
    const tag = bars[0].querySelector('button.pill');
    const detail = bars[0].querySelector('.pill-detail');
    eq(tag.textContent, 'Unverified', 'tag label');
    ok(tag.getAttribute('aria-expanded') === 'false' && tag.classList.contains('pill-warn')
      && detail.classList.contains('hidden'), 'closed until tapped');
    tag.click();
    ok(tag.getAttribute('aria-expanded') === 'true' && !detail.classList.contains('hidden')
      && detail.textContent.includes('Frenzy Charge cost'), 'opens with its reason');
    eq(nameOf(bars[1].querySelector('.bar-status')).replace(/ \u00b7$/, ''), 'no build whose mana lasts is over 1% stronger than your own version that lasts, and the text goes on', 'why it was picked');
    eq(bars[1].querySelector('button.pill').textContent, 'Likely understated', 'the answer\'s own tag');
    eq(h.$('split').textContent, 'Boss DPS = Hit 233,564 + Bleeding 82,085, \u00d71.1 culling', 'the split');
    ok(bars[1].querySelector('.bar-tags').tagName === 'DIV', 'tags sit in a block, not a span');
    // on a phone-width card the reason wraps instead of being cut off
    h.frame.style.width = '360px';
    await sleep(50);
    const status = bars[1].querySelector('.bar-status');
    ok(status.scrollWidth <= status.clientWidth + 1 && h.win.getComputedStyle(status).whiteSpace === 'normal',
      'the reason is never cut');
  } finally {
    h.close();
  }
});

await test('a skill shown per use says so in the split', async () => {
  const h = await mount();
  try {
    h.sendResult(report({ concept: 'Worldcutter', damage_split: { parts: [{ part: 'Hit', dps: 138733 }],
      per_use: true, note: 'Path of Building shows this skill\'s damage per use' } }));
    await until(() => h.visible('card'), 'the card');
    eq(h.$('split').textContent, 'Boss DPS is damage per use (damage over time not counted)', 'per use, without the hit line');
  } finally {
    h.close();
  }
});

await test('a skill made per second shows the math, and old numbers say they may be per use', async () => {
  const h = await mount();
  try {
    const data = report({ concept: 'Worldcutter', damage_split: { parts: [{ part: 'Hit', dps: 2.58 }],
      converted: { per_use: 6.9, uses_per_second: 0.375, rate_from: 'own attack time' },
      note: 'made per second from 7 damage per use x 0.38 uses a second' } });
    data.score_note = 'This run started before Exalt Engine scored skills Path of Building shows per use per second';
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    ok(h.$('split').textContent.includes('made per second from 7 damage per use x 0.38 uses a second'), 'the math');
    ok(!h.$('split').textContent.includes('damage per use;'), 'not labelled per use');
    eq(h.$('warnings').children[0].textContent, data.score_note, 'the old-run warning comes first');
    ok(h.$('warnings').children[0].classList.contains('note-warn'), 'as a warning');
    h.sendResult({ ...REAL.saved, score_note: 'Saved before Exalt Engine scored per second; score it again to compare' });
    await until(() => h.visible('warnings') && h.$('warnings').children[0].textContent.startsWith('Saved before'),
      'the saved warning');
    const why = 'Not supported yet: Exalt Engine doesn\'t count companion damage.';
    const { combined_dps: gone, ...stats } = REAL.saved.summary.stats;
    h.sendResult({ ...REAL.saved, summary: { ...REAL.saved.summary, stats, damage_not_supported: { kind: 'companion' },
      warnings: [why, 'another warning'] } });
    await until(() => h.visible('warnings') && h.$('warnings').textContent.includes(why), 'the minion note');
    ok(!h.$('warnings').textContent.includes('another warning'), 'only that one');
    eq([...h.$('stats').children].find((n) => n.textContent.includes('Boss DPS'))?.textContent.replace('Boss DPS', '').trim(), '-', 'a dash, not 0');
  } finally {
    h.close();
  }
});

await test('the attribute passives\' split and the choice passives\' options are shown', async () => {
  const h = await mount();
  try {
    const data = report({ build: { ...BUILD, attribute_preference: 'dexterity' }, choices: ['Defensive Styles: Restraint'],
      choice_passives: ["Formative Years has Path of Building's first option, Blackguard Training, as no option was "
        + "asked for (ask for one as 'Formative Years: <option>')"] });
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('sub').textContent, 'Sorceress · Stormweaver, level 90, attribute nodes: dexterity', 'one attribute');
    const notes = [...h.$('notes').children];
    const chosen = notes.find((n) => n.textContent === 'Options: Defensive Styles: Restraint');
    ok(chosen && !chosen.classList.contains('note-warn'), 'the options asked for, plainly');
    const note = notes.find((n) => n.textContent.startsWith('Choice passive: Formative Years has'));
    const why = 'Restraint is one of the 3 options of Defensive Styles, a Master at Arms ascendancy passive.';
    h.sendResult({ ...data, result: { ...data.result, choice_notes: [why] } });
    await until(() => [...h.$('notes').children].some((n) => n.textContent === `Passive option: ${why}`), 'explained');
    ok(![...h.$('notes').children].some((n) => n.textContent.startsWith('Options:')), 'in place of only its name');
    ok(note && note.classList.contains('note-warn'), 'a default option, as a warning');
    h.sendResult(report({ build: { ...BUILD, attribute_preference: 'intelligence',
      attribute_split: { strength: 4, dexterity: 2, intelligence: 9, bogus: 3 } } }));
    await until(() => h.$('sub').textContent.includes('rest'), 'the split');
    eq(h.$('sub').textContent, 'Sorceress · Stormweaver, level 90, attribute nodes: 4 strength, 2 dexterity, '
      + 'rest intelligence', 'the split');
    const { attribute_preference: _, ...noPick } = BUILD;
    h.sendResult(report({ build: { ...noPick, attribute_split: { dexterity: 3, strength: 2 } } }));
    await until(() => h.$('sub').textContent.includes('rest strength'), 'a split with no main attribute');
    eq(h.$('sub').textContent, 'Sorceress · Stormweaver, level 90, attribute nodes: 3 dexterity, rest strength',
      "the rest keep Path of Building's Strength");
    h.sendResult({ ...REAL.saved, summary: { ...REAL.saved.summary, choices: ['Lessons in War: Mutewind'] } });
    await until(() => [...h.$('notes').children].some((n) => n.textContent.includes('Lessons in War: Mutewind')), 'saved');
  } finally {
    h.close();
  }
});

const CSS_COLOR = (h, value, prop = 'color') => {
  const probe = h.doc.createElement('span');
  probe.style[prop] = value;
  h.doc.body.append(probe);
  const got = h.win.getComputedStyle(probe)[prop];
  probe.remove();
  return got;
};

await test('pills sit on a tinted strip; one opens at a time, in a darker box, with a gold outline', async () => {
  const h = await mount();
  try {
    const data = report({ concept: 'Worldcutter', concept_id: 'c2' });
    data.concepts = [
      { concept_id: 'c2', name: 'Worldcutter', status: 'stopped', best_so_far: 221249, outcome: 'answer',
        outcome_text: 'the answer', tags: [
          { label: 'Likely understated', kind: 'info', text: 'First reason.' },
          { label: 'Converted', kind: 'info', text: 'Second reason.' }] },
      { concept_id: 'c1', name: 'Arc', status: 'dropped', best_so_far: 1000, outcome: 'too_weak', outcome_text: 'too weak' },
    ];
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const strip = h.$('concepts').querySelector('.pill-strip');
    const [a, b] = [...strip.querySelectorAll('button.pill')];
    const detail = strip.querySelector('.pill-detail');
    const css = (n) => h.win.getComputedStyle(n);
    ok(css(strip).backgroundColor !== 'rgba(0, 0, 0, 0)', 'the strip is tinted');
    eq(a.getAttribute('aria-controls'), detail.id, 'each pill names the box it opens');
    a.click();
    eq(detail.textContent, 'First reason.', 'the first opens');
    eq(css(a).borderTopColor, CSS_COLOR(h, 'var(--c-accent)'), 'gold outline when open');
    ok(css(a).boxShadow !== 'none', 'a ring, not only the border');
    ok(css(b).borderTopColor !== css(a).borderTopColor, 'not on the closed one');
    eq(css(detail).backgroundColor, CSS_COLOR(h, 'var(--c-inset)', 'backgroundColor'), 'the darker inset box');
    ok(css(detail).backgroundColor !== css(strip).backgroundColor, 'set apart from the strip');
    ok(strip.compareDocumentPosition(detail) & Node.DOCUMENT_POSITION_CONTAINED_BY
      && a.parentNode.compareDocumentPosition(detail) & Node.DOCUMENT_POSITION_FOLLOWING, 'under the pills');
    b.click();
    eq([a, b].map((n) => n.getAttribute('aria-expanded')), ['false', 'true'], 'one open at a time');
    eq(detail.textContent, 'Second reason.', 'the box shows the other');
    b.click();
    ok(detail.classList.contains('hidden') && b.getAttribute('aria-expanded') === 'false', 'a second tap closes');
    a.click();
    a.dispatchEvent(new h.win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    ok(detail.classList.contains('hidden') && a.getAttribute('aria-expanded') === 'false', 'Escape closes');
    a.click();
    b.dispatchEvent(new h.win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    ok(detail.classList.contains('hidden'), 'from any pill on the strip');
    const sizes = () => h.find('ui/notifications/size-changed').map((m) => m.params.height);
    const before = sizes().length;
    a.click();
    await until(() => sizes().length > before, 'the new height is told to the host');
    eq(a.type, 'button', 'a real button, so the keyboard opens it');
  } finally {
    h.close();
  }
});

await test('the Boss DPS split shows only for hits plus damage over time', async () => {
  const h = await mount();
  try {
    let n = 0;
    const show = async (parts, extra = {}) => {
      n += 1;
      h.sendResult(report({ concept: `Run ${n}`, damage_split: { parts, ...extra } }));
      await until(() => h.$('card-title').textContent === `Run ${n}`, `card ${n}`);
      return h.visible('split') ? h.$('split').textContent : '';
    };
    eq(await show([{ part: 'Hit', dps: 1000 }, { part: 'Bleeding', dps: 500 }]),
      'Boss DPS = Hit 1,000 + Bleeding 500', 'hit and bleeding');
    eq(await show([{ part: 'Hit', dps: 1000 }, { part: 'Damage over time', dps: 300 }]),
      'Boss DPS = Hit 1,000 + Damage over time 300', 'hit and a damage over time');
    const whole = 'made per second from 1,234,567 damage per use x 0.38 uses a second; at one stage, as Path of Building scores '
      + 'it; up to about 1,398,700 with all 3 stages every use (150% more damage per additional stage), an estimate: how '
      + "long the stages take isn't in its data; damage over time is at Path of Building's cap, so the parts add up to "
      + 'more than Boss DPS';
    eq(await show([{ part: 'Hit', dps: 1000 }, { part: 'Bleeding', dps: 500 }], { note: whole }),
      `Boss DPS = Hit 1,000 + Bleeding 500 (${whole})`, 'a long note is shown whole');
    eq(await show([{ part: 'Hit', dps: 1000 }]), '', 'a hit alone: no line');
    eq(await show([{ part: 'Hit', dps: 1000 }, { part: 'Impale', dps: 200 }]), '', 'hit and impale: no line');
    eq(await show([{ part: 'Ignite', dps: 900 }]), '', 'damage over time alone: no line');
    eq(await show([{ part: 'Hit', dps: 1000 }, { part: 'Poison', dps: 0 }]), '', 'a part at 0 is not shown');
    eq(await show([{ part: 'Hit', dps: 1000 }], { note: 'made per second from 7 damage per use x 0.38 uses a second' }),
      'Boss DPS: made per second from 7 damage per use x 0.38 uses a second', 'a hit made per second keeps its math');
    eq(await show([{ part: 'Hit', dps: 1000 }], { note: 'made per second from 7 damage per use x 0.38 uses a second; '
      + 'at one stage, as Path of Building scores it; up to about 9,000 with all 3 stages every use' }),
    'Boss DPS: made per second from 7 damage per use x 0.38 uses a second', 'only the math, not the stage note');
    eq(await show([{ part: 'Hit', dps: 1000 }], { note: 'at one stage, as Path of Building scores it; up to about 9,000' }),
      '', 'a stage note alone: its Estimate tag says it');
    eq(await show([{ part: 'Hit', dps: 1000 }], { note: "damage over time is at Path of Building's cap, so the parts add up "
      + 'to more than Boss DPS' }), '', 'a cap note with no parts to add');
  } finally {
    h.close();
  }
});

await test('warnings keep their order: old run, unverified, untuned, then a fallback', async () => {
  const h = await mount();
  try {
    const data = report({ concept: 'Order', unverified: 'Unverified: x.', untuned_note: 'Untuned: y.',
      mode_note: 'You asked for an off-meta build, but this ran as an open build.',
      mode_fallback: { requested: 'off-meta', ran_as: 'open', reason: 'missing' } });
    data.score_note = 'This run started before per-second scoring';
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    eq([...h.$('warnings').children].map((n) => n.textContent), ['This run started before per-second scoring',
      'Unverified: x.', 'Untuned: y.', 'You asked for an off-meta build, but this ran as an open build.']);
  } finally {
    h.close();
  }
});

await test('the main skill\'s PoB gap says "likely higher" only when tagged Likely understated', async () => {
  const h = await mount();
  try {
    const gap = "Path of Building doesn't count part of Worldcutter, so Boss DPS leaves it out: 150% more Damage per "
      + 'additional Stage';
    const data = report({ concept: 'Worldcutter', concept_id: 'c2', assumptions: [gap] });
    data.concepts = [{ concept_id: 'c2', name: 'Worldcutter', status: 'stopped', best_so_far: 1, outcome: 'answer',
      outcome_text: 'the answer', tags: [{ label: 'Likely understated', kind: 'info', text: 'x' }] },
    { concept_id: 'c1', name: 'Arc', status: 'dropped', best_so_far: 1, outcome: 'too_weak', outcome_text: 'too weak' }];
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const row = () => [...h.$('notes').children].find((n) => n.querySelector('.note-label').textContent === 'PoB: ');
    eq(row().querySelector('.note-text').firstChild.textContent,
      "Path of Building doesn't count some of Worldcutter's effects, so real damage is likely higher.", 'likely higher');
    ok(row().classList.contains('note-info'), 'an info row');
    ok(!h.visible('assumptions'), 'not repeated in the assumptions');
    data.concepts[0].tags = [];
    data.result.concept = 'Worldcutter again';
    h.sendResult(data);
    await until(() => h.$('card-title').textContent === 'Worldcutter again', 'the next card');
    eq(row().querySelector('.note-text').firstChild.textContent,
      "Path of Building doesn't count some of Worldcutter's effects.", 'no tag: no guess');
  } finally {
    h.close();
  }
});

await test('the notes panel has a label column, stacked on a narrow card', async () => {
  const h = await mount();
  try {
    h.sendResult(report({ sustain_fix: 'paying for it cost 5% of Boss DPS' }));
    await until(() => h.visible('card'), 'the card');
    const row = [...h.$('notes').children].find((n) => n.textContent.startsWith('Mana fix: '));
    const label = row.querySelector('.note-label');
    const body = row.querySelector('.note-text');
    h.frame.style.width = '640px';
    await sleep(50);
    ok(Math.abs(label.getBoundingClientRect().top - body.getBoundingClientRect().top) < 4
      && label.getBoundingClientRect().right <= body.getBoundingClientRect().left, 'side by side');
    h.frame.style.width = '360px';
    await sleep(50);
    ok(label.getBoundingClientRect().bottom <= body.getBoundingClientRect().top + 1, 'the label above its text');
    ok(h.doc.documentElement.scrollWidth <= h.doc.documentElement.clientWidth + 1, 'nothing runs off the card');
  } finally {
    h.close();
  }
});

await test('notes and pills from results stay text', async () => {
  const h = await mount();
  try {
    const bad = '<img src=x onerror="window.parent.__pwned2=1">';
    const data = report({ note: bad, not_modelled: [{ gem: bad, lines: [bad] }] });
    data.concepts = [{ concept_id: 'c2', name: 'Storm Spark', status: 'stopped', best_so_far: 1, outcome: 'answer',
      outcome_text: 'the answer', tags: [{ label: bad, kind: 'warn', text: bad }] },
    { concept_id: 'c1', name: 'Arc', status: 'dropped', best_so_far: 1, outcome: 'too_weak', outcome_text: 'too weak' }];
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    for (const b of h.doc.querySelectorAll('button.pill')) b.click();
    ok(h.$('notes').textContent.includes(bad), 'shown as text');
    ok(h.$('concepts').querySelectorAll('button.pill').length === 1, 'the tag is a pill');
    eq(h.$('notes').querySelectorAll('img').length + h.$('concepts').querySelectorAll('img').length, 0, 'no elements');
    await sleep(50);
    ok(!window.__pwned2, 'nothing ran');
  } finally {
    h.close();
  }
});

await test('text from results stays text (no HTML is run)', async () => {
  const h = await mount();
  try {
    h.sendResult(report({ concept: '<img src=x onerror="window.parent.__pwned=1">' }));
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, '<img src=x onerror="window.parent.__pwned=1">', 'literal');
    eq(h.$('card-title').children.length, 0, 'no elements');
    eq(h.doc.querySelectorAll('img').length, 0, 'no images');
    await sleep(50);
    ok(!window.__pwned, 'nothing ran');
  } finally {
    h.close();
  }
});

// a real 4x4 WebP, as portraits.data_uri makes them (Path of Exile art in the real thing)
const PORTRAIT = 'data:image/webp;base64,UklGRh4AAABXRUJQVlA4TBEAAAAvA8AAAAdQlEIVtP+BiOh/AAA=';
const withPortrait = (portrait) => ({
  'tools/call:card_build_links': (params) => asResult({ ...LINKS[params.arguments.build_id], portrait }),
});

await test('the badge shows the portrait card_build_links sends, made on this computer', async () => {
  const h = await mount(withPortrait(PORTRAIT));
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    const img = await until(() => h.$('badge').querySelector('img'), 'the portrait');
    eq(img.getAttribute('src'), PORTRAIT, 'the data: picture itself');
    ok(h.$('badge').classList.contains('badge-img'), 'picture style');
    await until(() => img.complete && img.naturalWidth === 4, 'it loads');
    ok(h.$('badge').querySelector('img'), 'still shown after loading');
  } finally {
    h.close();
  }
});

await test('the badge keeps initials without a portrait, for anything but a small WebP data: URL, and if it fails', async () => {
  const bad = [null, '', 'javascript:alert(1)', 'https://web.poecdn.com/x.webp', 'data:image/png;base64,iVBORw0KGgo=',
    'data:image/webp;base64,<svg>', `data:image/webp;base64,${'A'.repeat(20001)}`, 'data:image/svg+xml;base64,PHN2Zz4='];
  for (const portrait of bad) {
    const h = await mount(withPortrait(portrait));
    try {
      h.sendResult(report());
      await until(() => h.visible('card'), 'the card');
      await until(() => h.calls('card_build_links').length === 1, 'the prefetch');
      await sleep(50);
      eq([h.$('badge').textContent, !!h.$('badge').querySelector('img')], ['St', false], String(portrait).slice(0, 40));
    } finally {
      h.close();
    }
  }
  // looks right, but isn't a picture: back to initials when it fails to load
  const h = await mount(withPortrait('data:image/webp;base64,AAAA'));
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    await until(() => h.$('badge').textContent === 'St' && !h.$('badge').querySelector('img')
      && h.calls('card_build_links').length === 1, 'initials after the error');
    await sleep(200); // the picture came and failed; nothing puts it back
    eq([h.$('badge').textContent, !!h.$('badge').querySelector('img')], ['St', false], 'still initials');
    ok(!h.$('badge').classList.contains('badge-img'), 'initials style');
  } finally {
    h.close();
  }
});

const withSkillIcon = (skill_icon) => ({
  'tools/call:card_build_links': (params) => asResult({ ...LINKS[params.arguments.build_id], skill_icon }),
});

await test('the main skill shows the icon card_build_links sends, made on this computer', async () => {
  const h = await mount(withSkillIcon(PORTRAIT));
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    const img = await until(() => h.$('skills').querySelector('img.skill-icon'), 'the icon');
    eq(img.getAttribute('src'), PORTRAIT, 'the data: picture itself');
    eq(h.$('skills').firstChild, img, 'before the skill name');
    eq(img.alt, '', 'decorative: the name is next to it');
    await until(() => img.complete && img.naturalWidth === 4, 'it loads');
    eq(h.$('skills').querySelectorAll('img').length, 1, 'one icon');
    ok(h.$('skills').textContent.includes('Spark'), 'the name is still there');
  } finally {
    h.close();
  }
});

await test('the main skill has no icon for anything but a small WebP data: URL, and loses it if it fails', async () => {
  const bad = [null, '', 'javascript:alert(1)', 'https://web.poecdn.com/x.webp', 'icons/sorceressspark.webp',
    'data:image/png;base64,iVBORw0KGgo=', `data:image/webp;base64,${'A'.repeat(20001)}`, 'data:image/svg+xml;base64,PHN2Zz4='];
  for (const icon of bad) {
    const h = await mount(withSkillIcon(icon));
    try {
      h.sendResult(report());
      await until(() => h.visible('card'), 'the card');
      await until(() => h.calls('card_build_links').length === 1, 'the prefetch');
      await sleep(50);
      eq(h.$('skills').querySelectorAll('img').length, 0, String(icon).slice(0, 40));
      ok(h.$('skills').textContent.includes('Spark'), 'the name alone');
    } finally {
      h.close();
    }
  }
  const h = await mount(withSkillIcon('data:image/webp;base64,AAAA'));
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    await until(() => h.calls('card_build_links').length === 1, 'the prefetch');
    await until(() => !h.$('skills').querySelector('img'), 'gone after the error');
    await sleep(200);
    eq(h.$('skills').querySelectorAll('img').length, 0, 'nothing puts it back');
    ok(h.$('skills').textContent.includes('Spark'), 'the name alone');
  } finally {
    h.close();
  }
});

// a run whose runner-up (Arc Totems, c3) has a working build of its own; Frost Wall (c1) was dropped
function withRunnerUp(overrides = {}) {
  const data = report(overrides);
  data.concepts = data.concepts.map((c) => (c.concept_id === 'c3'
    ? { ...c, build_id: 'b0000000000c3', tags: [{ label: 'Estimate', kind: 'info', text: 'Up to about 40,000.' }] }
    : c.concept_id === 'c2' ? { ...c, build_id: 'b0000000000a1', outcome: 'answer', outcome_text: 'the answer',
      picked_because: 'highest Boss DPS' } : c));
  return data;
}
function runnerUpReport(extra = {}) {
  const data = report({ concept_id: 'c3', concept: 'Arc Totems', score: 30000, build_id: 'b0000000000c3',
    stats: { combined_dps: 30000, life: 1900 }, build: { ...BUILD, name: 'Arc Totems' }, verify: [],
    untested_in_play: '', standing: "Runner-up: 73% of the answer's Boss DPS", ...extra });
  return data;
}

await test('a runner-up opens on its own: its build, labels and standing, then back to the answer', async () => {
  const links = (params) => (params.arguments.compare_with
    ? asResult({ build_id: params.arguments.build_id, compare_with: params.arguments.compare_with,
      compare_url: 'http://127.0.0.1:47615/c/b0000000000c3/b0000000000a1' })
    : params.arguments.build_id === 'b0000000000c3'
      ? asResult({ build_id: 'b0000000000c3', pob_code: 'eNrtARC', viewer_url: 'http://127.0.0.1:47615/b/b0000000000c3' })
      : linksAnswer(params));
  const h = await mount({ 'tools/call:card_build_links': links, 'tools/call:tuning_report': asResult(runnerUpReport()),
    'ui/message': {} });
  try {
    h.sendResult(withRunnerUp());
    await until(() => h.visible('card'), 'the card');
    const rows = [...h.$('concepts').children];
    const named = (n) => rows.find((r) => r.textContent.includes(n));
    ok(named('Arc Totems').querySelector('button.bar-open'), 'a runner-up with its own build opens');
    eq(named('Arc Totems').querySelector('button.bar-open').getAttribute('aria-label'), 'Open Arc Totems', 'named');
    ok(!named('Frost Wall').querySelector('button'), 'a dropped one stays a plain row');
    ok(!named('Storm Spark').querySelector('button.bar-open'), 'the answer is already shown');
    ok(named('Storm Spark').getAttribute('aria-current') === 'true' && named('Storm Spark').classList.contains('bar-current'),
      'the shown build is highlighted');
    // three looks that never meet: the winner a tint, a bold name and a badge; the build shown a gold outline,
    // "Selected" and a check mark; a row that opens a grey outline on hover only, and a chevron (a more specific
    // rule once kept the shown row's border transparent, unseen)
    const style = (r, sel = null) => h.frame.contentWindow.getComputedStyle(sel ? r.querySelector(sel) : r);
    const alpha = (c) => { const m = c.match(/rgba?\(([^)]*)\)/); const p = m ? m[1].split(/[ ,\/]+/) : []; return p.length > 3 ? +p[3] : (m ? 1 : 0); };
    const looks = (r) => ({ badge: (r.querySelector('.bar-badge') || {}).textContent || null,
      tint: alpha(style(r).backgroundColor) >= 0.12, bold: +style(r, '.bar-name').fontWeight >= 700,
      outline: alpha(style(r).borderTopColor) > 0 || style(r).boxShadow !== 'none',
      selected: !!r.querySelector('.bar-selected'),
      mark: h.frame.contentWindow.getComputedStyle(r, '::after').content.replace(/ \/ ""$/, '') });
    eq(looks(named('Storm Spark')), { badge: 'Winner', tint: true, bold: true, outline: true, selected: true, mark: '"\u2713"' },
      'the winner, shown');
    eq(looks(named('Arc Totems')), { badge: null, tint: false, bold: false, outline: false, selected: false, mark: '"\u203a"' },
      'a runner-up, plain, with a chevron');
    eq(nameOf(named('Storm Spark').querySelector('.bar-status')), '\u00b7', 'nothing that only repeats the title');
    eq(alpha(style(named('Storm Spark'), '.bar-badge').backgroundColor), 1, 'a solid badge');
    const rules = [...h.doc.styleSheets].flatMap((sh) => [...sh.cssRules]);
    const hover = rules.find((r) => r.selectorText === '.bars .bar-openable:hover');
    ok(hover && hover.style.borderColor && !hover.style.background && !hover.style.backgroundColor,
      'rows that open get an outline on hover, no tint (a rule of its own)');
    ok(h.$('concepts-box').classList.contains('concepts-panel') && h.$('concepts').tagName === 'OL', 'a numbered panel');
    const number = (row) => h.frame.contentWindow.getComputedStyle(row.querySelector('.bar-name'), '::before').content;
    ok(rows.every((r) => number(r).startsWith('counter(concept)')), 'each row numbered (in the order shown)');
    ok(named('Arc Totems').classList.contains('bar-openable') && !named('Frost Wall').classList.contains('bar-openable'),
      'rows that open look it');
    ok(h.visible('tune-btn') && !h.visible('back-btn') && !h.visible('compare-answer-btn'), 'the answer can be tuned');
    named('Arc Totems').querySelector('button.bar-open').click();
    await until(() => h.$('card-title').textContent === 'Arc Totems', 'the runner-up');
    eq(h.calls('tuning_report')[0].params.arguments, { run_id: 'run-1', concept_id: 'c3' }, 'its own report');
    const notes = [...h.$('notes').children];
    eq(notes[0].querySelector('.note-label').textContent, 'Labels: ', 'its labels first');
    eq([...notes[0].querySelectorAll('button.pill')].map((b) => b.textContent), ['Estimate'], 'as pills');
    ok(notes.some((n) => n.textContent === "Standing: Runner-up: 73% of the answer's Boss DPS"), 'where it stands');
    eq(h.$('stats').querySelector('.stat-main dd').textContent, '30,000', 'its own Boss DPS');
    ok(h.visible('back-btn') && h.visible('compare-answer-btn') && h.visible('tune-btn'), 'back, compare, tune');
    ok(!h.visible('sturdy-btn') && !h.visible('switch'), 'none of the run\'s own');
    // the panel stays, with this one highlighted, and the answer's row goes back
    ok(h.visible('concepts-box'), 'the concepts stay');
    const row = (n) => [...h.$('concepts').children].find((r) => r.textContent.includes(n));
    ok(row('Arc Totems').getAttribute('aria-current') === 'true' && !row('Arc Totems').querySelector('button.bar-open'),
      'this one highlighted, not opened again');
    eq(looks(row('Arc Totems')), { badge: null, tint: false, bold: false, outline: true, selected: true, mark: '"\u2713"' },
      'the build shown');
    eq(looks(row('Storm Spark')), { badge: 'Winner', tint: true, bold: true, outline: false, selected: false, mark: '"\u203a"' },
      'the winner, still marked, opens with a chevron (no back link)');
    eq(row('Storm Spark').querySelector('button.bar-open').getAttribute('aria-label'),
      'Back to the answer, Storm Spark', 'the answer\'s row goes back');
    // Back is a link at the top, above the title
    ok(h.$('back-btn').classList.contains('back-link') && h.$('back-btn').textContent === '\u2190 Back to the answer'
      && (h.$('back-btn').compareDocumentPosition(h.$('card-title')) & Node.DOCUMENT_POSITION_FOLLOWING), 'back at the top');
    // (its title takes the focus after the fetch: a real click allows that, a scripted one in a test doesn't)
    ok(!h.$('copy-btn').disabled && !h.$('save-btn').disabled, 'copy and save as for the answer');
    h.$('compare-answer-btn').click();
    const open = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(open.params.url, 'http://127.0.0.1:47615/c/b0000000000c3/b0000000000a1', 'side by side');
    eq(h.calls('card_build_links').at(-1).params.arguments,
      { build_id: 'b0000000000c3', compare_with: 'b0000000000a1' }, 'this one, then the answer');
    h.$('tune-btn').click();
    const msg = await until(() => h.find('ui/message')[0], 'ui/message');
    eq(msg.params.content[0].text, 'Tune "Arc Totems" further: start an Improve run (start_tuning_run with mode '
      + '"improve" and build_id "b0000000000c3"), keeping its main skill.', 'asks the AI');
    await until(() => h.$('action-status').textContent === 'Asked the AI to tune it.', 'said');
    ok(h.$('tune-btn').disabled, 'asked once');
    h.$('back-btn').focus(); // as a keyboard user would be
    h.$('back-btn').click();
    await until(() => h.$('card-title').textContent === 'Storm Spark', 'back to the answer');
    ok(h.visible('concepts-box') && !h.visible('back-btn') && !h.$('tune-btn').disabled, 'the answer\'s own');
    eq(h.doc.activeElement.id, 'card-title', 'the focus on the answer\'s title');
    h.$('concepts').querySelector('button.bar-open').click();
    await until(() => h.$('card-title').textContent === 'Arc Totems', 'again');
    eq(h.calls('tuning_report').length, 1, 'fetched once');
    ok(h.$('tune-btn').disabled, 'still asked');
    // a tap anywhere on the answer's row (not only its name) goes back too; it says so
    const answerRow = [...h.$('concepts').children].find((r) => r.textContent.includes('Storm Spark'));
    ok(answerRow.classList.contains('bar-back'), 'marked as the way back');
    answerRow.querySelector('.bar-track').click();
    await until(() => h.$('card-title').textContent === 'Storm Spark', 'back by the row');
    // and Make it survivable is for the answer, not the runner-up looked at before
    h.$('sturdy-btn').click();
    const sturdy = await until(() => h.calls('make_survivable')[0], 'make_survivable');
    eq(sturdy.params.arguments.concept_id, 'c2', 'the answer\'s concept');
  } finally {
    h.close();
  }
});

await test('the original opens without Tune this one, and a runner-up that fails to open says so', async () => {
  let fail = false;
  const answer = () => (fail ? { isError: true, content: [{ type: 'text', text: 'no such concept' }] }
    : asResult(runnerUpReport({ concept: 'Mine', baseline: true, standing: 'The original (the yardstick): 73%' })));
  const h = await mount({ 'tools/call:tuning_report': answer });
  try {
    h.sendResult(withRunnerUp());
    await until(() => h.visible('card'), 'the card');
    h.$('concepts').querySelector('button.bar-open').click();
    await until(() => h.$('card-title').textContent === 'Mine', 'the original');
    ok(!h.visible('tune-btn') && h.visible('back-btn'), 'no Tune this one');
    h.$('back-btn').click();
    await until(() => h.$('card-title').textContent === 'Storm Spark', 'back');
    fail = true;
    h.sendResult(withRunnerUp({ concept: 'Next' }));
    await until(() => h.$('card-title').textContent === 'Next', 'a new result forgets the old views');
    h.$('concepts').querySelector('button.bar-open').click();
    await until(() => h.$('action-status').textContent.startsWith('Could not open it: no such concept'), 'the error');
    eq(h.$('card-title').textContent, 'Next', 'still the answer');
  } finally {
    h.close();
  }
});

await test('a row opens once however often it is clicked, the last row clicked is shown, and Save stays with its build', async () => {
  const pending = [];
  const later = (params) => new Promise((resolve) => pending.push({ params, resolve }));
  const saves = [];
  const h = await mount({ 'tools/call:tuning_report': later,
    'tools/call:save_build': () => new Promise((resolve) => saves.push(resolve)) });
  try {
    const data = withRunnerUp();
    data.concepts = data.concepts.map((c) => (c.concept_id === 'c1' ? { ...c, status: 'stopped', build_id: 'b0000000000c1' } : c));
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const button = (n) => [...h.$('concepts').children].find((r) => r.textContent.includes(n)).querySelector('button.bar-open');
    button('Arc Totems').click();
    button('Arc Totems').click();
    await until(() => pending.length === 1, 'one call');
    button('Frost Wall').click(); // then another row, before the first one's reply
    await until(() => pending.length === 2, 'its call');
    pending[1].resolve(asResult(runnerUpReport({ concept_id: 'c1', concept: 'Frost Wall', build_id: 'b0000000000c1' })));
    await until(() => h.$('card-title').textContent === 'Frost Wall', 'the last row clicked');
    pending[0].resolve(asResult(runnerUpReport()));
    await sleep(100);
    eq(h.$('card-title').textContent, 'Frost Wall', 'an earlier reply arriving late does not take over');
    eq(h.calls('tuning_report').length, 2, 'one call a row');
    // Save on this one, then back to the answer before it returns: the answer is still unsaved
    h.$('save-btn').click();
    await until(() => saves.length === 1, 'the save call');
    ok(h.$('save-btn').disabled, 'saving');
    h.$('back-btn').click();
    await until(() => h.$('card-title').textContent === 'Storm Spark', 'the answer');
    saves[0](asResult({ saved: { id: 'frost-wall' } }));
    await until(() => h.$('action-status').textContent === 'Saved to your builds as frost-wall.', 'saved');
    ok(!h.$('save-btn').disabled, 'the answer can still be saved');
    button('Frost Wall').click();
    await until(() => h.$('card-title').textContent === 'Frost Wall', 'Frost Wall again');
    ok(h.$('save-btn').disabled, 'Frost Wall is saved');
    eq(h.calls('save_build')[0].params.arguments.build.name, 'Arc Totems', 'its own build (the fixture\'s name)');
  } finally {
    h.close();
  }
});

await test('in the dark theme, the build shown keeps its small text in the full text colour', async () => {
  const h = await mount({}, { theme: 'dark' });
  try {
    h.sendResult(withRunnerUp());
    await until(() => h.visible('card'), 'the card');
    const shown = h.$('concepts').querySelector('.bar-current');
    const css = (el, pseudo = null) => h.frame.contentWindow.getComputedStyle(el, pseudo).color;
    const textColour = css(shown.querySelector('.bar-name'));
    // (muted grey on the dark tint is 4.15:1, under 4.5)
    eq([css(shown.querySelector('.bar-name'), '::before'), css(shown.querySelector('.bar-value'))], [textColour, textColour],
      'its number and score');
    ok(css(shown.querySelector('.bar-badge')) !== textColour, 'the badge keeps its own dark text on gold');
  } finally {
    h.close();
  }
});

await test('a report of one concept that isn\'t the answer opens no other rows', async () => {
  const h = await mount();
  try {
    const data = runnerUpReport();
    data.concepts = withRunnerUp().concepts.map((c) => ({ ...c, outcome: c.concept_id === 'c2' ? 'answer' : 'kept' }));
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, 'Arc Totems', 'the concept asked for');
    eq(h.$('concepts').querySelectorAll('button.bar-open').length, 0, 'no rows to open');
    // the run's answer keeps its badge and bright bar; the concept shown has the tint, neither of those
    const row = (n) => [...h.$('concepts').children].find((r) => r.textContent.includes(n));
    const fill = (r) => h.frame.contentWindow.getComputedStyle(r.querySelector('.bar-fill')).backgroundColor;
    ok(row('Storm Spark').querySelector('.bar-badge') && !row('Arc Totems').querySelector('.bar-badge'), 'one badge');
    ok(row('Arc Totems').classList.contains('bar-current') && !row('Storm Spark').classList.contains('bar-current'),
      'the concept shown');
    ok(fill(row('Storm Spark')) !== fill(row('Arc Totems')), 'the bright bar is the answer\'s');
  } finally {
    h.close();
  }
});

await test('an improved build shows its original beside it, and opens the two side by side', async () => {
  const links = (params) => (params.arguments.compare_with
    ? asResult({ build_id: params.arguments.build_id, compare_with: params.arguments.compare_with,
      compare_url: 'http://127.0.0.1:47615/c/b0000000000a1/b0000000000c9' })
    : linksAnswer(params));
  const h = await mount({ 'tools/call:card_build_links': links });
  try {
    const data = report({ concept: 'Spark: more crit', mode: 'improve' });
    data.result.vs_original = { original: 'your Spark Stormweaver build (re-tuned like-for-like)',
      original_score: 30000, gain: '+37%', original_build_id: 'b0000000000c9',
      original_stats: { combined_dps: 30000, life: 1800, energy_shield: 0 } };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const lines = [...h.$('notes').children].map((n) => n.textContent);
    ok(lines.includes('Gain: +37% vs your Spark Stormweaver build (re-tuned like-for-like)'), 'the gain');
    ok(lines.includes('Original: 30,000 Boss DPS, 1,800 life'), 'the original');
    ok(lines.includes('Improved: 41,000 Boss DPS, 2,100 life, 3,800 energy shield'), 'and the improved build');
    ok([...h.$('tags').children].some((t) => t.textContent === 'Improving your build'), 'the run\'s kind');
    const btn = h.$('compare-btn');
    ok(!btn.classList.contains('hidden'), 'the compare button shows');
    btn.click();
    const open = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(open.params.url, 'http://127.0.0.1:47615/c/b0000000000a1/b0000000000c9');
    eq(h.calls('card_build_links').at(-1).params.arguments,
      { build_id: 'b0000000000a1', compare_with: 'b0000000000c9' }, 'asked by both ids');
  } finally {
    h.close();
  }
});

const FULL_DPS = { total: 86170.4, weapon_sets: 2, note: 'x', skills: [
  { skill: 'Boneshatter', dps: 59090, weapon_set: 2 }, { skill: 'Lightning Arrow', dps: 27080.4, weapon_set: 1 }] };
const FULL_LINE = 'Both weapon sets: 86,170 (an estimate, as if every included skill ran all the time)';
const FULL_DETAIL = 'Boneshatter 59,090 (weapon set 2); Lightning Arrow 27,080 (weapon set 1). Ranking uses Boss DPS, '
  + "the main skill alone; Full DPS doesn't count the time spent swapping weapons.";

await test('an imported build with skills in both weapon sets shows Full DPS as an estimate, beside Boss DPS', async () => {
  const h = await mount({ 'tools/call:make_survivable': asResult({ ...SURVIVABLE, full_dps: FULL_DPS }) });
  try {
    const data = report({ concept: 'Mine', mode: 'improve', full_dps: FULL_DPS });
    data.result.vs_original = { original: 'your build', original_score: 30000, gain: '+37%', original_full_dps: 70000,
      original_stats: { combined_dps: 30000, life: 2000 } };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('stats').querySelector('.stat-main dd').textContent, '41,235', 'Boss DPS stays the big number');
    const rows = [...h.$('notes').children];
    const full = rows.find((n) => n.querySelector('.note-label').textContent === 'Full DPS: ');
    ok(full, 'a Full DPS line');
    eq(full.querySelector('.note-text').firstChild.textContent, FULL_LINE, 'labelled as an estimate');
    const pill = full.querySelector('button.pill');
    eq(pill.textContent, 'Full DPS detail', 'with a detail pill');
    pill.click();
    eq(full.querySelector('.pill-detail').textContent, FULL_DETAIL, 'each skill and its set; what ranking uses');
    const lines = rows.map((n) => n.textContent);
    ok(lines.includes('Original: 30,000 Boss DPS, 2,000 life, Full DPS 70,000 (both weapon sets)'), 'the original\'s');
    ok(lines.some((l) => l.startsWith('Improved: 41,000 Boss DPS') && l.endsWith('Full DPS 86,170 (both weapon sets)')),
      'and the improved one\'s');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    ok([...h.$('notes').children].some((n) => n.textContent.startsWith(`Full DPS: ${FULL_LINE}`)), 'on the survivable one too');
    // one weapon set, or nothing to add: no line
    for (const fd of [undefined, { ...FULL_DPS, weapon_sets: 1 }, { ...FULL_DPS, total: 0 }, 'x']) {
      h.sendResult(report({ concept: `One ${String(fd && fd.weapon_sets)}`, full_dps: fd }));
      await until(() => h.$('card-title').textContent === `One ${String(fd && fd.weapon_sets)}`, 'the next card');
      ok(![...h.$('notes').children].some((n) => n.textContent.startsWith('Full DPS')), `no line for ${JSON.stringify(fd)}`);
    }
    h.sendResult({ ...SAVED, summary: { ...SAVED.summary, full_dps: FULL_DPS } });
    await until(() => h.$('card-title').textContent === 'Storm Spark'
      && [...h.$('notes').children].some((n) => n.textContent.startsWith(`Full DPS: ${FULL_LINE}`)), 'a saved build\'s');
  } finally {
    h.close();
  }
});

await test('a build no variation beat, or one with no original, has no comparison', async () => {
  const h = await mount();
  try {
    const data = report({ concept: 'Mine', mode: 'improve' });
    data.result.vs_original = { original: 'your Spark Stormweaver build (re-tuned like-for-like)', original_score: 41000,
      gain: '+0%', note: 'no variation beat the original', original_stats: { combined_dps: 41000, life: 2100 } };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const lines = [...h.$('notes').children].map((n) => n.textContent);
    ok(!lines.some((l) => l.startsWith('Original: ') || l.startsWith('Improved: ')), 'no side-by-side rows');
    ok(h.$('compare-btn').classList.contains('hidden'), 'no compare button');
    h.sendResult(report({ concept: 'Spark' }));
    await until(() => h.$('card-title').textContent === 'Spark', 'the next card');
    ok(h.$('compare-btn').classList.contains('hidden'), 'nor on an ordinary answer');
  } finally {
    h.close();
  }
});

await test('open in viewer gets the link by build id and asks the host to open it', async () => {
  const h = await mount();
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    h.$('open-btn').click();
    const open = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(open.params.url, 'http://127.0.0.1:47615/b/b0000000000a1', 'url');
    eq(h.calls('card_build_links')[0].params.arguments,
      { build_id: 'b0000000000a1', class_name: 'Sorceress', ascendancy: 'Stormweaver', skill: 'Spark' },
      'asked by id, with the portrait and skill icon it needs');
    h.$('open-btn').click();
    await until(() => h.find('ui/open-link').length === 2, 'the second open');
    eq(h.calls('card_build_links').length, 1, 'fetched once per build');
  } finally {
    h.close();
  }
});

await test('unsafe links are never opened, from the server or from an older result', async () => {
  const h = await mount({
    'tools/call:card_build_links': asResult({ build_id: 'b0000000000a1', pob_code: 'x', viewer_url: 'javascript:alert(1)' }),
  });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    await until(() => h.$('open-btn').disabled, 'Open turned off once the link is known to be unsafe');
    h.$('open-btn').click();
    await sleep(50);
    eq(h.find('ui/open-link').length, 0, 'nothing opened');
    // An older server sent the code and link in the result itself.
    h.sendResult(report({ build_id: undefined, pob_code: 'eNrtOLD', viewer_url: 'javascript:alert(1)' }));
    await until(() => h.$('open-btn').disabled, 'the disabled button');
    ok(!h.$('copy-btn').disabled, 'the code can still be copied');
  } finally {
    h.close();
  }
});

await test('with viewer links off, Open is turned off and Copy still works', async () => {
  const h = await mount({
    'tools/call:card_build_links': asResult({ build_id: 'b0000000000a1', pob_code: 'eNrtCODE', viewer_url: null }),
  });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    await until(() => h.$('open-btn').disabled, 'the disabled Open button');
    let copied = null;
    Object.defineProperty(h.win.navigator, 'clipboard', {
      configurable: true, value: { writeText: (t) => { copied = t; return Promise.resolve(); } },
    });
    h.$('copy-btn').click();
    await until(() => copied, 'the clipboard');
    eq(copied, 'eNrtCODE', 'code');
  } finally {
    h.close();
  }
});

await test('a build id the server does not know shows an error, and a later click tries again', async () => {
  let fail = true;
  const h = await mount({
    'tools/call:card_build_links': () => (fail ? { isError: true, content: [{ type: 'text', text: 'build expired' }] }
      : asResult(LINKS.b0000000000a1)),
  });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    await until(() => h.calls('card_build_links').length === 1, 'the prefetch');
    h.$('copy-btn').click();
    await until(() => h.$('action-status').textContent.includes('build expired'), 'the error');
    ok(h.$('action-status').classList.contains('error'), 'error style');
    fail = false;
    h.$('open-btn').click();
    const open = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(open.params.url, LINKS.b0000000000a1.viewer_url, 'url after the retry');
    eq(h.calls('get_pob_code').length, 0, 'a tool that said no is not asked around');
  } finally {
    h.close();
  }
});

await test('an app that refuses the card its own tool gets the code through get_pob_code', async () => {
  const h = await mount({
    'tools/call:card_build_links': { __error: 'tool not allowed' },
    'tools/call:get_pob_code': asResult({ pob_code: 'eNrtCODE', viewer_url: LINKS.b0000000000a1.viewer_url }),
  });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    await until(() => h.calls('card_build_links').length === 1, 'the prefetch');
    await new Promise((r) => setTimeout(r, 50));
    eq(h.calls('get_pob_code').length, 0, 'not on its own: the AI may see that call');
    ok(!h.$('open-btn').disabled && !h.$('copy-btn').disabled, 'buttons stay on');
    h.$('open-btn').click();
    const open = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(open.params.url, LINKS.b0000000000a1.viewer_url, 'url');
    eq(h.calls('get_pob_code')[0].params.arguments, { build_id: 'b0000000000a1' }, 'by build id, on the click');
    h.$('open-btn').click();
    await until(() => h.find('ui/open-link').length === 2, 'second open');
    eq(h.calls('get_pob_code').length, 1, 'fetched once');
  } finally {
    h.close();
  }
});

await test('copy PoB code: clipboard when allowed, a selected text box when not', async () => {
  const h = await mount();
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    let copied = null;
    Object.defineProperty(h.win.navigator, 'clipboard', {
      configurable: true, value: { writeText: (t) => { copied = t; return Promise.resolve(); } },
    });
    h.$('copy-btn').click();
    await until(() => copied, 'the clipboard');
    eq(copied, 'eNrtCODE', 'code');
    await until(() => h.$('action-status').textContent.includes('copied'), 'the copied message');
    Object.defineProperty(h.win.navigator, 'clipboard', {
      configurable: true, value: { writeText: () => Promise.reject(new Error('blocked')) },
    });
    h.$('copy-btn').click();
    await until(() => h.visible('code-box'), 'the code box');
    eq(h.$('code-box').value, 'eNrtCODE', 'box value');
  } finally {
    h.close();
  }
});

await test('make it survivable calls the tool, shows the result and a switch, and tells the model', async () => {
  const h = await mount({ 'tools/call:make_survivable': asResult(SURVIVABLE) });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    h.$('sturdy-btn').click();
    const call = await until(() => h.calls('make_survivable')[0], 'tools/call');
    eq(call.params, { name: 'make_survivable', arguments: { run_id: 'run-1', concept_id: 'c2' } }, 'call');
    await until(() => h.visible('switch'), 'the switch');
    eq(h.$('card-title').textContent, 'Storm Spark (survivable)', 'sturdy title');
    eq(h.$('show-sturdy').getAttribute('aria-pressed'), 'true', 'sturdy pressed');
    ok([...h.$('notes').children].some((n) => n.textContent === 'Trade: -20% DPS, +1,000 life'), 'trade note');
    ok(!h.visible('concepts-box'), 'no concepts on the survivable view');
    ok(!h.visible('sturdy-btn'), 'no second make-survivable');
    const ctx = await until(() => h.find('ui/update-model-context')[0], 'model context');
    const told = ctx.params.content[0].text;
    ok(told.includes('-20% DPS') && told.includes('b0000000000a2'), `context text: ${told}`);
    ok(!told.includes('eNrtSTURDY') && !told.includes('127.0.0.1'), 'no code or link for the model');
    h.$('open-btn').click();
    const open = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(open.params.url, LINKS.b0000000000a2.viewer_url, 'survivable link');
    h.$('show-glass').click();
    eq(h.$('card-title').textContent, 'Storm Spark', 'back to the glass cannon');
  } finally {
    h.close();
  }
});

await test('save build calls save_build with the shown build and reports the id', async () => {
  const h = await mount({ 'tools/call:save_build': asResult({ saved: { id: 'storm-spark-20261219' }, folder: '~/x' }) });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    h.$('save-btn').click();
    const call = await until(() => h.calls('save_build')[0], 'tools/call');
    eq(call.params.name, 'save_build', 'tool');
    eq(call.params.arguments.build, BUILD, 'build');
    await until(() => h.$('action-status').textContent.includes('storm-spark-20261219'), 'the saved id');
    ok(h.$('save-btn').disabled, 'saved once');
  } finally {
    h.close();
  }
});

await test('a failed tool call shows the error and keeps the button usable', async () => {
  const h = await mount({
    'tools/call:save_build': { isError: true, content: [{ type: 'text', text: 'the folder is read-only' }] },
    'tools/call:make_survivable': { __error: 'host refused' },
  });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    h.$('save-btn').click();
    await until(() => h.$('action-status').textContent.includes('the folder is read-only'), 'the error');
    ok(h.$('action-status').classList.contains('error'), 'error style');
    ok(!h.$('save-btn').disabled, 'can retry');
    h.$('sturdy-btn').click();
    await until(() => h.$('action-status').textContent.includes('host refused'), 'the host error');
  } finally {
    h.close();
  }
});

await test('renders make_survivable and load_saved_build results on their own', async () => {
  const h = await mount();
  try {
    h.sendResult(SURVIVABLE);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, 'Storm Spark (survivable)', 'survivable title');
    ok(!h.visible('switch') && !h.visible('sturdy-btn') && h.visible('save-btn'), 'survivable actions');
    h.sendResult(SAVED);
    await until(() => h.$('card-title').textContent === 'Storm Spark', 'the saved build');
    ok(!h.visible('save-btn') && !h.visible('sturdy-btn'), 'no save or survivable on a saved build');
    ok([...h.$('notes').children].some((n) => n.textContent === 'Note: league starter'), 'note');
    ok(h.$('stats').textContent.includes('40,000'), 'saved stats');
  } finally {
    h.close();
  }
});

await test('errors, empty runs and cancelled calls show a message instead of a card', async () => {
  const h = await mount();
  try {
    h.send('ui/notifications/tool-result', { isError: true, content: [{ type: 'text', text: 'run not found' }] });
    await until(() => h.$('status').textContent.includes('run not found'), 'the error');
    h.sendResult({ run_id: 'r', result: null, note: 'No concept produced a working build.' });
    await until(() => h.$('status').textContent === 'No concept produced a working build.', 'the empty run');
    ok(!h.visible('card'), 'no card');
    h.send('ui/notifications/tool-cancelled', { reason: 'user' });
    await until(() => h.$('status').textContent.includes('cancelled'), 'cancelled');
    h.send('ui/notifications/tool-result', { content: [{ type: 'text', text: 'not json' }] });
    await until(() => h.$('status').textContent.includes('no build'), 'no build');
  } finally {
    h.close();
  }
});

await test('answers teardown and unknown requests, and reports its size', async () => {
  const h = await mount();
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    const first = h.find('ui/notifications/size-changed')[0];
    ok(first && first.params.width > 0 && first.params.height > 0, 'a size on start-up');
    await until(() => h.find('ui/notifications/size-changed').some((m) => m.params.height > 300), 'the card size');
    h.request(77, 'ui/resource-teardown', { reason: 'closed' });
    const done = await until(() => h.messages.find((m) => m.id === 77), 'the teardown reply');
    eq(done.result, {}, 'teardown result');
    h.request(78, 'ui/something-new', {});
    const err = await until(() => h.messages.find((m) => m.id === 78), 'the unknown reply');
    eq(err.error.code, -32601, 'method not found');
  } finally {
    h.close();
  }
});

await test('real tuning_report: alternatives are left out of the bars and offered as options', async () => {
  const h = await mount();
  try {
    h.sendResult(REAL.report);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, 'Storm Spark', 'title');
    eq(h.$('skills').textContent, 'Spark with Lightning Penetration', 'skills');
    const names = [...h.$('concepts').querySelectorAll('.bar-name')].map(nameOf);
    eq(names, ['Storm Spark', 'Spark Totems', 'Frost Spark'], 'bars');
    // (this run wasn't finished: its answer is Leading, not yet the Winner)
    eq([...h.$('concepts').querySelectorAll('.bar-badge')].map((b) => b.textContent), ['Leading'], 'one badge');
    ok(h.$('concepts').children[0].classList.contains('bar-answer'), 'the answer is marked');
    eq(h.$('concepts').children[2].querySelector('.bar-status').textContent, 'too weak (22% of the best)', 'why, in words, not only colour');
    ok(h.visible('concepts-note') && h.$('concepts-note').textContent.includes('1 alternative'), 'alternative note');
    const notes = [...h.$('notes').children].map((n) => n.textContent);
    ok(notes.some((t) => t.startsWith('Option: Spark for clearing with Arc for bosses')), 'offer');
    ok(notes.some((t) => t.includes('already has a survivable version')), 'earlier survivable');
    eq(h.$('sturdy-btn').textContent, 'Make it survivable again', 'button');
    ok(h.$('stats').textContent.includes('42,000'), 'stats');
  } finally {
    h.close();
  }
});

await test('real results: survivable then save, and the model gets both (by build id, never the code)', async () => {
  const h = await mount({ 'tools/call:make_survivable': asResult(REAL.survivable), 'tools/call:save_build': asResult(REAL.save) });
  try {
    h.sendResult(REAL.report);
    await until(() => h.visible('card'), 'the card');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    eq(h.calls('make_survivable')[0].params.arguments, { run_id: REAL.report.run_id, concept_id: 'c1' }, 'arguments');
    h.$('save-btn').click();
    await until(() => h.$('action-status').textContent.includes(REAL.save.saved.id), 'the saved id');
    eq(h.calls('save_build')[0].params.arguments.build, REAL.survivable.build, 'the survivable build was saved');
    const contexts = h.find('ui/update-model-context');
    eq(contexts.length, 2, 'two updates');
    const last = contexts[1].params.content[0].text;
    ok(last.includes('sturdier version') && last.includes('saved builds'), 'each update repeats what came before');
    ok(!last.includes('make_survivable') && !last.includes('save_build'), 'in plain words, not tool names');
    ok(last.includes(REAL.survivable.build_id), 'the survivable build id');
    ok(!last.includes(REAL.links.pob_code) && !last.includes(REAL.links.viewer_url), 'no code or link');
    eq(REAL.survivable.pob_code, undefined, 'the server sends the card no code in the result');
    h.$('copy-btn').click();
    await until(() => h.calls('card_build_links').length, 'the links call');
    eq(h.calls('card_build_links')[0].params.arguments.build_id, REAL.survivable.build_id, 'asked by id');
  } finally {
    h.close();
  }
});

await test('real load_saved_build and make_survivable results render', async () => {
  const h = await mount();
  try {
    h.sendResult(REAL.saved);
    await until(() => h.visible('card'), 'the card');
    eq(h.$('card-title').textContent, REAL.saved.build.name, 'saved title');
    ok([...h.$('notes').children].some((n) => n.textContent === 'Note: league starter'), 'note');
    h.sendResult(REAL.survivable);
    await until(() => h.$('card-title').textContent.endsWith('(survivable)'), 'the survivable card');
    ok(h.$('stats').textContent.includes('3,000'), 'survivable life');
  } finally {
    h.close();
  }
});

await test('a new result resets the saved state; an alternative picked as the answer stays in the bars', async () => {
  const h = await mount({ 'tools/call:save_build': asResult(REAL.save) });
  try {
    h.sendResult(REAL.report);
    await until(() => h.visible('card'), 'the card');
    h.$('save-btn').click();
    await until(() => h.$('save-btn').disabled && h.$('action-status').textContent.includes('Saved'), 'saved');
    const picked = JSON.parse(JSON.stringify(REAL.report));
    picked.result.concept_id = 'c4';
    picked.result.concept = 'Arc for bosses';
    h.sendResult(picked);
    await until(() => h.$('card-title').textContent === 'Arc for bosses', 'the new result');
    ok(!h.$('save-btn').disabled, 'save is available again');
    eq(h.$('action-status').textContent, '', 'old message cleared');
    const names = [...h.$('concepts').querySelectorAll('.bar-name')].map(nameOf);
    ok(names.includes('Arc for bosses'), `the answer is in the bars: ${names}`);
    ok(h.$('concepts').querySelector('.bar-answer'), 'and marked');
  } finally {
    h.close();
  }
});

await test('making it survivable again removes the "already has a survivable version" note', async () => {
  const h = await mount({ 'tools/call:make_survivable': asResult(REAL.survivable) });
  try {
    h.sendResult(REAL.report);
    await until(() => h.visible('card'), 'the card');
    h.$('sturdy-btn').click();
    await until(() => h.visible('switch'), 'the switch');
    h.$('show-glass').click();
    ok(![...h.$('notes').children].some((n) => n.textContent.includes('already has')), 'note gone');
  } finally {
    h.close();
  }
});

await test('a run that fell back to open says so first, with what was asked for', async () => {
  const h = await mount();
  try {
    const data = JSON.parse(JSON.stringify(REAL.report));
    const note = 'You asked for an off-meta build, but this ran as an open build: no meta data (the poe.ninja '
      + "snapshot) is installed, so it wasn't steered away from popular builds.";
    data.result.mode_note = note;
    data.result.mode_fallback = { requested: 'off-meta', ran_as: 'open', reason: 'missing' };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const first = h.$('warnings').children[0];
    eq(first.textContent, note, 'first, above the notes');
    ok(first.classList.contains('note-warn'), 'shown as a warning');
    eq(h.$('tags').children[0].textContent, 'Open run (asked for off-meta)', 'tag');
    data.result.mode_fallback = { requested: 'refine-meta', ran_as: 'open', reason: 'no_starter' };
    h.sendResult(data);
    await until(() => h.$('tags').children[0].textContent === 'Open run (asked for improving a popular build)',
      'the refine-meta tag');
    h.sendResult(REAL.report); // asked for open: plain tag, no warning
    await until(() => h.$('tags').children[0].textContent === 'Open run', 'the plain tag');
    ok(![...h.$('notes').children, ...h.$('warnings').children].some((n) => n.textContent.startsWith('You asked for')),
      'no fallback note');
    ok(!h.visible('warnings'), 'nor its box');
  } finally {
    h.close();
  }
});

await test('tags every concept has are shown once, above the bars', async () => {
  const h = await mount();
  try {
    const data = report();
    const est = { label: 'Estimate', kind: 'info', text: 'Up to about 8,000 with all 3 of its stages every use.' };
    data.concepts = data.concepts.map((c, i) => ({ ...c, tags: [est,
      { label: 'Converted', kind: 'info', text: `made per second from ${i + 1},000 per use` },
      { label: 'Unverified', kind: 'warn', text: `Unverified: reason ${i + 1}.` }] }));
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    ok(h.visible('concepts-shared'), 'the shared tags');
    const pills = [...h.$('concepts-shared').querySelectorAll('button.pill')];
    eq(pills.map((n) => n.textContent), ['Estimate (every concept)', 'Converted (every concept)'], 'said once');
    eq(h.$('concepts-shared').querySelectorAll('.pill-strip').length, 1, 'on one strip');
    const said = pills.map((b) => {
      b.click();
      return h.$('concepts-shared').querySelector('.pill-detail').textContent;
    });
    eq(said, ['Up to about 8,000 with all 3 of its stages every use.', 'For the answer: made per second from 2,000 per use'],
      "the answer's text where they differ");
    const rowTags = [...h.$('concepts').querySelectorAll('.bar-tags button.pill')].map((n) => n.textContent);
    eq(rowTags, ['Unverified', 'Unverified', 'Unverified'], "a warning's reason is each concept's own");
    h.sendResult(report());
    await until(() => !h.visible('concepts-shared'), 'none shared');
  } finally {
    h.close();
  }
});

await test('the original build of a refine-meta run is labelled in the bars', async () => {
  const h = await mount();
  try {
    const data = report();
    data.concepts[0] = { ...data.concepts[0], name: 'Popular Spark', baseline: true };
    h.sendResult(data);
    await until(() => h.visible('card'), 'the card');
    const names = [...h.$('concepts').querySelectorAll('.bar-name')].map(nameOf);
    ok(names.includes('Popular Spark (original)'), 'label');
  } finally {
    h.close();
  }
});

await test('a new result during make_survivable is not overwritten when the call returns', async () => {
  let finish;
  const h = await mount({ 'tools/call:make_survivable': () => new Promise((r) => { finish = r; }) });
  try {
    h.sendResult(report());
    await until(() => h.visible('card'), 'the card');
    h.$('sturdy-btn').click();
    await until(() => finish, 'the pending call');
    h.sendResult(REAL.saved);
    await until(() => h.$('card-title').textContent === REAL.saved.build.name, 'the new result');
    finish(asResult(REAL.survivable));
    await until(() => h.find('ui/update-model-context').length, 'the model is still told');
    await sleep(50);
    eq(h.$('card-title').textContent, REAL.saved.build.name, 'still the new result');
    ok(!h.visible('switch'), 'no switch');
    eq(h.$('action-status').textContent, '', 'no leftover progress text');
  } finally {
    h.close();
  }
});

await test('works from another origin, as in real AI apps (handshake, size)', async () => {
  const h = await mount({}, { theme: 'dark' }, { opaque: true });
  try {
    h.sendResult(REAL.report);
    await until(() => h.find('ui/notifications/size-changed').some((m) => m.params.height > 300), 'the card size');
  } finally {
    h.close();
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
