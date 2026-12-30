// In-browser tests for the Start wizard's card (src/exalt_engine/start_card.html). This page plays the AI app
// (the MCP Apps host): it loads the card in a frame, answers its JSON-RPC messages and sends it tool results.
// The steps and plan come from the server (fixtures/start-*.json, kept in step by tests/test_start_wizard.py).
// Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

const CARD_URL = '../../src/exalt_engine/start_card.html';
const MESSAGE = 'Start my build with the Exalt Engine wizard: ';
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

async function until(fn, label, timeout = 3000) {
  const end = Date.now() + timeout;
  for (;;) {
    const v = fn();
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${label}`);
    await sleep(10);
  }
}

const asResult = (data) => ({ content: [{ type: 'text', text: JSON.stringify(data, null, 2) }] });
const fixture = async (name) => (await fetch(`fixtures/start-${name}.json`)).json();
const STEPS = await fixture('steps');
const PLAN = await fixture('plan');
// a 1x1 WebP, so a portrait really loads
const PIXEL = 'data:image/webp;base64,UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA';
const DATA = { portraits: { Sorceress: PIXEL, Warrior: 'data:image/webp;base64,AAAA' }, skills: ['Arc', 'Spark', 'Spark of the Nova', 'Sparkling Ice'] };

/** Load the card; `answers` maps a request method (or "tools/call:<name>") to a result or a function. */
async function mount(answers = {}, { opaque = false } = {}) {
  answers = {
    'tools/call:start_card_data': (p) => asResult(p.arguments.class_name
      ? { class_name: p.arguments.class_name, portraits: { Stormweaver: PIXEL } } : DATA),
    'tools/call:start_card_choose': asResult(PLAN),
    'ui/message': {},
    ...answers,
  };
  const frame = document.createElement('iframe');
  frame.setAttribute('sandbox', opaque ? 'allow-scripts' : 'allow-scripts allow-same-origin');
  frame.style.width = '560px';
  frame.style.height = '700px';
  const messages = [];
  const host = { frame, messages };
  function onMessage(event) {
    if (event.source !== frame.contentWindow) return;
    const msg = event.data;
    messages.push(msg);
    if (msg.id === undefined || !msg.method) return;
    let answer;
    if (msg.method === 'ui/initialize') {
      answer = { protocolVersion: '2026-01-26', hostInfo: { name: 'test-host', version: '1' }, hostCapabilities: {},
        hostContext: { theme: 'light' } };
    } else {
      const key = msg.method === 'tools/call' ? `tools/call:${msg.params.name}` : msg.method;
      answer = key in answers ? answers[key] : {};
    }
    const reply = (value) => frame.contentWindow.postMessage({ jsonrpc: '2.0', id: msg.id, result: value }, '*');
    if (typeof answer === 'function') Promise.resolve(answer(msg.params)).then(reply);
    else reply(answer);
  }
  window.addEventListener('message', onMessage);
  host.close = () => {
    window.removeEventListener('message', onMessage);
    frame.remove();
  };
  host.send = (method, params) => frame.contentWindow.postMessage({ jsonrpc: '2.0', method, params }, '*');
  host.sendResult = (data) => host.send('ui/notifications/tool-result', asResult(data));
  host.find = (method) => messages.filter((m) => m.method === method);
  host.calls = (name) => messages.filter((m) => m.method === 'tools/call' && m.params.name === name);
  host.$ = (id) => host.doc.getElementById(id);
  host.visible = (id) => !host.$(id).classList.contains('hidden');
  /** The option button in a group whose text starts with `label` (or ends so: a picture's initials come first). */
  host.option = (group, label) => [...host.$(group).querySelectorAll('button')]
    .find((b) => b.textContent.startsWith(label) || b.textContent.endsWith(label));
  host.pressed = (group) => [...host.$(group).querySelectorAll('button[aria-pressed="true"]')].map((b) => b.textContent);
  document.getElementById('frames').append(frame);
  frame.src = CARD_URL;
  await until(() => host.find('ui/notifications/initialized').length, 'the initialized notification');
  host.doc = opaque ? null : frame.contentDocument;
  return host;
}

async function open(answers) {
  const h = await mount(answers);
  h.sendResult(STEPS);
  await until(() => h.visible('card') && h.visible('s-what'), 'step 1');
  return h;
}

await test('the steps fixture is what the card expects', async () => {
  eq(STEPS.wizard, 'steps', 'kind');
  eq(STEPS.steps.map((s) => s.id), ['what', 'class', 'build', 'skill', 'keep_skill', 'mode', 'start'], 'steps');
  eq(PLAN.wizard, 'plan', 'plan kind');
});

await test('a new build: class with portraits, ascendancy, a suggested skill, a kind of build, then Start', async () => {
  const h = await open();
  try {
    eq(h.$('step-label').textContent, 'Step 1 of 4', 'step label');
    eq([...h.$('what-options').children].map((b) => b.querySelector('.opt-label').textContent),
      ['Make a new build', 'Improve my build', 'Surprise me'], 'what');
    ok(h.$('next-btn').disabled && !h.visible('back-btn') && !h.visible('start-btn'), 'nothing chosen yet');
    h.option('what-options', 'Make a new build').click();
    ok(!h.$('next-btn').disabled, 'a choice lets it go on');
    h.$('next-btn').click();
    await until(() => h.visible('s-class'), 'step 2');
    eq(h.$('step-label').textContent, 'Step 2 of 4', 'step 2 label');
    eq(h.$('classes').children.length, 10, 'every class');
    await until(() => h.option('classes', 'Sorceress') && h.option('classes', 'Sorceress').querySelector('img'), 'a portrait');
    ok(h.option('classes', 'Witch').querySelector('.initials'), 'initials without one');
    ok(h.$('next-btn').disabled && !h.visible('asc-box'), 'a class first');
    h.option('classes', 'Sorceress').click();
    await until(() => h.visible('asc-box'), 'the ascendancies');
    eq(h.pressed('ascendancies'), ['?Let the AI choose'], 'the AI chooses by default');
    await until(() => h.calls('start_card_data').length === 2, 'its portraits asked for');
    eq(h.calls('start_card_data').map((m) => m.params.arguments), [{}, { class_name: 'Sorceress' }], 'once each');
    await until(() => h.option('ascendancies', 'Stormweaver').querySelector('img'), 'its portrait');
    h.option('ascendancies', 'Stormweaver').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-skill'), 'step 3');
    h.$('skill').value = 'spa';
    h.$('skill').dispatchEvent(new Event('input'));
    await until(() => h.visible('skill-list'), 'suggestions');
    eq([...h.$('skill-list').children].map((b) => b.textContent), ['Spark', 'Spark of the Nova', 'Sparkling Ice'], 'starting with it first');
    h.option('skill-list', 'Spark').focus();
    h.option('skill-list', 'Spark').click();
    eq(h.$('skill').value, 'Spark', 'picked');
    eq(h.doc.activeElement.id, 'skill', 'the focus back in the box');
    ok(!h.visible('skill-list'), 'no more suggestions once it matches');
    h.$('next-btn').click();
    await until(() => h.visible('s-mode') && h.visible('s-start'), 'step 4');
    ok(h.visible('start-btn') && !h.visible('next-btn'), 'Start');
    const offMeta = h.option('mode-options', 'Something few people play');
    ok(offMeta.querySelector('.opt-needs').textContent.includes('poe.ninja'), 'what it needs');
    eq(h.pressed('mode-options').map((t) => t.split('The')[0]), ['Strongest build, meta or not'], 'the default');
    offMeta.click();
    eq([...h.$('summary').children].map((li) => li.textContent),
      ['Sorceress (Stormweaver)', 'Main skill: Spark', 'Something few people play'], 'the summary');
    h.$('start-btn').click();
    const msg = await until(() => h.find('ui/message')[0], 'the message');
    eq(h.calls('start_card_choose')[0].params.arguments,
      { what: 'new', class_name: 'Sorceress', ascendancy: 'Stormweaver', skill: 'Spark', mode: 'off-meta' }, 'checked first');
    eq(msg.params.content[0].text, `${MESSAGE}${PLAN.chosen}.\n(Call start_wizard with ${JSON.stringify(PLAN.call)} and follow its plan.)`, 'a short message');
    eq(msg.params.role, 'user', 'as the user');
    await until(() => h.$('action-status').textContent === 'Sent: the AI is starting your build.', 'said');
    ok(h.$('start-btn').disabled && h.$('back-btn').disabled, 'once');
    ok([...h.$('card').querySelectorAll('section button')].every((b) => b.disabled), 'choices locked');
    h.$('start-btn').click();
    await sleep(100);
    eq(h.find('ui/message').length, 1, 'sent once');
  } finally {
    h.close();
  }
});

await test('improve: the pasted build and keep-or-change go to start_wizard', async () => {
  const h = await open();
  try {
    h.option('what-options', 'Improve my build').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-build'), 'your build');
    ok(h.$('next-btn').disabled, 'needs the build');
    const code = 'eNrtWV1v2zYU' + 'A'.repeat(200);
    h.$('own').value = code;
    h.$('own').dispatchEvent(new Event('input'));
    ok(!h.$('next-btn').disabled, 'then goes on');
    h.$('next-btn').click();
    await until(() => h.visible('s-keep'), 'keep or change');
    eq(h.pressed('keep-options').map((t) => t.split('Change')[0]), ['Keep my main skill'], 'keep by default');
    h.option('keep-options', 'Change anything').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-start') && !h.visible('s-mode'), 'step 4 (no kind of build)');
    eq([...h.$('summary').children].map((li) => li.textContent),
      ['Improve my build', 'Your build: the pasted Path of Building code', 'Change anything'], 'summary');
    h.$('start-btn').click();
    await until(() => h.find('ui/message').length, 'the message');
    eq(h.calls('start_card_choose')[0].params.arguments, { what: 'improve', build: code, keep_skill: false }, 'the answers');
  } finally {
    h.close();
  }
});

await test('the message names only the plan the server kept, never what the player wrote', async () => {
  const kept = { wizard: 'plan', chosen: 'improve my build (as I described it), keep my main skill',
    call: { plan_id: 'w0123456789ab' }, plan: '...' };
  const h = await open({ 'tools/call:start_card_choose': asResult(kept) });
  try {
    h.option('what-options', 'Improve my build').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-build'), 'your build');
    h.$('own').value = 'Spark "Storm" Stormweaver, level 80';
    h.$('own').dispatchEvent(new Event('input'));
    h.$('next-btn').click();
    await until(() => h.visible('s-keep'), 'keep or change');
    h.$('next-btn').click();
    await until(() => h.visible('s-start'), 'step 4');
    h.$('start-btn').click();
    const msg = await until(() => h.find('ui/message')[0], 'the message');
    eq(msg.params.content[0].text, `${MESSAGE}${kept.chosen}.\n(Call start_wizard with {"plan_id":"w0123456789ab"} and follow its plan.)`, 'the message');
    eq(h.calls('start_wizard').length, 0, 'the card never answers start_wizard itself');
  } finally {
    h.close();
  }
  // a plan without a proper id isn't sent on
  for (const call of [{ what: 'surprise' }, { plan_id: 'x"; drop' }, { plan_id: 'w0123456789ab', what: 'new' }]) {
    const other = await open({ 'tools/call:start_card_choose': asResult({ ...kept, call }) });
    try {
      other.option('what-options', 'Surprise me').click();
      other.$('next-btn').click();
      await until(() => other.visible('s-start'), 'the last step');
      other.$('start-btn').click();
      const sent = await until(() => other.find('ui/message')[0] || (other.$('action-status').textContent.startsWith('Could not start') && 'no'), 'the outcome');
      if (call.plan_id === 'w0123456789ab') eq(sent.params.content[0].text.includes('{"plan_id":"w0123456789ab"}'), true, 'only the id');
      else eq(sent, 'no', `not sent for ${JSON.stringify(call)}`);
    } finally {
      other.close();
    }
  }
});

await test('the summary names a pasted code, and shows a description', async () => {
  const code = 'eNrtWV1v2zYU' + 'A'.repeat(200);
  for (const [own, line] of [
    [`here it is, it feels slow:\n${code}`, 'Your build: the pasted Path of Building code'],
    [code.match(/.{1,76}/g).join('\n'), 'Your build: the pasted Path of Building code'],
    ['<?xml version="1.0"?><PathOfBuilding2/>', 'Your build: the pasted Path of Building code'],
    ['Spark Stormweaver at level 80 with Archmage and Elemental Equilibrium', 'Your build: Spark Stormweaver at level 80 with Archmage and Elemental Equilibrium'],
  ]) {
    const h = await open();
    try {
      h.option('what-options', 'Improve my build').click();
      h.$('next-btn').click();
      await until(() => h.visible('s-build'), 'your build');
      h.$('own').value = own;
      h.$('own').dispatchEvent(new Event('input'));
      h.$('next-btn').click();
      h.$('next-btn').click();
      await until(() => h.visible('s-start'), 'step 4');
      eq([...h.$('summary').children][1].textContent, line, own.slice(0, 20));
    } finally {
      h.close();
    }
  }
});

await test('the keyboard focus stays on a chosen option and moves to each new step\'s question', async () => {
  const h = await open();
  try {
    const opt = h.option('what-options', 'Make a new build');
    opt.focus();
    opt.click();
    const active = () => h.doc.activeElement;
    ok(active() !== opt && active().dataset.key === 'what:new', 'the same option, drawn again');
    h.$('next-btn').click();
    await until(() => h.visible('s-class'), 'step 2');
    eq(active().id, 'q-class', 'the question');
    h.option('classes', 'Monk').focus();
    h.option('classes', 'Monk').click();
    eq(active().dataset.key, 'class:Monk', 'the class');
    h.$('back-btn').click();
    await until(() => h.visible('s-what'), 'back');
    eq(active().id, 'q-what', 'the first question');
  } finally {
    h.close();
  }
});

await test('Surprise me goes to the last step, and Back returns to the first', async () => {
  const h = await open();
  try {
    h.option('what-options', 'Surprise me').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-start'), 'the last step');
    eq(h.$('step-label').textContent, 'Step 4 of 4', 'step 4');
    eq([...h.$('summary').children].map((li) => li.textContent), ['Surprise me'], 'summary');
    h.$('back-btn').click();
    await until(() => h.visible('s-what'), 'back');
    eq(h.pressed('what-options').map((t) => t.split('The AI')[0]), ['Surprise me'], 'still chosen');
    h.$('next-btn').click();
    await until(() => h.visible('s-start'), 'again');
    h.$('start-btn').click();
    await until(() => h.find('ui/message').length, 'the message');
    eq(h.calls('start_card_choose')[0].params.arguments, { what: 'surprise' }, 'the answer');
  } finally {
    h.close();
  }
});

await test('Back keeps the choices; another class forgets the ascendancy; the AI can choose the skill', async () => {
  const h = await open();
  try {
    h.option('what-options', 'Make a new build').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-class'), 'step 2');
    h.option('classes', 'Sorceress').click();
    await until(() => h.option('ascendancies', 'Stormweaver'), 'ascendancies');
    h.option('ascendancies', 'Stormweaver').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-skill'), 'step 3');
    h.$('back-btn').click();
    await until(() => h.visible('s-class'), 'back to 2');
    ok(h.option('classes', 'Sorceress').getAttribute('aria-pressed') === 'true' && h.pressed('classes').length === 1, 'class kept');
    eq(h.pressed('ascendancies').length, 1, 'one ascendancy');
    ok(h.pressed('ascendancies')[0].endsWith('Stormweaver'), 'ascendancy kept');
    h.option('classes', 'Warrior').click();
    await until(() => h.pressed('ascendancies')[0] === '?Let the AI choose', 'its own ascendancy is the AI\'s again');
    await until(() => h.option('classes', 'Warrior').querySelector('.initials'), 'a picture that fails to load gives initials');
    h.option('classes', 'Sorceress').click(); // and isn't tried again on the next drawing
    h.option('classes', 'Warrior').click();
    ok(h.option('classes', 'Warrior').querySelector('.initials') && !h.option('classes', 'Warrior').querySelector('img'), 'still initials');
    h.$('next-btn').click();
    await until(() => h.visible('s-skill'), 'step 3');
    h.$('skill').value = 'Arc';
    h.$('skill').dispatchEvent(new Event('input'));
    h.$('skill-ai').click();
    eq(h.$('skill').value, '', 'cleared');
    eq(h.$('skill-ai').getAttribute('aria-pressed'), 'true', 'pressed');
    h.$('next-btn').click();
    await until(() => h.visible('s-start'), 'step 4');
    eq([...h.$('summary').children].map((li) => li.textContent),
      ['Warrior (ascendancy left to the AI)', 'Main skill left to the AI', 'Strongest build, meta or not'], 'summary');
    h.$('start-btn').click();
    await until(() => h.find('ui/message').length, 'the message');
    eq(h.calls('start_card_choose')[0].params.arguments, { what: 'new', class_name: 'Warrior', mode: 'open' }, 'left to the AI');
  } finally {
    h.close();
  }
});

await test('a refused start says why and can be tried again; a refused message too', async () => {
  let refuse = true;
  const h = await open({
    'tools/call:start_card_choose': () => (refuse
      ? { isError: true, content: [{ type: 'text', text: 'Stormweaver isn\'t a Warrior ascendancy' }] } : asResult(PLAN)),
    'ui/message': () => ({ isError: true }),
  });
  try {
    h.option('what-options', 'Surprise me').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-start'), 'the last step');
    h.$('start-btn').click();
    await until(() => h.$('action-status').textContent.startsWith('Could not start: Stormweaver'), 'the error');
    ok(h.$('action-status').classList.contains('error') && !h.$('start-btn').disabled, 'Start again');
    eq(h.find('ui/message').length, 0, 'nothing sent');
    refuse = false;
    h.$('start-btn').click();
    await until(() => h.$('action-status').textContent === 'Could not start: the app did not accept the message', 'the app said no');
    ok(!h.$('start-btn').disabled, 'still usable');
  } finally {
    h.close();
  }
});

await test('the version line shows on every step, as text, and only when the server sends one', async () => {
  const h = await open();
  try {
    await until(() => h.visible('version'), 'the version line');
    eq(h.$('version').textContent, 'Exalt Engine 0.1.4, up to date', 'wording');
    h.option('what-options', 'Make a new build').click();
    h.$('next-btn').click();
    ok(h.visible('version'), 'still there on step 2');
    h.sendResult({ ...STEPS, version_line: undefined });
    await until(() => !h.visible('version'), 'no line from an older server');
    h.sendResult({ ...STEPS, version_line: '<b>x</b>' });
    await until(() => h.visible('version'), 'the line again');
    eq([h.$('version').textContent, h.$('version').children.length], ['<b>x</b>', 0], 'text only');
  } finally {
    h.close();
  }
});

await test('a link opens the Start a build page on this computer\'s viewer', async () => {
  const h = await open({ 'tools/call:start_card_data': (p) => asResult(p.arguments.class_name ? { portraits: {} }
    : { ...DATA, start_url: 'http://127.0.0.1:47615/start.html' }) });
  try {
    await until(() => h.visible('start-page'), 'the link');
    eq(h.$('start-page').textContent, 'Or build your prompt here, on the Start a build page.', 'wording');
    h.$('start-page-btn').click();
    const link = await until(() => h.find('ui/open-link')[0], 'open-link');
    eq(link.params.url, 'http://127.0.0.1:47615/start.html', 'the local page');
  } finally {
    h.close();
  }
  // none without a local viewer, and never another address
  for (const startUrl of [null, 'https://example.com/start.html', 'http://127.0.0.1:47615/b/b0000000000a1']) {
    const other = await open({ 'tools/call:start_card_data': asResult({ ...DATA, start_url: startUrl }) });
    try {
      await until(() => other.calls('start_card_data').length, 'the data call');
      await sleep(100);
      ok(!other.visible('start-page'), `no link for ${startUrl}`);
    } finally {
      other.close();
    }
  }
});

await test('a missing data call leaves initials and free typing', async () => {
  const h = await open({ 'tools/call:start_card_data': { isError: true, content: [{ type: 'text', text: 'no' }] } });
  try {
    h.option('what-options', 'Make a new build').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-class'), 'step 2');
    ok([...h.$('classes').children].every((b) => b.querySelector('.initials')), 'initials');
    h.option('classes', 'Monk').click();
    h.$('next-btn').click();
    await until(() => h.visible('s-skill'), 'step 3');
    h.$('skill').value = 'Spa';
    h.$('skill').dispatchEvent(new Event('input'));
    await sleep(50);
    ok(!h.visible('skill-list'), 'no suggestions');
    ok(!h.$('next-btn').disabled, 'a typed skill is fine');
  } finally {
    h.close();
  }
});

await test('the AI\'s own call for the plan shows what is starting, not the steps again', async () => {
  const h = await mount();
  try {
    h.sendResult(PLAN);
    await until(() => h.$('status').textContent === `Starting: ${PLAN.chosen}.`, 'the line');
    ok(!h.visible('card'), 'no steps');
    h.sendResult({ wizard: 'steps', steps: [] });
    await until(() => h.$('status').textContent === 'This result has no steps to show.', 'an empty one');
  } finally {
    h.close();
  }
});

await test('text from the server is shown as text', async () => {
  const h = await mount();
  try {
    const steps = JSON.parse(JSON.stringify(STEPS));
    steps.steps[0].options[0].label = '<img src=x onerror=alert(1)>';
    h.sendResult(steps);
    await until(() => h.visible('s-what'), 'step 1');
    ok(h.$('what-options').textContent.includes('<img src=x'), 'as text');
    eq(h.$('what-options').querySelectorAll('img').length, 0, 'no element');
  } finally {
    h.close();
  }
});

await test('works from another origin, as in real AI apps (handshake, size)', async () => {
  const h = await mount({}, { opaque: true });
  try {
    h.sendResult(STEPS);
    await until(() => h.find('ui/notifications/size-changed').some((m) => m.params.height > 150), 'the card size');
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
