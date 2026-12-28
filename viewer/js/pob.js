// Path of Building (PoE2) code decoding and build parsing.
// Pure functions only: no DOM rendering here, so this module can be tested on its own.
// Everything parsed from a build code is untrusted text; callers must render it with textContent.

export const MAX_CODE_CHARS = 2 * 1024 * 1024; // refuse codes larger than ~2 MB
export const MAX_XML_BYTES = 8 * 1024 * 1024; // refuse decompressed XML larger than 8 MB

export class PobError extends Error {
  constructor(message, options) {
    super(message, options);
    this.name = 'PobError';
  }
}

// ---------------------------------------------------------------------------
// Decoding: code -> bytes -> XML text -> Document
// ---------------------------------------------------------------------------

const LINK_HOSTS = /(pobb\.in|pastebin\.com|poe\.ninja|maxroll\.gg|mobalytics\.gg|poe2db\.tw)/i;

/** Turn whatever the user pasted (code, "#build=..." or a share link) into a bare code string. */
export function normalizeInput(raw) {
  let s = String(raw ?? '').trim();
  if (!s) throw new PobError('Paste a Path of Building code first.');
  const hashAt = s.indexOf('#build=');
  if (hashAt !== -1) {
    s = s.slice(hashAt + '#build='.length);
    try {
      s = decodeURIComponent(s);
    } catch {
      // keep as-is; base64 validation below gives the friendly error
    }
  } else if (/^https?:\/\//i.test(s) || /^www\./i.test(s)) {
    if (LINK_HOSTS.test(s)) {
      throw new PobError(
        'Links to pobb.in, pastebin and similar sites cannot be opened here (this viewer has no server). ' +
          'Open the link, copy the PoB code itself and paste that instead.'
      );
    }
    throw new PobError('That looks like a link. Paste the PoB code itself (the long block of letters and numbers).');
  }
  s = s.replace(/\s+/g, '');
  if (!s) throw new PobError('Paste a Path of Building code first.');
  if (s.length > MAX_CODE_CHARS) {
    throw new PobError('That code is too large (over 2 MB). Real PoB codes are much smaller.');
  }
  return s;
}

/** base64url (or standard base64), padding optional -> bytes. */
export function base64ToBytes(code) {
  let s = String(code).replace(/\s+/g, '');
  if (!s) throw new PobError('Paste a Path of Building code first.');
  if (!/^[A-Za-z0-9+/_-]+={0,2}$/.test(s)) {
    throw new PobError('This does not look like a PoB code: it contains characters that are not used in PoB codes.');
  }
  s = s.replace(/=+$/, '').replace(/-/g, '+').replace(/_/g, '/');
  if (s.length % 4 === 1) {
    throw new PobError('This code looks incomplete or damaged. Make sure you copied all of it.');
  }
  s += '='.repeat((4 - (s.length % 4)) % 4);
  let bin;
  try {
    bin = atob(s);
  } catch (e) {
    throw new PobError('This code could not be read as base64. Make sure you copied all of it.', { cause: e });
  }
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** zlib (RFC 1950) inflate with an output size cap. */
export async function inflateZlib(bytes, maxBytes = MAX_XML_BYTES) {
  if (typeof DecompressionStream !== 'function') {
    throw new PobError('Your browser cannot decompress PoB codes. Please use a recent Chrome, Edge, Firefox or Safari.');
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'));
  const reader = stream.getReader();
  const chunks = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > maxBytes) {
        reader.cancel().catch(() => {});
        throw new PobError('This build is too large to display (over 8 MB once unpacked).');
      }
      chunks.push(value);
    }
  } catch (e) {
    if (e instanceof PobError) throw e;
    throw new PobError(
      'This code could not be unpacked. It may be incomplete (cut off while copying) or not a PoB code.',
      { cause: e }
    );
  }
  const out = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.byteLength;
  }
  return out;
}

export function bytesToText(bytes) {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch (e) {
    throw new PobError('The unpacked build is not valid text, so this is probably not a PoB code.', { cause: e });
  }
}

/** Parse XML text into a Document, refusing DTDs and non-PoE2 roots. */
export function parseXml(text) {
  if (text.length > MAX_XML_BYTES) throw new PobError('This build is too large to display.');
  if (/<!DOCTYPE|<!ENTITY/i.test(text)) {
    throw new PobError('This build contains XML features that PoB never writes, so it was not loaded.');
  }
  const doc = new DOMParser().parseFromString(text, 'application/xml');
  if (doc.getElementsByTagName('parsererror').length > 0) {
    throw new PobError('The build data inside this code is damaged (invalid XML).');
  }
  const root = doc.documentElement;
  if (!root || root.tagName !== 'PathOfBuilding2') {
    if (root && root.tagName === 'PathOfBuilding') {
      throw new PobError('This is a Path of Exile 1 build. This viewer only shows Path of Exile 2 builds.');
    }
    throw new PobError('This is not a Path of Building (PoE2) build.');
  }
  return doc;
}

/** Full pipeline: pasted text -> parsed build model. */
export async function decodePobCode(raw) {
  const code = normalizeInput(raw);
  const bytes = base64ToBytes(code);
  const xmlBytes = await inflateZlib(bytes);
  const text = bytesToText(xmlBytes);
  const doc = parseXml(text);
  return { code, xml: text, build: parseBuild(doc) };
}

// ---------------------------------------------------------------------------
// Small XML helpers
// ---------------------------------------------------------------------------

function childElements(el, tag) {
  if (!el) return [];
  return Array.from(el.children).filter((c) => c.tagName === tag);
}

function firstChild(el, tag) {
  return childElements(el, tag)[0] || null;
}

function attr(el, name, fallback = '') {
  if (!el) return fallback;
  const v = el.getAttribute(name);
  return v === null ? fallback : v;
}

function intAttr(el, name, fallback = 0) {
  const n = parseInt(attr(el, name, ''), 10);
  return Number.isFinite(n) ? n : fallback;
}

function boolAttr(el, name, fallback = true) {
  const v = attr(el, name, '');
  if (v === 'true') return true;
  if (v === 'false') return false;
  return fallback;
}

/** Text content of an element's own text nodes (ignores child elements such as <ModRange>). */
export function ownText(el) {
  let s = '';
  for (const n of el.childNodes) {
    if (n.nodeType === 3 || n.nodeType === 4) s += n.nodeValue;
  }
  return s;
}

/** Pick the set whose id attribute matches, else the first one. */
function pickById(sets, id) {
  return sets.find((s) => attr(s, 'id') === String(id)) || sets[0] || null;
}

// ---------------------------------------------------------------------------
// Build model
// ---------------------------------------------------------------------------

export function parseBuild(doc) {
  const root = doc.documentElement;
  const buildEl = firstChild(root, 'Build');
  const stats = parseStats(buildEl);
  const skills = parseSkills(firstChild(root, 'Skills'), intAttr(buildEl, 'mainSocketGroup', 1));
  const tree = parseTree(firstChild(root, 'Tree'));
  const items = parseItems(firstChild(root, 'Items'), tree);
  const ascend = attr(buildEl, 'ascendClassName', '');
  return {
    className: clip(attr(buildEl, 'className', '')),
    ascendancy: ascend && ascend !== 'None' && ascend !== 'nil' ? clip(ascend) : '',
    level: intAttr(buildEl, 'level', 0),
    targetVersion: attr(buildEl, 'targetVersion', ''),
    stats,
    skills,
    mainSkill: skills.mainSkill,
    items,
    tree,
    notes: clip(cleanNotes(ownText(firstChild(root, 'Notes') || doc.createElement('x'))), LIMITS.notesChars),
  };
}

// ---------------------------------------------------------------------------
// Stats
// ---------------------------------------------------------------------------

export function parseStatValue(raw) {
  const s = String(raw ?? '').trim().toLowerCase();
  if (s === 'inf' || s === '+inf' || s === 'infinity') return Infinity;
  if (s === '-inf' || s === '-infinity') return -Infinity;
  if (s === '' || s === 'nan' || s === '-nan') return NaN;
  const n = Number(s);
  return Number.isFinite(n) ? n : NaN;
}

function parseStats(buildEl) {
  const stats = new Map();
  for (const el of childElements(buildEl, 'PlayerStat')) {
    const name = attr(el, 'stat');
    if (name) stats.set(name, parseStatValue(attr(el, 'value')));
  }
  return stats;
}

// Limits that keep a hostile (but small) share link from blowing up the page.
export const LIMITS = { slots: 64, sockets: 64, itemLines: 250, lineChars: 300, groups: 64, gemsPerGroup: 16, nameChars: 120, notesChars: 20000 };

/** Shorten display text to `max` characters. */
export function clip(s, max = LIMITS.nameChars) {
  const str = String(s ?? '');
  return str.length > max ? str.slice(0, max - 1) + '…' : str;
}

/** Compact, readable number formatting. */
export function formatNumber(n) {
  if (n === Infinity) return '∞';
  if (n === -Infinity) return '-∞';
  if (!Number.isFinite(n)) return '?';
  const abs = Math.abs(n);
  if (abs >= 1e15) return n.toExponential(2);
  const units = [
    [1e12, 'T'],
    [1e9, 'B'],
    [1e6, 'M'],
  ];
  for (const [div, suffix] of units) {
    if (abs >= div) {
      const v = n / div;
      const digits = Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : 2;
      return trimZeros(v.toFixed(digits)) + suffix;
    }
  }
  if (abs >= 1000) return Math.round(n).toLocaleString('en-US');
  if (abs >= 100) return String(Math.round(n));
  return trimZeros(n.toFixed(1));
}

function trimZeros(s) {
  return s.includes('.') ? s.replace(/\.?0+$/, '') : s;
}

export function resistTone(v) {
  if (!Number.isFinite(v)) return v > 0 ? 'good' : 'bad';
  if (v >= 75) return 'good';
  if (v >= 0) return 'warn';
  return 'bad';
}

const HEADLINE_STATS = [
  { label: 'DPS', keys: ['CombinedDPS', 'TotalDPS'], kind: 'big' },
  { label: 'Life', keys: ['Life'], kind: 'num' },
  { label: 'Energy Shield', keys: ['EnergyShield'], kind: 'num' },
  { label: 'Mana', keys: ['Mana'], kind: 'num' },
  { label: 'Spirit', keys: ['Spirit'], kind: 'num' },
  { label: 'Effective HP', keys: ['TotalEHP'], kind: 'num' },
  { label: 'Armour', keys: ['Armour'], kind: 'num' },
  { label: 'Evasion', keys: ['Evasion'], kind: 'num' },
  { label: 'Fire res.', keys: ['FireResist'], kind: 'resist', element: 'fire' },
  { label: 'Cold res.', keys: ['ColdResist'], kind: 'resist', element: 'cold' },
  { label: 'Lightning res.', keys: ['LightningResist'], kind: 'resist', element: 'lightning' },
  { label: 'Chaos res.', keys: ['ChaosResist'], kind: 'resist', element: 'chaos' },
  { label: 'Movement speed', keys: ['EffectiveMovementSpeedMod'], kind: 'movespeed' },
];

/**
 * Pick and format the headline stats. Absent stats are skipped.
 * Returns [{ label, stat, value, text, tone, kind, element }].
 */
export function headlineStats(stats) {
  const out = [];
  for (const def of HEADLINE_STATS) {
    const stat = def.keys.find((k) => stats.has(k));
    if (!stat) continue;
    const value = stats.get(stat);
    if (Number.isNaN(value)) continue;
    let text;
    let tone = '';
    if (def.kind === 'resist') {
      text = Number.isFinite(value) ? `${Math.round(value)}%` : formatNumber(value);
      tone = resistTone(value);
    } else if (def.kind === 'movespeed') {
      if (Number.isFinite(value)) {
        const pct = Math.round((value - 1) * 100);
        text = `${pct >= 0 ? '+' : ''}${pct}%`;
        tone = pct > 0 ? 'good' : pct < 0 ? 'bad' : '';
      } else {
        text = formatNumber(value);
      }
    } else {
      text = formatNumber(value);
    }
    out.push({ label: def.label, stat, value, text, tone, kind: def.kind, element: def.element || '' });
  }
  return out;
}

/** Headline stats as the viewer lays them out: the DPS tile, the other stats, then the resistances. */
export function statGroups(list) {
  const groups = { hero: null, tiles: [], resists: [] };
  for (const s of list || []) {
    if (s.kind === 'big' && !groups.hero) groups.hero = s;
    else if (s.kind === 'resist') groups.resists.push(s);
    else groups.tiles.push(s);
  }
  return groups;
}

/** The build header's badges for allocated points: ["92 Passive Pts", "9 Ascendancy Pts"], or [] if unknown. */
export function pointBadges(points, ascPoints) {
  const known = (n) => Number.isInteger(n) && n >= 0;
  if (!known(points) || !known(ascPoints)) return [];
  const badge = (n, what) => `${n} ${what} Pt${n === 1 ? '' : 's'}`;
  return [badge(points, 'Passive'), badge(ascPoints, 'Ascendancy')];
}

// ---------------------------------------------------------------------------
// Skills
// ---------------------------------------------------------------------------

export function isSupportGem(gemId, skillId) {
  return /SupportGem/.test(gemId || '') || /^Support/.test(skillId || '');
}

/** Readable name from a gem's metadata when nameSpec is missing. */
export function gemDisplayName(nameSpec, gemId, skillId) {
  if (nameSpec && nameSpec.trim()) return clip(nameSpec.trim());
  let base = (gemId || '').split('/').pop() || skillId || 'Unknown gem';
  base = base.replace(/^(SkillGem|SupportGem)/, '').replace(/Player$/, '').replace(/^Support/, '');
  return base.replace(/([a-z])([A-Z])/g, '$1 $2').trim() || 'Unknown gem';
}

/** "Item:1:Adonia's Ego, Siphoning Wand" -> { kind: 'item', label: "Adonia's Ego, Siphoning Wand" }. */
export function parseSkillSource(source) {
  if (!source || source === 'nil') return null;
  const m = /^Item:(\d+):(.*)$/.exec(source);
  if (m) return { kind: 'item', itemId: Number(m[1]), label: m[2].trim() || `Item ${m[1]}` };
  const t = /^Tree:(\d+)/.exec(source);
  if (t) return { kind: 'tree', nodeId: Number(t[1]), label: 'Passive tree' };
  const idx = source.indexOf(':');
  return { kind: 'other', label: idx >= 0 ? source.slice(idx + 1) : source };
}

/** The level a gem plays at: a corrupted one's own level with what the corruption gave or took. */
function gemLevel(el) {
  const level = intAttr(el, 'level', 0);
  if (!boolAttr(el, 'corrupted', false)) return level; // (an uncorrupted gem can carry corruptLevel too)
  return Math.max(1, level + Math.max(-2, Math.min(2, intAttr(el, 'corruptLevel', 0))));
}

function parseGem(el) {
  const gemId = attr(el, 'gemId');
  const skillId = attr(el, 'skillId');
  return {
    name: gemDisplayName(attr(el, 'nameSpec'), gemId, skillId),
    gemId,
    skillId,
    level: gemLevel(el),
    quality: intAttr(el, 'quality', 0),
    enabled: boolAttr(el, 'enabled', true),
    support: isSupportGem(gemId, skillId),
  };
}

function parseSkills(skillsEl, mainSocketGroup) {
  const sets = childElements(skillsEl, 'SkillSet');
  // Older builds put <Skill> directly under <Skills>.
  const setEl = sets.length ? pickById(sets, attr(skillsEl, 'activeSkillSet', '1')) : skillsEl;
  const groups = childElements(setEl, 'Skill').slice(0, LIMITS.groups).map((el, i) => {
    const gems = childElements(el, 'Gem').slice(0, LIMITS.gemsPerGroup).map(parseGem);
    const slot = attr(el, 'slot');
    return {
      index: i + 1,
      label: clip(attr(el, 'label')),
      slot: slot && slot !== 'nil' ? clip(slot) : '',
      source: parseSkillSource(attr(el, 'source')),
      enabled: boolAttr(el, 'enabled', true),
      mainActiveSkill: intAttr(el, 'mainActiveSkill', 1),
      isMain: i + 1 === mainSocketGroup,
      gems,
    };
  });
  return { groups, mainSkill: pickMainSkill(groups, mainSocketGroup) };
}

/** Build@mainSocketGroup is 1-based into the groups; Skill@mainActiveSkill picks among its active gems. */
export function pickMainSkill(groups, mainSocketGroup) {
  const group = groups[mainSocketGroup - 1] || groups[0];
  if (!group) return null;
  const actives = group.gems.filter((g) => !g.support);
  const enabledActives = actives.filter((g) => g.enabled);
  const pool = enabledActives.length ? enabledActives : actives;
  const gem = pool[group.mainActiveSkill - 1] || pool[0] || null;
  return { groupIndex: group.index, name: gem ? gem.name : group.label || `Group ${group.index}`, gem };
}

// ---------------------------------------------------------------------------
// Items
// ---------------------------------------------------------------------------

const META_LINE = new RegExp(
  '^(' +
    [
      'Rarity',
      'Unique ID',
      'Item Level',
      'Quality(?: \\([^)]*\\))?',
      'Sockets',
      'LevelReq',
      'Level Req',
      'Rune',
      'Radius',
      'Limited to',
      'League',
      'Source',
      'Variant',
      'Selected Variant',
      'Has Alt Variant(?: Two| Three| Four| Five)?',
      'Selected Alt Variant(?: Two| Three| Four| Five)?',
      'Upgrade',
      'Prefix',
      'Suffix',
      'Crafted',
      'Catalyst',
      'CatalystQuality',
      'Talisman Tier',
      'Armour',
      'Evasion',
      'Evasion Rating',
      'Energy Shield',
      'Ward',
      'Spirit',
      'Requires',
      'Requirements',
      'Item Class',
      'Cluster Jewel Skill',
      'Cluster Jewel Node Count',
      'Jewel Node Count',
      '\\w*BasePercentile',
      'Charm Slots',
      'Note',
      'Stack Size',
      'Item Tier',
    ].join('|') +
    ')\\s*:',
  'i'
);

const FLAG_LINES = new Set(['Corrupted', 'Twice Corrupted', 'Mirrored', 'Split', 'Sanctified', 'Unidentified']);

/** Strip leading PoB tags like {range:0.5}{crafted}{tags:x}{variant:1,2}. */
export function stripTags(line) {
  const tags = {};
  let s = line;
  for (;;) {
    const m = /^\{([^{}]*)\}/.exec(s);
    if (!m) break;
    const body = m[1];
    const colon = body.indexOf(':');
    if (colon >= 0) tags[body.slice(0, colon).trim().toLowerCase()] = body.slice(colon + 1).trim();
    else if (body.trim()) tags[body.trim().toLowerCase()] = true;
    s = s.slice(m[0].length);
  }
  // Any stray inline tags left in the middle of the line.
  s = s.replace(/\{[^{}]*\}/g, '');
  return { text: s.trim(), tags };
}

function roundTo(v, decimals) {
  const f = Math.pow(10, decimals);
  return Math.floor(v * f + 0.5) / f;
}

/** Replace "(min-max)" spans with the value at `range` (0..1), as PoB does. */
export function applyRanges(text, range = 0.5) {
  const r = Number.isFinite(range) ? Math.min(1, Math.max(0, range)) : 0.5;
  const out = text.replace(/\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)/g, (_, a, b) => {
    const min = Number(a);
    const max = Number(b);
    const decimals = Math.max((a.split('.')[1] || '').length, (b.split('.')[1] || '').length);
    const v = roundTo(min + (max - min) * r, decimals);
    return decimals ? v.toFixed(decimals) : String(v);
  });
  return out.replace(/\+-/g, '-').replace(/--(\d)/g, '+$1');
}

function tagList(value) {
  return String(value)
    .split(',')
    .map((v) => v.trim())
    .filter(Boolean);
}

/** Port of PoB's ItemClass:CheckModLineVariant (main, alt, version and base variants). */
export function variantMatches(tags, sel) {
  if ('version' in tags && sel.version !== null && !tagList(tags.version).includes(sel.version)) return false;
  if ('base' in tags && sel.base !== null && !tagList(tags.base).includes(sel.base)) return false;
  if (!('variant' in tags) || sel.variant === null) return true;
  const list = tagList(tags.variant);
  return [sel.variant, ...sel.alts].some((v) => v !== null && list.includes(v));
}

const ALT_SUFFIXES = ['', ' Two', ' Three', ' Four', ' Five'];

function variantSelection(lines) {
  const find = (re) => {
    for (const l of lines) {
      const m = re.exec(l);
      if (m) return m[1];
    }
    return null;
  };
  const alts = [];
  for (const suffix of ALT_SUFFIXES) {
    const has = lines.some((l) => l.toLowerCase() === `has alt variant${suffix.toLowerCase()}: true`);
    if (has) alts.push(find(new RegExp(`^Selected Alt Variant${suffix}:\\s*(\\d+)\\s*$`, 'i')));
  }
  return {
    variant: find(/^Selected Variant:\s*(\d+)/i),
    alts,
    version: find(/^Selected Version:\s*(\d+)/i),
    base: find(/^Selected Base Variant:\s*(\d+)/i),
  };
}

/**
 * Parse an item's raw PoB text.
 * Returns { rarity, name, base, implicits: [Mod], explicits: [Mod], flags: [string] }
 * where Mod = { text, raw, kind } and kind is '', 'crafted', 'enchant', 'rune', 'fractured', 'desecrated'.
 */
export function parseItemText(raw) {
  const lines = String(raw ?? '')
    .split(/\r?\n/, LIMITS.itemLines)
    .map((l) => clip(l.trim(), LIMITS.lineChars))
    .filter((l) => l.length);
  const item = { rarity: 'NORMAL', name: '', base: '', implicits: [], explicits: [], flags: [] };
  let i = 0;
  // Game-copied text may start with "Item Class:"; skip until the Rarity line.
  const rarityAt = lines.findIndex((l, idx) => idx < 4 && /^Rarity:/i.test(l));
  if (rarityAt >= 0) {
    item.rarity = lines[rarityAt].slice('Rarity:'.length).trim().toUpperCase() || 'NORMAL';
    i = rarityAt + 1;
  }
  const nameLine = () => (i < lines.length ? stripTags(lines[i++]).text : '');
  if (item.rarity === 'RARE' || item.rarity === 'UNIQUE' || item.rarity === 'RELIC') {
    item.name = nameLine();
    if (i < lines.length && !META_LINE.test(lines[i]) && !/^Implicits:/i.test(lines[i])) item.base = nameLine();
  } else {
    item.base = nameLine();
  }

  const selected = variantSelection(lines);
  const hasImplicitLine = lines.some((l, idx) => idx >= i && /^Implicits:\s*\d+/i.test(l));

  let implicitsLeft = 0;
  let inMods = !hasImplicitLine;
  for (; i < lines.length; i++) {
    const line = lines[i];
    const im = /^Implicits:\s*(\d+)/i.exec(line);
    if (im) {
      implicitsLeft = parseInt(im[1], 10);
      inMods = true;
      continue;
    }
    if (FLAG_LINES.has(line)) {
      item.flags.push(line);
      continue;
    }
    if (META_LINE.test(line) || /^[A-Z][a-z]+ Item$/.test(line)) continue;
    if (!inMods) continue;
    const { text, tags } = stripTags(line);
    // PoB keeps "Requires Class" lines outside the implicit count.
    if (/^Requires Class\b/i.test(text)) continue;
    const isImplicit = implicitsLeft > 0 || 'implicit' in tags;
    if (implicitsLeft > 0) implicitsLeft--;
    if ('disabled' in tags) continue;
    if (!variantMatches(tags, selected)) continue;
    if (!text) continue;
    const range = 'range' in tags ? parseFloat(tags.range) : 0.5;
    const kind = ['crafted', 'enchant', 'rune', 'fractured', 'desecrated', 'mutated'].find((k) => k in tags) || '';
    const mod = { text: applyRanges(text, range), raw: text, kind };
    (isImplicit ? item.implicits : item.explicits).push(mod);
  }
  return item;
}

function parseItems(itemsEl, tree) {
  const byId = new Map();
  for (const el of childElements(itemsEl, 'Item')) byId.set(attr(el, 'id'), el);
  const sets = childElements(itemsEl, 'ItemSet');
  // Older builds put <Slot> directly under <Items>.
  const setEl = sets.length ? pickById(sets, attr(itemsEl, 'activeItemSet', '1')) : itemsEl;
  // Parse each item once, however many slots point at it.
  const parsed = new Map();
  const parseOnce = (id) => {
    if (!parsed.has(id)) parsed.set(id, parseItemText(ownText(byId.get(id))));
    return parsed.get(id);
  };
  const out = [];
  const seenSlots = new Set();
  for (const slot of childElements(setEl, 'Slot')) {
    if (seenSlots.size >= LIMITS.slots) break;
    const itemId = attr(slot, 'itemId', '0');
    const name = clip(attr(slot, 'name', 'Item'), 40);
    if (!itemId || itemId === '0' || seenSlots.has(name) || !byId.has(itemId)) continue;
    seenSlots.add(name);
    out.push({ slot: name, itemId: Number(itemId), ...parseOnce(itemId) });
  }
  // Jewels socketed in the passive tree.
  for (const sock of tree ? tree.sockets : []) {
    const id = String(sock.itemId);
    if (!byId.has(id)) continue;
    out.push({ slot: 'Jewel socket', nodeId: sock.nodeId, itemId: sock.itemId, ...parseOnce(id) });
  }
  return out;
}

// ---------------------------------------------------------------------------
// Passive tree
// ---------------------------------------------------------------------------

export function parseNodeList(s) {
  const out = new Set();
  for (const part of String(s || '').split(',')) {
    const n = parseInt(part.trim(), 10);
    if (Number.isFinite(n)) out.add(n);
  }
  return out;
}

function parseTree(treeEl) {
  const specs = childElements(treeEl, 'Spec');
  const idx = intAttr(treeEl, 'activeSpec', 1);
  // PoB clamps an out-of-range activeSpec to the last spec.
  const spec = specs.length ? specs[Math.min(Math.max(idx, 1), specs.length) - 1] : null;
  if (!spec) return null;
  const attrOverrides = new Map();
  // a choice passive's option: <VariantOverride nodeId="57008" effectId="25284"/>
  const variantOverrides = new Map();
  for (const v of childElements(firstChild(spec, 'Overrides'), 'VariantOverride')) {
    const nodeId = intAttr(v, 'nodeId', 0);
    const effectId = intAttr(v, 'effectId', 0);
    if (nodeId > 0 && effectId > 0) variantOverrides.set(nodeId, effectId);
  }
  const ov = firstChild(firstChild(spec, 'Overrides'), 'AttributeOverride');
  if (ov) {
    for (const [key, label] of [
      ['strNodes', 'Strength'],
      ['dexNodes', 'Dexterity'],
      ['intNodes', 'Intelligence'],
    ]) {
      for (const id of parseNodeList(attr(ov, key))) attrOverrides.set(id, label);
    }
  }
  const sockets = [];
  const seenSockets = new Set();
  for (const s of childElements(firstChild(spec, 'Sockets'), 'Socket')) {
    if (sockets.length >= LIMITS.sockets) break;
    const itemId = intAttr(s, 'itemId', 0);
    const nodeId = intAttr(s, 'nodeId', 0);
    if (itemId > 0 && nodeId > 0 && !seenSockets.has(nodeId)) {
      seenSockets.add(nodeId);
      sockets.push({ nodeId, itemId });
    }
  }
  return {
    title: attr(spec, 'title'),
    treeVersion: attr(spec, 'treeVersion'),
    classId: intAttr(spec, 'classId', -1),
    ascendClassId: intAttr(spec, 'ascendClassId', 0),
    nodes: parseNodeList(attr(spec, 'nodes')),
    attrOverrides,
    variantOverrides,
    sockets,
  };
}

/** Strip PoB colour codes (^7, ^xRRGGBB) from notes. */
export function cleanNotes(s) {
  return String(s || '')
    .replace(/\^x[0-9a-fA-F]{6}/g, '')
    .replace(/\^\d/g, '')
    .replace(/\r\n/g, '\n')
    .trim();
}
