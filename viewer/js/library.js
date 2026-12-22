// "My builds": saved builds kept in this browser's localStorage.
// Pure functions that take a Storage-like object ({ getItem, setItem }), so they can be tested
// with a fake. Everything read back from storage is untrusted (anyone can edit it): entries are
// validated on every read and invalid ones are dropped. Callers render text with textContent only.

import { MAX_CODE_CHARS } from './pob.js';

export const STORAGE_KEY = 'exalt.myBuilds.v1';
export const MAX_BUILDS = 50;
export const MAX_NAME_CHARS = 80;
export const MAX_TEXT_CHARS = 120; // class, ascendancy and skill names (pob.js LIMITS.nameChars)
export const MAX_CODE_LENGTH = MAX_CODE_CHARS;

const CODE_RE = /^[A-Za-z0-9+/_-]+={0,2}$/;
const ID_RE = /^[A-Za-z0-9_-]{1,40}$/;

/** User-facing text for each error code returned below. */
export const MESSAGES = {
  unavailable:
    'This browser is not letting the page store data (private browsing or blocked site data), so builds cannot be saved here.',
  quota: 'Browser storage is full, so this build was not saved. Delete a saved build and try again.',
  full: `You already have ${MAX_BUILDS} saved builds. Delete one to save another.`,
  duplicate: 'This build is already in My Saved Builds.',
  invalid: 'This build could not be saved.',
  missing: 'That saved build no longer exists.',
  empty: 'A name cannot be empty.',
};

/** window.localStorage, or null when the browser blocks it. */
export function browserStorage() {
  try {
    const s = globalThis.localStorage;
    if (!s) return null;
    s.getItem(STORAGE_KEY); // throws in some privacy modes
    return s;
  } catch {
    return null;
  }
}

function isQuotaError(e) {
  if (!e) return false;
  return (
    e.name === 'QuotaExceededError' ||
    e.name === 'NS_ERROR_DOM_QUOTA_REACHED' ||
    e.code === 22 ||
    e.code === 1014
  );
}

function cleanName(s) {
  return String(s ?? '')
    .replace(/[\u0000-\u001f\u007f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function str(v, max, { required = false } = {}) {
  if (typeof v !== 'string' || v.length > max) return null;
  if (required && !v.length) return null;
  return v;
}

/** A number, or null for "not captured". Anything else is invalid (undefined). */
function optNumber(v) {
  if (v === null) return null;
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  return undefined;
}

/** Validate a summary object; returns a clean copy or null. */
export function validateSummary(s) {
  if (!s || typeof s !== 'object' || Array.isArray(s)) return null;
  const className = str(s.className, MAX_TEXT_CHARS);
  const ascendancy = str(s.ascendancy, MAX_TEXT_CHARS);
  const mainSkill = str(s.mainSkill, MAX_TEXT_CHARS);
  if (className === null || ascendancy === null || mainSkill === null) return null;
  if (!Number.isInteger(s.level) || s.level < 0 || s.level > 1000) return null;
  const out = { className, ascendancy, level: s.level, mainSkill };
  for (const k of ['dps', 'life', 'es']) {
    const n = optNumber(s[k] === undefined ? null : s[k]);
    if (n === undefined) return null;
    out[k] = n;
  }
  return out;
}

/** Validate one stored entry; returns a clean copy (no extra fields) or null. */
export function validateEntry(e) {
  if (!e || typeof e !== 'object' || Array.isArray(e)) return null;
  if (typeof e.id !== 'string' || !ID_RE.test(e.id)) return null;
  const name = str(e.name, MAX_NAME_CHARS, { required: true });
  if (name === null || !name.trim()) return null;
  const code = str(e.code, MAX_CODE_LENGTH, { required: true });
  if (code === null || !CODE_RE.test(code)) return null;
  if (typeof e.savedAt !== 'number' || !(e.savedAt > 0 && e.savedAt <= 8.64e15)) return null; // valid Date range
  const summary = validateSummary(e.summary);
  if (!summary) return null;
  return { id: e.id, name, code, savedAt: e.savedAt, summary };
}

/** Validate a parsed storage value: keep valid, unique entries, newest first, at most MAX_BUILDS. */
export function validateLibrary(data) {
  const list = data && typeof data === 'object' && Array.isArray(data.builds) ? data.builds : [];
  const out = [];
  const ids = new Set();
  const codes = new Set();
  for (const raw of list.slice(0, MAX_BUILDS * 4)) {
    const e = validateEntry(raw);
    if (!e || ids.has(e.id) || codes.has(e.code)) continue;
    ids.add(e.id);
    codes.add(e.code);
    out.push(e);
  }
  out.sort((a, b) => b.savedAt - a.savedAt);
  return out.slice(0, MAX_BUILDS);
}

/** Read saved builds. Returns { ok, builds, error? }; never throws. */
export function loadBuilds(storage) {
  if (!storage) return { ok: false, builds: [], error: 'unavailable' };
  let text;
  try {
    text = storage.getItem(STORAGE_KEY);
  } catch {
    return { ok: false, builds: [], error: 'unavailable' };
  }
  if (text === null || text === undefined) return { ok: true, builds: [] };
  let data = null;
  try {
    data = JSON.parse(String(text));
  } catch {
    data = null; // edited or damaged: treat as empty
  }
  return { ok: true, builds: validateLibrary(data) };
}

/** Write the whole list. Returns { ok, error? } where error is 'quota' or 'unavailable'. */
export function saveBuilds(storage, builds) {
  if (!storage) return { ok: false, error: 'unavailable' };
  const clean = validateLibrary({ builds });
  try {
    storage.setItem(STORAGE_KEY, JSON.stringify({ v: 1, builds: clean }));
    return { ok: true, builds: clean };
  } catch (e) {
    return { ok: false, error: isQuotaError(e) ? 'quota' : 'unavailable' };
  }
}

export function findByCode(builds, code) {
  return builds.find((b) => b.code === code) || null;
}

function newId(now) {
  let rand = '';
  try {
    const bytes = new Uint8Array(6);
    globalThis.crypto.getRandomValues(bytes);
    for (const b of bytes) rand += b.toString(36);
  } catch {
    rand = Math.random().toString(36).slice(2, 10);
  }
  return `b${now.toString(36)}${rand}`.slice(0, 40);
}

/**
 * Save a build. `entry` is { code, name, summary }.
 * Returns { ok, builds, entry } or { ok: false, error, builds, entry? } (entry = the existing duplicate).
 */
export function addBuild(storage, { code, name, summary }, now = Date.now()) {
  const loaded = loadBuilds(storage);
  if (!loaded.ok) return { ok: false, error: loaded.error, builds: [] };
  const builds = loaded.builds;
  const existing = findByCode(builds, code);
  if (existing) return { ok: false, error: 'duplicate', builds, entry: existing };
  if (builds.length >= MAX_BUILDS) return { ok: false, error: 'full', builds };
  const entry = validateEntry({
    id: newId(now),
    name: cleanName(name).slice(0, MAX_NAME_CHARS) || 'Untitled build',
    code,
    savedAt: now,
    summary,
  });
  if (!entry) return { ok: false, error: 'invalid', builds };
  const saved = saveBuilds(storage, [entry, ...builds]);
  if (!saved.ok) return { ok: false, error: saved.error, builds };
  return { ok: true, builds: saved.builds, entry };
}

/** Rename; the name is trimmed and cut to MAX_NAME_CHARS. An empty name is refused. */
export function renameBuild(storage, id, name) {
  const loaded = loadBuilds(storage);
  if (!loaded.ok) return { ok: false, error: loaded.error, builds: [] };
  const clean = cleanName(name).slice(0, MAX_NAME_CHARS).trim();
  const builds = loaded.builds;
  const target = builds.find((b) => b.id === id);
  if (!target) return { ok: false, error: 'missing', builds };
  if (!clean) return { ok: false, error: 'empty', builds };
  const next = builds.map((b) => (b.id === id ? { ...b, name: clean } : b));
  const saved = saveBuilds(storage, next);
  if (!saved.ok) return { ok: false, error: saved.error, builds };
  return { ok: true, builds: saved.builds };
}

export function removeBuild(storage, id) {
  const loaded = loadBuilds(storage);
  if (!loaded.ok) return { ok: false, error: loaded.error, builds: [] };
  const next = loaded.builds.filter((b) => b.id !== id);
  if (next.length === loaded.builds.length) return { ok: false, error: 'missing', builds: loaded.builds };
  const saved = saveBuilds(storage, next);
  if (!saved.ok) return { ok: false, error: saved.error, builds: loaded.builds };
  return { ok: true, builds: saved.builds };
}

/** The small summary stored with a build (not the parsed build itself). */
export function summarizeBuild(build, ascendancy = '') {
  const pick = (...keys) => {
    for (const k of keys) {
      const v = build.stats && build.stats.get ? build.stats.get(k) : undefined;
      if (typeof v === 'number' && Number.isFinite(v)) return v;
    }
    return null;
  };
  const cut = (s) => String(s || '').slice(0, MAX_TEXT_CHARS);
  const level = Number.isInteger(build.level) ? Math.min(Math.max(build.level, 0), 1000) : 0;
  return {
    className: cut(build.className),
    ascendancy: cut(ascendancy || build.ascendancy),
    level,
    mainSkill: cut(build.mainSkill ? build.mainSkill.name : ''),
    dps: pick('CombinedDPS', 'TotalDPS'),
    life: pick('Life'),
    es: pick('EnergyShield'),
  };
}
