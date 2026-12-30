// In-browser tests for engine-notes.js (the notes Exalt Engine keeps with a build it opened by id). Open
// viewer/tests/notes.html from a local server. Sets document.title to "PASS" or "FAIL".

import {
  buildIdOf, fetchNotes, notesElement, notesIdFrom, notesPanelState, pillStrip, splitText, tidyCodeNotes,
} from '../js/engine-notes.js';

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

const NOTES = {
  picked_because: 'Best fully counted build',
  unverified: 'Unverified: Eviscerate needs a Frenzy Charge per use. Its real damage could be much lower.',
  tags: [
    { label: 'Unverified', kind: 'warn', text: "Unverified: PoB doesn't count its Frenzy Charge cost." },
    { label: 'Likely understated', kind: 'info', text: "Path of Building doesn't count part of Worldcutter." },
  ],
  damage_split: { parts: [{ part: 'Hit', dps: 233564.4 }, { part: 'Bleeding', dps: 113650 }, { part: 'Ignite', dps: 0 }],
    culling_multiplier: 1.1 },
  assumptions: ['Assumes: Enemy is bleeding yes'],
};

await test('the build id comes from ?notes= and must look like one', () => {
  eq(notesIdFrom('?notes=b0123456789ab'), 'b0123456789ab');
  eq(notesIdFrom('?x=1&notes=b0123456789ab'), 'b0123456789ab');
  for (const bad of ['', '?notes=', '?notes=B0123456789AB', '?notes=b0123', '?notes=../n/x', '?notes=b0123456789abc', null]) {
    eq(notesIdFrom(bad), null, String(bad));
  }
});

await test('a code\'s build id is the one Exalt Engine gives it', async () => {
  // build_links.build_id('eNrnoted_code') and build_id('\u00fc+/=') in Python
  eq(await buildIdOf('eNrnoted_code'), 'bbbb93dcab0e0');
  eq(await buildIdOf('\u00fc+/='), 'bc6e92a1e43a2');
});

await test('notes are fetched from /n/<id>; anything odd gives none', async () => {
  const asked = [];
  const answer = (status, body) => async (url) => {
    asked.push(url);
    return { ok: status === 200, json: async () => (typeof body === 'function' ? body() : body) };
  };
  eq(await fetchNotes('b0123456789ab', answer(200, NOTES)), NOTES);
  eq(asked, ['/n/b0123456789ab']);
  eq(await fetchNotes('b0123456789ab', answer(404, {})), null);
  eq(await fetchNotes('b0123456789ab', answer(200, [1, 2])), null);
  eq(await fetchNotes('b0123456789ab', answer(200, () => { throw new SyntaxError('bad'); })), null);
  eq(await fetchNotes('b0123456789ab', async () => { throw new TypeError('offline'); }), null);
  eq(await fetchNotes('../etc', answer(200, NOTES)), null);
  eq(asked.length, 4, 'a bad id is never fetched');
});

await test('the split reads like the card', () => {
  eq(splitText(NOTES.damage_split), 'Boss DPS = Hit 233,564 + Bleeding 113,650, ×1.1 culling');
  const long = `made per second from 1,234,567 damage per use x 0.38 uses a second; ${'at one stage, '.repeat(20)}end`;
  eq(splitText({ ...NOTES.damage_split, note: long }),
    `Boss DPS = Hit 233,564 + Bleeding 113,650, ×1.1 culling (${long})`, 'a long note is shown whole');
  eq(splitText({ parts: [] }), '');
  eq(splitText(null), '');
  // only hits plus damage over time get the line; with hits alone, only what changes what the number means
  eq(splitText({ parts: [{ part: 'Hit', dps: 1000 }] }), '', 'a hit alone');
  eq(splitText({ parts: [{ part: 'Hit', dps: 1000 }, { part: 'Impale', dps: 300 }] }), '', 'hit and impale');
  eq(splitText({ parts: [{ part: 'Poison', dps: 1000 }] }), '', 'damage over time alone');
  eq(splitText({ parts: [{ part: 'Hit', dps: 1000 }, { part: 'Damage over time', dps: 30 }] }),
    'Boss DPS = Hit 1,000 + Damage over time 30', 'hit and damage over time');
  eq(splitText({ parts: [{ part: 'Hit', dps: 1000 }], per_use: true, note: 'x' }),
    'Boss DPS is damage per use (damage over time not counted)', 'per use is still said');
  eq(splitText({ parts: [{ part: 'Hit', dps: 2.58 }], note: 'made per second from 7 damage per use x 0.38 uses a second' }),
    'Boss DPS: made per second from 7 damage per use x 0.38 uses a second', 'so is the per-second math');
  eq(splitText({ parts: [{ part: 'Hit', dps: 9 }], note: 'made per second from 7 per use x 1 uses a second; at one stage' }),
    'Boss DPS: made per second from 7 per use x 1 uses a second', 'only the math');
  eq(splitText({ parts: [{ part: 'Hit', dps: 9 }], note: 'at one stage, as Path of Building scores it' }), '', 'a stage note');
});

await test('notes show the reason picked, the warning, tap-to-open tags, the split and assumptions', () => {
  const box = notesElement(NOTES);
  ok(box, 'something to show');
  const texts = [...box.querySelectorAll('p:not(.pill-detail)')].map((p) => p.textContent);
  eq(texts, ['Picked: Best fully counted build', NOTES.unverified,
    'Boss DPS = Hit 233,564 + Bleeding 113,650, ×1.1 culling']);
  const tags = [...box.querySelectorAll('.engine-tags button.pill')];
  // the Unverified tag would repeat the line above it
  eq(tags.map((b) => b.textContent), ['Likely understated']);
  const detail = box.querySelector('.engine-tags .pill-detail');
  ok(tags.every((b) => b.getAttribute('aria-expanded') === 'false') && detail.hidden, 'closed until tapped');
  tags[0].click();
  eq(detail.textContent, NOTES.tags[1].text);
  const warn = notesElement({ tags: [NOTES.tags[0]] }).querySelector('button.pill');
  ok(warn.classList.contains('pill-warn') && warn.textContent === 'Unverified', 'warn tag');
  eq([...box.querySelectorAll('li')].map((li) => li.textContent), NOTES.assumptions);
});

await test('notes carry the card\'s other warnings, and a build that can\'t be played says so', () => {
  const box = notesElement({
    problems: ['uses 130 passive points of 123'],
    verify: ['it relies on a configuration condition the server flagged'],
    chosen_for_cost: 'within 5% of the best, with cheaper uniques',
    sustain_fix: 'Paying for its mana cost cost 4% of Boss DPS (10,000 -> 9,600)',
    totem_versions_note: 'Made for 5 totems: one totem deals 1,500 and it can keep up 5, as your build does.',
    as_imported: 'As imported: 9,100 Boss DPS. Under engine rules: 8,400.',
    runes_note: 'Runes: common runes at the best tier.',
    tags: [{ label: 'Mana fix', kind: 'info', text: 'Paying for its mana cost cost 4% of Boss DPS (10,000 -> 9,600).' }],
    not_modelled: [{ gem: 'Herald of Blood', lines: ['explodes', 'on kill'] }, { gem: 'x', lines: [] }, null],
    choices: ['Defensive Styles: Bait and Switch', '', 7],
    choice_passives: ["Formative Years has Path of Building's first option, Blackguard Training, as no option was "
      + "asked for (ask for one as 'Formative Years: <option>')", '', 5],
  });
  eq([...box.querySelectorAll('p:not(.pill-detail)')].map((p) => p.textContent), [
    "Can't be played as built: uses 130 passive points of 123",
    'Chosen for cost: within 5% of the best, with cheaper uniques',
    'Mana fix: Paying for its mana cost cost 4% of Boss DPS (10,000 -> 9,600)',
    'Totems: Made for 5 totems: one totem deals 1,500 and it can keep up 5, as your build does.',
    'As imported: 9,100 Boss DPS. Under engine rules: 8,400.',
    'Runes: common runes at the best tier.',
    'Verify: it relies on a configuration condition the server flagged',
    'Options chosen: Defensive Styles: Bait and Switch',
    "Choice passive: Formative Years has Path of Building's first option, Blackguard Training, as no option was "
      + "asked for (ask for one as 'Formative Years: <option>')",
  ]);
  const pob = box.querySelector('.engine-pob');
  eq(pob.firstChild.textContent, "Path of Building doesn't count some of Herald of Blood's effects.", 'one plain line');
  const pill = pob.querySelector('button.pill');
  eq(pill.textContent, 'PoB detail', 'with a PoB detail pill');
  eq(pill.getAttribute('aria-label'), 'PoB detail for Herald of Blood', 'named for its gem');
  pill.click();
  eq(pob.querySelector('.pill-detail').textContent, 'explodes; on kill', 'its lines');
  eq(box.querySelectorAll('.engine-pob').length, 1, 'a gem with no lines says nothing');
  eq(box.querySelectorAll('.engine-tags').length, 0, 'the Mana fix tag would repeat its line');
});

await test('a chosen option says what it is and does, in place of only its name', () => {
  const why = 'Bait and Switch is one of the 3 options of Defensive Styles, a Master at Arms ascendancy passive.';
  const box = notesElement({ choices: ['Defensive Styles: Bait and Switch'], choice_notes: [why, '', 7] });
  eq([...box.querySelectorAll('p')].map((p) => p.textContent), [`Passive option: ${why}`]);
});

await test('notes are text, never markup, and empty notes show nothing', () => {
  const box = notesElement({ tags: [{ label: '<img src=x onerror=alert(1)>', kind: 'warn', text: '<b>x</b>' }] });
  eq(box.querySelector('img'), null);
  eq(box.querySelector('b'), null);
  eq(box.querySelector('button.pill').textContent, '<img src=x onerror=alert(1)>');
  box.querySelector('button.pill').click();
  eq(box.querySelector('.pill-detail').textContent, '<b>x</b>');
  eq(notesElement({ tags: [{ label: 'L'.repeat(50), text: 't' }] }).querySelector('button.pill').textContent,
    `${'L'.repeat(39)}…`, 'long labels are cut');
  eq(notesElement({}), null);
  eq(notesElement(null), null);
  eq(notesElement({ tags: 'x', assumptions: [3], damage_split: { parts: 'x' } }), null);
});

await test('the main skill\'s PoB gap leaves the assumptions for one line, "likely higher" only when tagged', () => {
  const gap = "Path of Building doesn't count part of Worldcutter, so Boss DPS leaves it out: 150% more Damage per Stage";
  const tagged = notesElement({ assumptions: ['Assumes: Enemy is bleeding yes', gap], tags: [NOTES.tags[1]] });
  eq(tagged.querySelector('.engine-pob').firstChild.textContent,
    "Path of Building doesn't count some of Worldcutter's effects, so real damage is likely higher.", 'likely higher');
  eq([...tagged.querySelectorAll('li')].map((li) => li.textContent), ['Assumes: Enemy is bleeding yes'], 'not repeated');
  tagged.querySelector('.engine-pob button.pill').click();
  eq(tagged.querySelector('.engine-pob .pill-detail').textContent, '150% more Damage per Stage', 'the lines in the pill');
  const plain = notesElement({ assumptions: [gap] });
  eq(plain.querySelector('.engine-pob').firstChild.textContent,
    "Path of Building doesn't count some of Worldcutter's effects.", 'no tag: no guess');
});

await test('a runner-up\'s notes say where it stands beside the answer', () => {
  const box = notesElement({ standing: "Runner-up: 80% of the answer's Boss DPS", tags: [NOTES.tags[0]] });
  eq(box.querySelector('.engine-picked').textContent, "Runner-up: 80% of the answer's Boss DPS", 'its standing');
  eq(box.querySelector('button.pill').textContent, 'Unverified', 'and its labels');
});

await test('an imported build with skills in both weapon sets gets its Full DPS, as an estimate', () => {
  const fd = { total: 86170.4, weapon_sets: 2, skills: [{ skill: 'Boneshatter', dps: 59090, weapon_set: 2 },
    { skill: '<b>Lightning Arrow</b>', dps: 27080.4, weapon_set: 1 }] };
  const box = notesElement({ full_dps: fd });
  const line = box.querySelector('.engine-full-dps');
  eq(line.firstChild.textContent, 'Full DPS, both weapon sets: 86,170 (an estimate, as if every included skill ran all '
    + 'the time)', 'one line');
  eq(line.querySelector('button.pill').textContent, 'Full DPS detail', 'with a pill');
  line.querySelector('button.pill').click();
  eq(line.querySelector('.pill-detail').textContent, 'Boneshatter 59,090 (weapon set 2); <b>Lightning Arrow</b> 27,080 '
    + "(weapon set 1). Ranking uses Boss DPS, the main skill alone; Full DPS doesn't count the time spent swapping "
    + 'weapons.', 'each skill and its set, as text');
  eq(box.querySelector('b'), null, 'never markup');
  for (const odd of [{ ...fd, weapon_sets: 1 }, { ...fd, total: 0 }, { ...fd, total: 'x' }, 'x', null]) {
    eq(notesElement({ full_dps: odd }), null, `nothing for ${JSON.stringify(odd)}`);
  }
});

await test('pills match the card: a tinted strip, one open at a time, a gold outline, a darker box', () => {
  const strip = pillStrip([{ label: 'A', text: 'first' }, { label: 'B', text: 'second', kind: 'warn' }]);
  const host = document.createElement('div');
  host.className = 'engine-notes';
  host.append(strip);
  document.body.append(host);
  try {
    const [a, b] = [...strip.querySelectorAll('button.pill')];
    const detail = strip.querySelector('.pill-detail');
    const css = (n) => getComputedStyle(n);
    ok(css(strip).backgroundColor !== 'rgba(0, 0, 0, 0)', 'tinted strip');
    eq([a.type, a.getAttribute('aria-controls')], ['button', detail.id], 'buttons that name their box');
    a.click();
    eq(detail.textContent, 'first');
    const probe = document.createElement('span');
    probe.style.color = 'var(--accent)';
    document.body.append(probe);
    eq(css(a).borderTopColor, css(probe).color, 'gold outline');
    probe.remove();
    ok(css(a).boxShadow !== 'none', 'a ring too');
    ok(css(detail).backgroundColor !== css(strip).backgroundColor && css(detail).display !== 'none', 'a darker box');
    b.click();
    eq([a, b].map((n) => n.getAttribute('aria-expanded')), ['false', 'true'], 'one at a time');
    eq(detail.textContent, 'second');
    a.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    ok(detail.hidden && css(detail).display === 'none', 'Escape closes, from any pill on the strip');
    a.click();
    a.click();
    ok(detail.hidden, 'a second tap closes');
    ok(new Set([...document.querySelectorAll('.pill-detail')].map((d) => d.id)).size
      === document.querySelectorAll('.pill-detail').length, 'unique ids');
  } finally {
    host.remove();
  }
});

const GENERATED = 'Generated with Exalt Engine (unofficial; not affiliated with Grinding Gear Games).';

await test('a code\'s own notes lose Exalt Engine\'s boilerplate: the "Generated with" line and an empty "Why"', () => {
  // codes made before Exalt Engine stopped writing an empty "Why" heading
  eq(tidyCodeNotes(`Storm Mage\n\nWhy this breaks the game:\n\n${GENERATED}`), 'Storm Mage');
  eq(tidyCodeNotes(`Storm Mage\n\nWhy this breaks the game:\n${GENERATED}`), 'Storm Mage');
  // today's codes: the heading only comes with a reason
  eq(tidyCodeNotes(`Storm Mage\n\nWhy this breaks the game:\nChains forever.\n\n${GENERATED}`),
    'Storm Mage\n\nWhy this breaks the game:\nChains forever.');
  eq(tidyCodeNotes(`Storm Mage\n\n${GENERATED}`), 'Storm Mage');
  eq(tidyCodeNotes(GENERATED), '');
  eq(tidyCodeNotes(`  ${GENERATED}  \n`), '');
  eq(tidyCodeNotes('Why this breaks the game:'), '', 'a heading on its own');
});

await test('why a minion build has no damage number comes first, and stays beside what stops it being played', () => {
  const why = 'Not supported yet: Exalt Engine doesn\'t count companion damage.';
  const first = notesElement({ not_supported: why, picked_because: 'x' }).children[0];
  eq(first.textContent, why);
  ok(first.classList.contains('engine-warn'), 'as a warning');
  ok(notesElement({ problems: ['short'], not_supported: why }).textContent.includes(why), 'with problems');
});

await test('a player\'s own notes are kept, near-misses included; only long gaps shrink', () => {
  const own = 'Level with Spark.\n\nSwap to the staff at 40.';
  eq(tidyCodeNotes(own), own);
  eq(tidyCodeNotes('a\n\n\n\nb'), 'a\n\nb', 'long gaps shrink to one blank line');
  eq(tidyCodeNotes('Generated with Exalt Engine, then tuned by hand.'), 'Generated with Exalt Engine, then tuned by hand.');
  eq(tidyCodeNotes('Why this breaks the game: it chains.'), 'Why this breaks the game: it chains.');
  for (const bad of [undefined, null, 3, {}, []]) eq(tidyCodeNotes(bad), '', String(bad));
});

await test('one notes panel: "Important notes" when Exalt Engine has some, "Notes" for a code\'s own alone', () => {
  eq(notesPanelState(false, false), { hidden: true, title: 'Notes', codeHeading: false });
  eq(notesPanelState(false, true), { hidden: false, title: 'Notes', codeHeading: false });
  eq(notesPanelState(true, false), { hidden: false, title: 'Important notes', codeHeading: false });
  eq(notesPanelState(true, true), { hidden: false, title: 'Important notes', codeHeading: true });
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
