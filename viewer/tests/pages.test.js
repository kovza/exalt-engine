// In-browser tests for the real pages: index.html and start.html are loaded in a frame at desktop width.
// Covers the header tabs (My Saved Builds is grayed out until a build is saved), the stat layout, the
// point badges, the notes panel, the About and disclaimer footer and the prompt's Expand button.
// Open viewer/tests/pages.html from a local server. Sets document.title to "PASS" or "FAIL".

import { STORAGE_KEY } from '../js/library.js';
import { updateSavedTab } from '../js/nav.js';
import { base64ToBytes, inflateZlib, pointBadges, statGroups } from '../js/pob.js';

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

async function until(fn, label, timeout = 10000) {
  const end = Date.now() + timeout;
  for (;;) {
    let v;
    try {
      v = fn();
    } catch {
      v = null;
    }
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${label}`);
    await sleep(20);
  }
}

const frame = document.createElement('iframe');
frame.title = 'page under test';
frame.style.width = '1400px';
frame.style.height = '900px';
frame.style.border = '0';
document.body.append(frame);

async function open(url) {
  frame.src = 'about:blank';
  await until(() => frame.contentDocument && frame.contentDocument.URL === 'about:blank', 'blank frame');
  frame.src = url;
  return until(() => {
    const d = frame.contentDocument;
    return d && d.readyState === 'complete' && d.URL.includes(url.replace('../', '/')) && d;
  }, url);
}

const tab = (doc) => doc.getElementById('nav-builds');
const columns = (el) => getComputedStyle(el).gridTemplateColumns.split(' ').length;

function tabState(doc) {
  const t = tab(doc);
  const count = t.querySelector('.app-tab-count');
  return {
    disabled: t.getAttribute('aria-disabled') === 'true',
    tabindex: t.getAttribute('tabindex'),
    count: count.hidden ? '' : count.textContent,
    clickable: getComputedStyle(t).pointerEvents !== 'none',
  };
}

// The sample code with other notes saved in it (the text must be plain: it goes into the XML as is).
async function codeWithNotes(base, notes) {
  const xml = new TextDecoder().decode(await inflateZlib(base64ToBytes(base)));
  if (!/<Notes>[\s\S]*?<\/Notes>/.test(xml)) throw new Error('the sample code has no <Notes> to fill');
  const changed = xml.replace(/<Notes>[\s\S]*?<\/Notes>/, `<Notes>${notes}</Notes>`);
  const packed = new Blob([changed]).stream().pipeThrough(new CompressionStream('deflate'));
  const bytes = new Uint8Array(await new Response(packed).arrayBuffer());
  let bin = '';
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

const GENERATED = 'Generated with Exalt Engine (unofficial; not affiliated with Grinding Gear Games).';

const saved = localStorage.getItem(STORAGE_KEY);
localStorage.removeItem(STORAGE_KEY);
const code = (await (await fetch('fixtures/sample-pob-code.txt')).text()).trim();

try {
  await test('updateSavedTab grays the tab out with no builds and shows the count otherwise', () => {
    const a = document.createElement('a');
    a.innerHTML = 'My Saved Builds <span class="app-tab-count" hidden></span>';
    const badge = a.querySelector('.app-tab-count');
    for (const n of [0, -1, 1.5, NaN, undefined, null]) {
      updateSavedTab(a, n);
      eq([a.getAttribute('aria-disabled'), a.getAttribute('tabindex'), badge.hidden], ['true', '-1', true], String(n));
    }
    updateSavedTab(a, 3);
    eq([a.hasAttribute('aria-disabled'), a.hasAttribute('tabindex'), badge.hidden, badge.textContent], [false, false, false, '3']);
    updateSavedTab(a, 0);
    eq([a.getAttribute('aria-disabled'), badge.hidden, badge.textContent], ['true', true, '']);
    updateSavedTab(null, 2); // no tab on the page: nothing to do
  });

  await test('statGroups: the first big stat leads, resistances go to their own column', () => {
    const list = [
      { kind: 'big', label: 'DPS' },
      { kind: 'big', label: 'Hit' },
      { kind: 'normal', label: 'Life' },
      { kind: 'resist', label: 'Fire' },
      { kind: 'resist', label: 'Cold' },
    ];
    const g = statGroups(list);
    eq(g.hero.label, 'DPS');
    eq(g.tiles.map((s) => s.label), ['Hit', 'Life']);
    eq(g.resists.map((s) => s.label), ['Fire', 'Cold']);
    eq(statGroups(null), { hero: null, tiles: [], resists: [] });
  });

  await test('pointBadges use the real counts and say nothing when they are unknown', () => {
    eq(pointBadges(92, 9), ['92 Passive Pts', '9 Ascendancy Pts']);
    eq(pointBadges(1, 0), ['1 Passive Pt', '0 Ascendancy Pts']);
    eq(pointBadges(undefined, 2), []);
    eq(pointBadges(-1, 2), []);
    eq(pointBadges(3.5, 2), []);
  });

  await test('with nothing saved, My Saved Builds is grayed out on both pages', async () => {
    for (const page of ['../start.html', '../index.html']) {
      const doc = await open(page);
      await until(() => tab(doc).getAttribute('aria-disabled') === 'true', `${page} tab disabled`);
      eq(tabState(doc), { disabled: true, tabindex: '-1', count: '', clickable: false }, page);
      eq(tab(doc).textContent.trim(), 'My Saved Builds');
    }
  });

  await test('a bare visit to My Saved Builds shows the empty list', async () => {
    const doc = await open('../index.html?view=builds');
    await until(() => doc.body.classList.contains('view-builds'), 'builds view');
    ok(doc.getElementById('library').open && doc.getElementById('library').offsetParent, 'library shown');
    ok(!doc.querySelector('.input-panel').offsetParent, 'input panel hidden');
    eq(tab(doc).getAttribute('aria-current'), 'page');
  });

  let doc;
  await test('a build shows the DPS tile, four columns of stats and the resistances beside them', async () => {
    doc = await open(`../index.html#build=${code}`);
    const split = await until(() => doc.querySelector('#stats .stats-split'), 'stats');
    eq(getComputedStyle(doc.querySelector('main')).maxWidth, '1400px', 'page width');
    eq(columns(split), 3, 'split');
    ok(split.firstElementChild.classList.contains('stat-big'), 'DPS tile first');
    eq(columns(split.querySelector('.stats-tiles')), 4, 'tiles');
    const res = split.querySelector('.stats-res');
    eq(res.querySelector('.stats-res-title').textContent, 'Resistances');
    ok([...res.querySelectorAll('.stat')].every((s) => s.classList.contains('stat-resist')), 'only resistances');
    ok(res.querySelectorAll('.stat').length >= 4, 'four resistances');
  });

  await test('the point badges match the tree\'s counts', async () => {
    const box = await until(() => !doc.getElementById('build-points').hidden && doc.getElementById('build-points'), 'badges');
    const counts = doc.getElementById('alloc-counts').textContent.match(/\d+/g);
    eq([...box.children].map((b) => b.textContent), [`${counts[0]} Passive Pts`, `${counts[1]} Ascendancy Pts`]);
    ok(box.lastElementChild.classList.contains('points-asc'), 'ascendancy badge');
  });

  await test('one collapsible notes panel, hidden for a code without notes; About and disclaimer close the page', () => {
    const panel = doc.getElementById('engine-panel');
    eq(panel.tagName, 'DETAILS');
    ok(panel.open, 'open by default');
    ok(panel.hidden && !panel.offsetParent, 'no notes, no panel');
    ok(panel.contains(doc.getElementById('notes')), 'the code\'s own notes live in the same panel');
    eq(doc.querySelectorAll('#notes-panel, .about').length, 0, 'no separate Notes or About panel');
    const disclaimer = doc.querySelector('.disclaimer');
    eq(disclaimer.querySelector('.disclaimer-title').textContent, 'About and disclaimer');
    ok(/open-source helper/.test(disclaimer.textContent), 'what Exalt Engine is');
    ok(/nothing is uploaded/.test(disclaimer.textContent), 'nothing is uploaded');
    ok(/not affiliated with or endorsed by Grinding Gear Games/.test(disclaimer.textContent), 'disclaimer text');
    const address = disclaimer.querySelector('.site-address');
    eq(address.textContent, 'exaltengine.com');
    eq([...address.querySelectorAll('a')].map((a) => a.getAttribute('href')), ['https://exaltengine.com/'], 'a link to the live site');
    eq(disclaimer.lastElementChild, address, 'the address comes last');
  });

  await test('without icons (the shipped data/icons.json, as on the public site) every gem keeps its plain dot', async () => {
    const gems = await until(() => doc.querySelectorAll('#skills li.gem').length && doc.querySelectorAll('#skills li.gem'), 'gems');
    await sleep(100); // data/icons.json has loaded and the skills were drawn again
    ok([...gems].every((li) => li.firstElementChild.className === 'gem-dot'), 'a plain dot before every gem');
    eq(doc.querySelectorAll('#skills .gem-icon, #skills .skill-head-icon, #skills .gem-dot[class*="gem-dot-"]').length, 0,
      'no icons and no colours without data');
    ok(doc.getElementById('portrait-credit').hidden, 'no art, no art credit');
  });

  await test('saving a build turns the tab on, and the tab opens the saved list', async () => {
    doc.getElementById('save-btn').click();
    await until(() => !tabState(doc).disabled, 'tab enabled');
    eq(tabState(doc), { disabled: false, tabindex: null, count: '1', clickable: true });
    tab(doc).click();
    await until(() => doc.body.classList.contains('view-builds'), 'builds view');
    eq(new URL(doc.URL).searchParams.get('view'), 'builds');
    ok(doc.getElementById('library').offsetParent, 'library shown');
    ok(!doc.getElementById('build').offsetParent, 'build hidden');
    eq(tab(doc).getAttribute('aria-current'), 'page');
    doc.querySelector('.app-tab-viewer').click();
    await until(() => !doc.body.classList.contains('view-builds'), 'viewer again');
    eq(new URL(doc.URL).searchParams.get('view'), null);
  });

  await test('a code\'s own notes show under a plain "Notes", without Exalt Engine\'s boilerplate', async () => {
    const own = 'Storm Mage\n\nLevel with Spark.';
    const page = await open(`../index.html#build=${await codeWithNotes(code, `${own}\n\n${GENERATED}`)}`);
    const panel = await until(() => !page.getElementById('engine-panel').hidden && page.getElementById('engine-panel'), 'panel');
    ok(panel.offsetParent, 'shown');
    eq(panel.querySelector('summary').textContent.trim(), 'Notes');
    eq(page.getElementById('notes').textContent, own);
    ok(page.getElementById('code-notes-title').hidden, 'no sub-heading without Exalt Engine\'s notes');
    ok(!page.getElementById('code-notes').hidden, 'notes shown');
  });

  await test('a code whose notes are only Exalt Engine\'s boilerplate shows no notes panel', async () => {
    const page = await open(`../index.html#build=${await codeWithNotes(code, `Why this breaks the game:\n\n${GENERATED}`)}`);
    await until(() => page.querySelector('#stats .stats-split'), 'build shown');
    await sleep(100);
    ok(page.getElementById('engine-panel').hidden, 'panel hidden');
    eq(page.getElementById('notes').textContent, '');
  });

  await test('Start a build counts the saved builds too', async () => {
    const start = await open('../start.html');
    await until(() => !tabState(start).disabled, 'tab enabled');
    eq(tabState(start).count, '1');
  });

  await test('Expand opens the whole prompt and Collapse puts it back; Open Viewer goes to the viewer', async () => {
    const start = frame.contentDocument;
    const btn = start.getElementById('expand-btn');
    const preview = start.getElementById('prompt-preview');
    const before = preview.getBoundingClientRect().height;
    eq([btn.textContent, btn.getAttribute('aria-expanded')], ['Expand', 'false']);
    btn.click();
    eq([btn.textContent, btn.getAttribute('aria-expanded')], ['Collapse', 'true']);
    ok(preview.classList.contains('is-expanded'), 'expanded');
    ok(preview.getBoundingClientRect().height >= before, 'not smaller');
    ok(preview.scrollHeight <= preview.clientHeight + 2, 'the whole prompt shows');
    btn.click();
    eq([btn.textContent, btn.getAttribute('aria-expanded')], ['Expand', 'false']);
    eq(Math.round(preview.getBoundingClientRect().height), Math.round(before));
    const link = start.getElementById('open-viewer-link');
    eq([link.getAttribute('href'), link.textContent.trim()], ['index.html', 'Already have a PoB code? Open Viewer']);
  });

  await test('Open is the default kind of build, and the notes box hints at what to ask for', () => {
    const start = frame.contentDocument;
    eq(start.getElementById('note-input').placeholder, 'e.g. Hardcore, budget gear, no minions');
    const modes = [...start.querySelectorAll('#mode-options input')];
    eq(modes.map((m) => m.value), ['open', 'off-meta', 'refine-meta', 'improve']);
    eq(modes.filter((m) => m.checked).map((m) => m.value), ['open']);
    ok(start.getElementById('prompt-preview').value.includes('mode="open"'), 'the prompt runs open');
    eq(columns(start.getElementById('mode-options')), 2, 'four kinds in two columns');
  });

  await test('Surprise me is one more class card: it picks nothing and the AI chooses the class, ascendancy and skill',
    async () => {
      const start = frame.contentDocument;
      const preview = start.getElementById('prompt-preview');
      const grid = start.getElementById('class-options');
      const classes = () => [...grid.querySelectorAll('input:not(#surprise-choice)')];
      await until(() => classes().length, 'classes loaded'); // Surprise me is there before them
      const choice = start.getElementById('surprise-choice');
      const card = choice.closest('label');
      ok(card.parentElement === grid && card === grid.firstElementChild, 'in step 1, first');
      eq(Math.round(card.getBoundingClientRect().width), Math.round(classes()[0].closest('label').getBoundingClientRect()
        .width), 'the size of a class card');
      eq(card.querySelector('.start-card-name').textContent, 'Surprise me');
      classes()[0].click(); // the user had picked a class, ascendancy and skill
      start.querySelector('#asc-options input:not([value=""])').click();
      const skill = start.getElementById('skill-input');
      skill.value = 'Arc';
      skill.dispatchEvent(new Event('input'));
      start.querySelector('#mode-options input[value="off-meta"]').click();
      card.click();
      ok(choice.checked, 'Surprise me is picked');
      const hint = start.getElementById('asc-hint');
      eq([hint.hidden, hint.textContent], [false, 'The AI picks this too.'], 'step 2 says the AI picks it');
      eq(classes().filter((c) => c.checked).length, 0, 'no class is picked');
      eq(start.querySelectorAll('#asc-options input:checked').length, 0, 'nor an ascendancy');
      eq(skill.value, '', 'nor a skill');
      const asc = start.getElementById('asc-panel');
      ok(!asc.classList.contains('is-unused') && !asc.querySelector('fieldset').disabled, 'nothing is locked');
      ok(!start.getElementById('skill-field').hidden, 'or hidden');
      for (const panel of [start.getElementById('class-panel'), asc]) {
        ok(!panel.classList.contains('is-unused'), 'or resting');
        eq(getComputedStyle(panel.querySelector('fieldset')).opacity, '1', 'or dimmed');
      }
      ok(start.querySelector('#class-panel .start-unused').hidden, 'and no "Not needed" line');
      ok(preview.value.startsWith('Surprise me: use the Exalt Engine tools to design an unusual but genuinely strong '
        + 'Path of Exile 2 build. Choose the class, ascendancy and main skill yourself'), 'the AI chooses');
      ok(preview.value.includes('mode="off-meta"'), 'the kind of build stays the one picked');
      classes()[1].click(); // picking a class switches it off, like picking another class
      ok(!choice.checked && classes()[1].checked, 'a class instead');
      ok(preview.value.startsWith('Use the Exalt Engine tools to design a high-damage'), 'back to the usual wording');
      card.click(); // and back to nothing picked
      eq(classes().filter((c) => c.checked).length, 0);
      skill.value = 'Spark'; // the user's own skill is a choice too
      skill.dispatchEvent(new Event('input'));
      ok(!choice.checked && preview.value.includes('built around Spark'), 'a named skill');
      eq([hint.hidden, hint.textContent], [false, 'Pick a class first.'], 'no class and no surprise');
      skill.value = '';
      skill.dispatchEvent(new Event('input'));
      start.querySelector('#mode-options input[value="open"]').click();
      classes()[0].click();
    });

  await test('without skill icons (the shipped data/icons.json, as on the public site) the main skill is a plain box', async () => {
    const start = frame.contentDocument;
    const skill = start.getElementById('skill-input');
    await until(() => frame.contentWindow.performance.getEntriesByType('resource')
      .some((e) => e.name.endsWith('/data/icons.json') && e.responseEnd > 0), 'data/icons.json loaded');
    await sleep(50); // and handled
    eq([skill.getAttribute('role'), skill.getAttribute('aria-expanded'), skill.parentElement.className],
      [null, null, 'skill-box'], 'no suggestions attached');
    skill.value = 'Sp';
    skill.dispatchEvent(new Event('input'));
    eq(start.querySelectorAll('.skill-suggestions, .skill-box-icon, #skill-field img').length, 0, 'no list and no icon');
    eq(skill.getBoundingClientRect().width, skill.parentElement.getBoundingClientRect().width, 'the full width, as before');
    skill.value = '';
    skill.dispatchEvent(new Event('input'));
  });

  await test('Improving a specific build opens Your build, rests the class steps and needs the build to copy', async () => {
    const start = frame.contentDocument;
    const preview = start.getElementById('prompt-preview');
    const panel = start.getElementById('own-panel');
    ok(panel.hidden, 'closed at first');
    start.querySelector('#mode-options input[value="improve"]').click();
    ok(!panel.hidden && panel.getBoundingClientRect().height > 0, 'Your build opens');
    ok(start.getElementById('class-panel').classList.contains('is-unused'), 'the class step rests');
    ok(start.querySelector('#class-panel fieldset').disabled && start.querySelector('#asc-panel fieldset').disabled,
      'its choices are off');
    ok(start.getElementById('skill-field').hidden && start.getElementById('surprise-choice').matches(':disabled'),
      'no main skill or surprise: the build gives them');
    ok(start.getElementById('asc-hint').hidden, 'no "Pick a class first" beside "Not needed"');
    eq(start.getElementById('own-title').textContent, '4. Your build');
    eq(start.getElementById('details-num').textContent, '5.', 'the steps stay numbered');
    eq(start.getElementById('prompt-num').textContent, '6.');
    eq([...start.querySelectorAll('#keep-options .start-card-name')].map((n) => n.textContent),
      ['Keep my main skill', 'Change anything']);
    start.getElementById('copy-btn').click();
    eq(start.getElementById('copy-status').textContent, 'Paste your build\'s PoB code or describe it first.');
    const own = start.getElementById('own-input');
    own.value = code;
    own.dispatchEvent(new Event('input'));
    ok(preview.value.startsWith('Use the Exalt Engine tools to improve my Path of Exile 2 build.'), 'improve wording');
    ok(preview.value.endsWith(`My build's Path of Building code:\n${code.replace(/\s+/g, '')}`), 'the code at the end');
    ok(preview.value.includes('Keep my main skill (keep_skill=true)'), 'keep the skill by default');
    start.querySelector('#keep-options input[value="change"]').click();
    ok(preview.value.includes('Change anything (keep_skill=false)'), 'change anything');
    start.getElementById('copy-btn').click();
    await until(() => start.getElementById('copy-status').textContent, 'copied or selected');
    ok(!start.getElementById('copy-status').textContent.startsWith('Paste'), 'copies once the build is there');
    start.querySelector('#mode-options input[value="open"]').click();
    ok(panel.hidden && !start.getElementById('class-panel').classList.contains('is-unused'), 'back to the class steps');
    ok(!start.getElementById('surprise-choice').matches(':disabled') && !start.getElementById('skill-field').hidden,
      'all back');
    eq(start.getElementById('details-num').textContent, '4.');
    eq(start.getElementById('prompt-num').textContent, '5.');
  });
} finally {
  if (saved === null) localStorage.removeItem(STORAGE_KEY);
  else localStorage.setItem(STORAGE_KEY, saved);
  frame.remove();
}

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
