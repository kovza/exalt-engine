// Class and ascendancy portraits, with a text fallback.
//
// The art belongs to Grinding Gear Games and is never committed to this repository. The public
// site's data/portraits.json is empty, so it shows initials. The local viewer's server answers
// data/portraits.json itself with the pictures Exalt Engine keeps on this computer
// (src/exalt_engine/portraits.py), as same-origin "portraits/<name>-lg.webp" paths for the whole
// portrait and "portraits/<name>-sm.webp" for its head-and-shoulders close-up, which small round
// pictures use (the option closeup).
// Any other URL is only used when it is https and its origin is listed in the manifest's
// "allowedOrigins" (and in the page's img-src), so a bad edit cannot make the page load images
// from an arbitrary host. Images that fail to load fall back to initials.
//
// Manifest format (data/portraits.json):
//   { "credit": "...", "allowedOrigins": ["https://..."],
//     "classes": { "Witch": "portraits/witch-lg.webp" }, "ascendancies": { "Lich": "https://..." },
//     "closeups": { "classes": { "Witch": "portraits/witch-sm.webp" }, "ascendancies": {} } }
//   "closeups" is optional; a portrait without a close-up uses its whole picture.

export const DEFAULT_CREDIT = '© Grinding Gear Games';
const MANIFEST_URL = new URL('../data/portraits.json', import.meta.url);
const VIEWER_ROOT = new URL('../', import.meta.url);
// the local server's own pictures (src/exalt_engine/portraits.py names them)
const LOCAL_PORTRAIT = /^portraits\/[a-z0-9]+(?:-[a-z0-9]+)*-(?:lg|sm)\.webp$/;
const MAX_ENTRIES = 200;
const MAX_NAME = 60;
const MAX_URL = 500;
const SIZES = { sm: 32, md: 48, lg: 72 };

/** A manifest with nothing in it: every portrait falls back to text. */
export function emptyManifest() {
  return {
    credit: DEFAULT_CREDIT,
    allowedOrigins: [],
    classes: new Map(),
    ascendancies: new Map(),
    closeups: { classes: new Map(), ascendancies: new Map() },
  };
}

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

/** The origin of an https URL with no path, query, fragment or credentials, else ''. */
function cleanOrigin(value) {
  if (typeof value !== 'string' || value.length > MAX_URL) return '';
  try {
    const u = new URL(value);
    if (u.protocol !== 'https:' || u.username || u.password) return '';
    const bare = value.replace(/\/$/, '');
    return bare === u.origin ? u.origin : '';
  } catch {
    return '';
  }
}

/**
 * A same-origin "portraits/<name>-lg.webp" (or -sm.webp) path, resolved against the viewer's folder; or the URL
 * itself when it is https, carries no credentials and its origin is in allowedOrigins; else null.
 */
export function safePortraitUrl(url, allowedOrigins) {
  if (typeof url !== 'string' || !url || url.length > MAX_URL) return null;
  if (LOCAL_PORTRAIT.test(url)) return new URL(url, VIEWER_ROOT).href;
  const allowed = new Set((Array.isArray(allowedOrigins) ? allowedOrigins : []).map(cleanOrigin).filter(Boolean));
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.protocol !== 'https:' || u.username || u.password) return null;
  if (!allowed.has(u.origin)) return null;
  return u.href;
}

function urlMap(raw, allowedOrigins) {
  const out = new Map();
  if (!isPlainObject(raw)) return out;
  for (const [name, url] of Object.entries(raw).slice(0, MAX_ENTRIES)) {
    if (!name || name.length > MAX_NAME) continue;
    const safe = safePortraitUrl(url, allowedOrigins);
    if (safe) out.set(name, safe);
  }
  return out;
}

/**
 * Validate a manifest (a parsed object or JSON text). Anything malformed is dropped, so the
 * result is always usable; at worst it is empty.
 */
export function parseManifest(input) {
  let data = input;
  if (typeof input === 'string') {
    try {
      data = JSON.parse(input);
    } catch {
      return emptyManifest();
    }
  }
  if (!isPlainObject(data)) return emptyManifest();
  const allowedOrigins = Array.isArray(data.allowedOrigins)
    ? [...new Set(data.allowedOrigins.slice(0, 20).map(cleanOrigin).filter(Boolean))]
    : [];
  const credit =
    typeof data.credit === 'string' && data.credit.trim() ? data.credit.replace(/\s+/g, ' ').trim().slice(0, 120) : DEFAULT_CREDIT;
  return {
    credit,
    allowedOrigins,
    classes: urlMap(data.classes, allowedOrigins),
    ascendancies: urlMap(data.ascendancies, allowedOrigins),
    closeups: {
      classes: urlMap(isPlainObject(data.closeups) ? data.closeups.classes : null, allowedOrigins),
      ascendancies: urlMap(isPlainObject(data.closeups) ? data.closeups.ascendancies : null, allowedOrigins),
    },
  };
}

let manifest = emptyManifest();
let loading = null;

/**
 * Fetch data/portraits.json once (later calls share the same promise). Never rejects: a missing
 * or malformed file just means text fallbacks.
 */
export function preloadPortraits(url = MANIFEST_URL) {
  if (!loading) {
    loading = fetch(url, { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.text() : ''))
      .then((text) => parseManifest(text))
      .catch(() => emptyManifest())
      .then((m) => {
        manifest = m;
        return m;
      });
  }
  return loading;
}

/** The manifest loaded so far (empty until preloadPortraits has resolved). */
export function portraitManifest() {
  return manifest;
}

/** Up to two letters for the text fallback: "Witch" -> "Wi", "Smith of Kitava" -> "SK". */
export function initials(name) {
  const words = String(name || '').trim().split(/\s+/).filter(Boolean);
  if (!words.length) return '?';
  const caps = words.filter((w) => /^\p{Lu}/u.test(w));
  if (caps.length >= 2) return (Array.from(caps[0])[0] + Array.from(caps[caps.length - 1])[0]).toUpperCase();
  return Array.from(words[0]).slice(0, 2).join('');
}

/**
 * The portrait URL and the name it shows, or null when the manifest has none. With closeup, the
 * head-and-shoulders close-up when there is one, else the whole picture.
 */
export function portraitFor(className, ascendancy, { manifest: m = manifest, classFallback = false, closeup = false } = {}) {
  const pick = (group, name) => (closeup && m.closeups && m.closeups[group].get(name)) || m[group].get(name);
  if (ascendancy) {
    const url = pick('ascendancies', ascendancy);
    if (url) return { url, name: ascendancy };
    if (!classFallback) return null;
  }
  const url = className ? pick('classes', className) : null;
  return url ? { url, name: className } : null;
}

function fallbackInto(box, name, decorative) {
  box.classList.remove('portrait-has-img', 'portrait-loaded');
  box.classList.add('portrait-fallback');
  const text = document.createElement('span');
  text.className = 'portrait-initials';
  text.textContent = initials(name);
  box.replaceChildren(text);
  if (decorative) {
    box.setAttribute('aria-hidden', 'true');
  } else {
    box.setAttribute('role', 'img');
    box.setAttribute('aria-label', String(name || 'Unknown class'));
  }
}

/**
 * A portrait element for a class or ascendancy: an <img> when the manifest has a usable URL for
 * it, else (or if the image fails to load) initials in a circle.
 * The returned element is a wrapper span that stays in place when the image falls back, and fires
 * a bubbling "portraitchange" event when its image loads or fails.
 * Options: size 'sm' | 'md' | 'lg'; decorative (alt="" when a visible name is next to it);
 * classFallback (use the class portrait when the ascendancy has none); closeup (the head-and-shoulders
 * close-up, for small pictures); manifest (for tests).
 */
export function portraitElement(className, ascendancy, opts = {}) {
  const { size = 'md', decorative = false } = opts;
  const px = SIZES[size] || SIZES.md;
  const name = ascendancy || className || '';
  const box = document.createElement('span');
  box.className = `portrait portrait-${SIZES[size] ? size : 'md'}`;
  const pick = portraitFor(className, ascendancy, opts);
  if (!pick) {
    fallbackInto(box, name, decorative);
    return box;
  }
  const img = document.createElement('img');
  img.alt = decorative ? '' : pick.name;
  img.referrerPolicy = 'no-referrer';
  img.loading = 'lazy';
  img.decoding = 'async';
  img.width = px;
  img.height = px;
  img.addEventListener('load', () => {
    box.classList.add('portrait-loaded');
    box.dispatchEvent(new CustomEvent('portraitchange', { bubbles: true }));
  });
  img.addEventListener('error', () => {
    fallbackInto(box, name, decorative);
    box.dispatchEvent(new CustomEvent('portraitchange', { bubbles: true }));
  });
  img.src = pick.url;
  box.classList.add('portrait-has-img');
  box.append(img);
  return box;
}
