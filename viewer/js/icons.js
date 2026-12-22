// Skill icons and support gem colours, with the plain dot as the fallback.
//
// The icons are Grinding Gear Games' art and are never committed to this repository. The public
// site's data/icons.json has none, so it shows dots. The local viewer's server answers
// data/icons.json itself with the icons Exalt Engine keeps on this computer
// (src/exalt_engine/icons.py), as same-origin "icons/<name>.webp" paths; no other URL is ever used.
// Support gems have no icons in Path of Building: their dot is coloured by the gem's attribute
// (strength, dexterity or intelligence), which both manifests carry. An icon that fails to load
// falls back to the dot. A loaded icon fires a bubbling "iconchange" event (the page shows the art credit).
//
// Manifest format (data/icons.json):
//   { "credit": "...",
//     "skills": { "SparkPlayer": "icons/sorceressspark.webp" },   (by Path of Building's skill id)
//     "names": { "Spark": "icons/sorceressspark.webp" },          (by gem name, any case; the Start page
//                                                                   suggests these names as you type a skill)
//     "supports": { "abiding hex": "int" }, "supportIds": { "SupportAbidingHexPlayer": "int" } }

export const DEFAULT_CREDIT = '© Grinding Gear Games';
const MANIFEST_URL = new URL('../data/icons.json', import.meta.url);
const VIEWER_ROOT = new URL('../', import.meta.url);
const LOCAL_ICON = /^icons\/[a-z0-9]+(?:-[a-z0-9]+)*\.webp$/;
const COLOURS = new Set(['str', 'dex', 'int']);
const MAX_ENTRIES = 5000;
const MAX_KEY = 120;

/** A manifest with nothing in it: every gem gets a plain dot. */
export function emptyIconManifest() {
  return {
    credit: DEFAULT_CREDIT, skills: new Map(), names: new Map(), labels: new Map(), supports: new Map(), supportIds: new Map(),
  };
}

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

/** A same-origin "icons/<name>.webp" path, resolved against the viewer's folder; anything else is null. */
export function safeIconUrl(url) {
  return typeof url === 'string' && LOCAL_ICON.test(url) ? new URL(url, VIEWER_ROOT).href : null;
}

function entries(raw, value, key = (k) => k) {
  const out = new Map();
  if (!isPlainObject(raw)) return out;
  for (const [k, v] of Object.entries(raw).slice(0, MAX_ENTRIES)) {
    if (!k || k.length > MAX_KEY) continue;
    const ok = value(v);
    if (ok) out.set(key(k), ok);
  }
  return out;
}

const tidy = (name) => String(name || '').replace(/\s+/g, ' ').trim();
const fold = (name) => tidy(name).toLowerCase();
const colour = (v) => (COLOURS.has(v) ? v : null);

/** Validate a manifest (a parsed object or JSON text). Anything malformed is dropped; at worst it is empty. */
export function parseIconManifest(input) {
  let data = input;
  if (typeof input === 'string') {
    try {
      data = JSON.parse(input);
    } catch {
      return emptyIconManifest();
    }
  }
  if (!isPlainObject(data)) return emptyIconManifest();
  const credit =
    typeof data.credit === 'string' && data.credit.trim() ? data.credit.replace(/\s+/g, ' ').trim().slice(0, 120) : DEFAULT_CREDIT;
  const names = entries(data.names, safeIconUrl, fold);
  // each name as written (the Start page's skill suggestions show it), by its folded form
  const labels = new Map();
  if (isPlainObject(data.names)) {
    for (const k of Object.keys(data.names).slice(0, MAX_ENTRIES)) {
      if (names.has(fold(k)) && !labels.has(fold(k))) labels.set(fold(k), tidy(k));
    }
  }
  return {
    credit,
    skills: entries(data.skills, safeIconUrl),
    names,
    labels,
    supports: entries(data.supports, colour, fold),
    supportIds: entries(data.supportIds, colour),
  };
}

let manifest = emptyIconManifest();
let loading = null;

/** Fetch data/icons.json once (later calls share the promise). Never rejects: a bad file means dots. */
export function preloadIcons(url = MANIFEST_URL) {
  if (!loading) {
    loading = fetch(url, { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.text() : ''))
      .then((text) => parseIconManifest(text))
      .catch(() => emptyIconManifest())
      .then((m) => {
        manifest = m;
        return m;
      });
  }
  return loading;
}

/** The manifest loaded so far (empty until preloadIcons has resolved). */
export function iconManifest() {
  return manifest;
}

/** The icon URL of a skill gem ({ skillId, name }), by skill id, else by name; null for none (and for supports). */
export function iconFor(gem, m = manifest) {
  if (!gem || gem.support) return null;
  return (gem.skillId && m.skills.get(gem.skillId)) || m.names.get(fold(gem.name)) || null;
}

/** A support gem's attribute colour, 'str' | 'dex' | 'int', or null. */
export function supportColour(gem, m = manifest) {
  if (!gem) return null;
  return (gem.skillId && m.supportIds.get(gem.skillId)) || m.supports.get(fold(gem.name)) || null;
}

function dot(gem, m) {
  const span = document.createElement('span');
  span.className = 'gem-dot';
  const c = gem && gem.support ? supportColour(gem, m) : null;
  if (c) {
    span.classList.add(`gem-dot-${c}`);
    span.title = { str: 'Strength', dex: 'Dexterity', int: 'Intelligence' }[c];
  }
  span.setAttribute('aria-hidden', 'true');
  return span;
}

/**
 * The marker before a gem's name: its icon when the manifest has one (decorative: the name is next to it),
 * else the dot (a support's coloured by its attribute). An icon that fails to load is replaced by the dot,
 * or just removed with fallback: false (where there was never a dot).
 * Options: size in CSS pixels (24); fallback (true); manifest (for tests).
 */
export function gemMarker(gem, opts = {}) {
  const { size = 24, fallback = true, manifest: m = manifest } = opts;
  const url = iconFor(gem, m);
  if (!url) return dot(gem, m);
  const box = document.createElement('span');
  box.className = 'gem-icon';
  box.style.width = `${size}px`;
  box.style.height = `${size}px`;
  box.setAttribute('aria-hidden', 'true');
  const img = document.createElement('img');
  img.alt = '';
  img.width = size;
  img.height = size;
  img.decoding = 'async';
  img.referrerPolicy = 'no-referrer';
  img.addEventListener('load', () => {
    box.classList.add('gem-icon-loaded');
    box.dispatchEvent(new CustomEvent('iconchange', { bubbles: true }));
  });
  img.addEventListener('error', () => (fallback ? box.replaceWith(dot(gem, m)) : box.remove()));
  img.src = url;
  box.append(img);
  return box;
}
