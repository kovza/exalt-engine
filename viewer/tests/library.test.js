// In-browser tests for library.js ("My builds" storage), using a fake Storage object.
// Sets document.title to "PASS" or "FAIL" so headless runs can check the outcome.

import {
  STORAGE_KEY,
  MAX_BUILDS,
  MAX_NAME_CHARS,
  MAX_CODE_LENGTH,
  MESSAGES,
  browserStorage,
  loadBuilds,
  saveBuilds,
  addBuild,
  renameBuild,
  removeBuild,
  validateEntry,
  validateLibrary,
  summarizeBuild,
  findByCode,
} from '../js/library.js';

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

/** Minimal Storage stand-in. quotaChars limits the total stored characters like a real quota. */
class FakeStorage {
  constructor({ data = {}, quotaChars = Infinity, getError = null, setError = null } = {}) {
    this.map = new Map(Object.entries(data));
    this.quotaChars = quotaChars;
    this.getError = getError;
    this.setError = setError;
    this.writes = 0;
  }
  getItem(k) {
    if (this.getError) throw this.getError;
    return this.map.has(k) ? this.map.get(k) : null;
  }
  setItem(k, v) {
    if (this.setError) throw this.setError;
    let total = String(v).length;
    for (const [key, val] of this.map) if (key !== k) total += val.length;
    if (total > this.quotaChars) throw new DOMException('The quota has been exceeded.', 'QuotaExceededError');
    this.map.set(k, String(v));
    this.writes++;
  }
  removeItem(k) {
    this.map.delete(k);
  }
}

const SUMMARY = { className: 'Sorceress', ascendancy: 'Stormweaver', level: 90, mainSkill: 'Spark', dps: 6615.7, life: 1, es: 374 };
const code = (i) => `eNrt${'A'.repeat(20)}${i.toString(36)}x`;
const entry = (i, extra = {}) => ({ id: `id${i}`, name: `Build ${i}`, code: code(i), savedAt: 1000 + i, summary: { ...SUMMARY }, ...extra });
const stored = (builds) => ({ [STORAGE_KEY]: JSON.stringify({ v: 1, builds }) });

await test('empty storage loads as an empty list', () => {
  eq(loadBuilds(new FakeStorage()), { ok: true, builds: [] });
});

await test('add, then load returns the saved entry with its summary', () => {
  const s = new FakeStorage();
  const res = addBuild(s, { code: code(1), name: 'Spark Stormweaver', summary: SUMMARY }, 5000);
  ok(res.ok, 'add ok');
  const { builds } = loadBuilds(s);
  eq(builds.length, 1);
  eq(builds[0].name, 'Spark Stormweaver');
  eq(builds[0].code, code(1));
  eq(builds[0].savedAt, 5000);
  eq(builds[0].summary, SUMMARY);
  ok(/^[A-Za-z0-9_-]+$/.test(builds[0].id), 'id is url-safe');
  eq(findByCode(builds, code(1)).id, builds[0].id);
});

await test('newest first', () => {
  const s = new FakeStorage();
  addBuild(s, { code: code(1), name: 'old', summary: SUMMARY }, 1000);
  addBuild(s, { code: code(2), name: 'new', summary: SUMMARY }, 2000);
  eq(loadBuilds(s).builds.map((b) => b.name), ['new', 'old']);
  // Order comes from savedAt, not from the stored order.
  const s2 = new FakeStorage({ data: stored([entry(1), entry(3), entry(2)]) });
  eq(loadBuilds(s2).builds.map((b) => b.id), ['id3', 'id2', 'id1']);
});

await test('duplicate save is refused and returns the existing entry', () => {
  const s = new FakeStorage();
  const first = addBuild(s, { code: code(1), name: 'A', summary: SUMMARY }, 1000);
  const writes = s.writes;
  const again = addBuild(s, { code: code(1), name: 'B', summary: SUMMARY }, 2000);
  eq(again.ok, false);
  eq(again.error, 'duplicate');
  eq(again.entry.id, first.entry.id);
  eq(s.writes, writes, 'no write for a duplicate');
  eq(loadBuilds(s).builds.length, 1);
});

await test(`cap at ${MAX_BUILDS} builds`, () => {
  const s = new FakeStorage();
  for (let i = 0; i < MAX_BUILDS; i++) ok(addBuild(s, { code: code(i), name: `b${i}`, summary: SUMMARY }, 1000 + i).ok, `add ${i}`);
  const over = addBuild(s, { code: code(999), name: 'one too many', summary: SUMMARY }, 9999);
  eq(over.ok, false);
  eq(over.error, 'full');
  eq(loadBuilds(s).builds.length, MAX_BUILDS);
  // An edited store with more entries is cut to the newest MAX_BUILDS on read.
  const big = new FakeStorage({ data: stored(Array.from({ length: 70 }, (_, i) => entry(i))) });
  const loaded = loadBuilds(big).builds;
  eq(loaded.length, MAX_BUILDS);
  eq(loaded[0].id, 'id69');
});

await test('quota exceeded gives a plain error and keeps the old list', () => {
  const s = new FakeStorage({ quotaChars: 900 });
  ok(addBuild(s, { code: code(1), name: 'fits', summary: SUMMARY }, 1000).ok, 'first fits');
  const before = s.map.get(STORAGE_KEY);
  const res = addBuild(s, { code: 'eNrt' + 'B'.repeat(2000), name: 'too big', summary: SUMMARY }, 2000);
  eq(res.ok, false);
  eq(res.error, 'quota');
  eq(s.map.get(STORAGE_KEY), before, 'storage unchanged');
  ok(MESSAGES.quota && /full/i.test(MESSAGES.quota), 'quota message');
  // Older Firefox name for the same error.
  const ff = new FakeStorage({ setError: Object.assign(new Error('full'), { name: 'NS_ERROR_DOM_QUOTA_REACHED' }) });
  eq(addBuild(ff, { code: code(1), name: 'x', summary: SUMMARY }).error, 'quota');
});

await test('unavailable storage (null, or throwing) never throws', () => {
  for (const s of [null, undefined, new FakeStorage({ getError: new DOMException('denied', 'SecurityError') })]) {
    eq(loadBuilds(s), { ok: false, builds: [], error: 'unavailable' });
    eq(addBuild(s, { code: code(1), name: 'x', summary: SUMMARY }).error, 'unavailable');
    eq(renameBuild(s, 'id1', 'x').error, 'unavailable');
    eq(removeBuild(s, 'id1').error, 'unavailable');
  }
  eq(saveBuilds(null, []), { ok: false, error: 'unavailable' });
  const readOnly = new FakeStorage({ setError: new DOMException('denied', 'SecurityError') });
  eq(addBuild(readOnly, { code: code(1), name: 'x', summary: SUMMARY }).error, 'unavailable');
  ok(MESSAGES.unavailable.length > 10, 'message');
  // The real browser accessor returns a storage object or null, without throwing.
  const real = browserStorage();
  ok(real === null || typeof real.getItem === 'function', 'browserStorage');
});

await test('malformed storage is treated as empty', () => {
  for (const raw of ['not json', '{"builds":', 'null', '42', '"text"', '[]', '{"builds":{}}', '{"builds":"x"}', '{}']) {
    const res = loadBuilds(new FakeStorage({ data: { [STORAGE_KEY]: raw } }));
    eq(res, { ok: true, builds: [] }, raw);
  }
  // Saving over a damaged value works.
  const s = new FakeStorage({ data: { [STORAGE_KEY]: '{{{' } });
  ok(addBuild(s, { code: code(1), name: 'x', summary: SUMMARY }).ok, 'save over junk');
  eq(loadBuilds(s).builds.length, 1);
});

await test('edited entries are validated and invalid ones dropped silently', () => {
  const bad = [
    null,
    'string',
    [],
    entry(1, { id: '<img src=x>' }),
    entry(2, { id: 42 }),
    entry(3, { name: '' }),
    entry(4, { name: '   ' }),
    entry(5, { name: 'x'.repeat(MAX_NAME_CHARS + 1) }),
    entry(6, { name: { toString: () => 'x' } }),
    entry(7, { code: '<script>alert(1)</script>' }),
    entry(8, { code: 'abc,def' }),
    entry(9, { code: '' }),
    entry(10, { savedAt: -1 }),
    entry(11, { savedAt: 'yesterday' }),
    entry(12, { savedAt: 1e300 }),
    entry(13, { summary: null }),
    entry(14, { summary: { ...SUMMARY, level: 1.5 } }),
    entry(15, { summary: { ...SUMMARY, level: -3 } }),
    entry(16, { summary: { ...SUMMARY, dps: '9000' } }),
    entry(17, { summary: { ...SUMMARY, mainSkill: 'x'.repeat(500) } }),
    entry(18, { summary: { ...SUMMARY, className: 7 } }),
    entry(19, { summary: [] }),
  ];
  const good = [entry(20), entry(21, { summary: { ...SUMMARY, dps: null, life: null, es: null } })];
  const s = new FakeStorage({ data: stored([...bad, ...good]) });
  eq(loadBuilds(s).builds.map((b) => b.id), ['id21', 'id20']);
  // Extra fields are stripped; missing optional numbers become null.
  const extra = validateEntry({ ...entry(22), evil: '<b>', summary: { className: 'Witch', ascendancy: '', level: 1, mainSkill: '' } });
  eq(Object.keys(extra), ['id', 'name', 'code', 'savedAt', 'summary']);
  eq(extra.summary, { className: 'Witch', ascendancy: '', level: 1, mainSkill: '', dps: null, life: null, es: null });
});

await test('duplicate ids or codes in storage keep only the first', () => {
  const list = validateLibrary({ builds: [entry(1), entry(2, { id: 'id1' }), entry(3, { code: code(1) }), entry(4)] });
  eq(list.map((b) => b.id), ['id4', 'id1']);
});

await test('code length limit matches the viewer input limit', () => {
  ok(validateEntry(entry(1, { code: 'A'.repeat(MAX_CODE_LENGTH) })), 'at the limit');
  eq(validateEntry(entry(1, { code: 'A'.repeat(MAX_CODE_LENGTH + 1) })), null);
  eq(addBuild(new FakeStorage(), { code: 'A'.repeat(MAX_CODE_LENGTH + 1), name: 'x', summary: SUMMARY }).error, 'invalid');
});

await test('rename trims, cuts to 80 characters and refuses empty names', () => {
  const s = new FakeStorage({ data: stored([entry(1), entry(2)]) });
  ok(renameBuild(s, 'id1', '  My  league\nstarter  ').ok, 'rename');
  eq(loadBuilds(s).builds.find((b) => b.id === 'id1').name, 'My league starter');
  ok(renameBuild(s, 'id1', 'x'.repeat(200)).ok, 'long rename');
  eq(loadBuilds(s).builds.find((b) => b.id === 'id1').name.length, MAX_NAME_CHARS);
  const empty = renameBuild(s, 'id1', '   ');
  eq(empty.ok, false);
  eq(empty.error, 'empty');
  eq(loadBuilds(s).builds.find((b) => b.id === 'id1').name.length, MAX_NAME_CHARS, 'kept');
  eq(renameBuild(s, 'nope', 'x').error, 'missing');
  eq(loadBuilds(s).builds.find((b) => b.id === 'id2').name, 'Build 2', 'other entry untouched');
  // A long default name is cut on save too.
  const s2 = new FakeStorage();
  eq(addBuild(s2, { code: code(1), name: 'y'.repeat(300), summary: SUMMARY }).entry.name.length, MAX_NAME_CHARS);
  eq(addBuild(s2, { code: code(2), name: '  ', summary: SUMMARY }).entry.name, 'Untitled build');
});

await test('remove deletes one entry', () => {
  const s = new FakeStorage({ data: stored([entry(1), entry(2)]) });
  ok(removeBuild(s, 'id1').ok, 'remove');
  eq(loadBuilds(s).builds.map((b) => b.id), ['id2']);
  eq(removeBuild(s, 'id1').error, 'missing');
});

await test('summarizeBuild keeps only small, finite numbers', () => {
  const build = {
    className: 'Sorceress',
    ascendancy: '',
    level: 90,
    mainSkill: { name: 'Spark' },
    stats: new Map([
      ['TotalDPS', 100],
      ['Life', Infinity],
      ['EnergyShield', 374],
    ]),
  };
  eq(summarizeBuild(build, 'Stormweaver'), {
    className: 'Sorceress',
    ascendancy: 'Stormweaver',
    level: 90,
    mainSkill: 'Spark',
    dps: 100,
    life: null,
    es: 374,
  });
  const s = summarizeBuild({ className: 'x'.repeat(300), level: 0, mainSkill: null, stats: new Map() });
  ok(validateEntry({ ...entry(1), summary: s }), 'summary of an odd build is still valid');
});

await test('every error code has a message', () => {
  for (const k of ['unavailable', 'quota', 'full', 'duplicate', 'invalid', 'missing', 'empty']) ok(MESSAGES[k], k);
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
