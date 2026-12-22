// Side-by-side comparison of two parsed builds (from pob.js parseBuild / decodePobCode).
// Pure functions only (no DOM), so the diff logic can be unit-tested. Text in the results comes
// from untrusted builds; callers must render it with textContent.

import { formatNumber, headlineStats } from './pob.js';
import { allocatedSummary, resolveAscendancy } from './tree.js';

/** Title and meta line for a build, as shown in the build header. */
export function buildHeader(build, treeData) {
  const asc = resolveAscendancy(treeData, build);
  const who = asc || build.className || 'Unknown class';
  const skill = build.mainSkill ? build.mainSkill.name : '';
  const parts = [];
  if (build.level) parts.push(`Level ${build.level}`);
  if (build.className) parts.push(asc ? `${build.className} (${asc})` : build.className);
  if (skill) parts.push(`Main skill: ${skill}`);
  return {
    title: skill ? `${skill} ${who}` : who,
    meta: parts.join(' · '),
    className: build.className || '',
    ascendancy: asc || '',
    level: build.level || 0,
    mainSkill: skill,
  };
}

// ---------------------------------------------------------------------------
// Stats
// ---------------------------------------------------------------------------

// Every headline stat in pob.js (DPS, pools, defences, resistances, movement speed) is
// higher-is-better; add a stat name here if a lower-is-better one is ever added.
const LOWER_IS_BETTER = new Set();

function signed(text, n) {
  return n > 0 ? `+${text}` : n < 0 ? `-${text.replace(/^-/, '')}` : text;
}

function pctText(pct) {
  const abs = Math.abs(pct);
  const body = abs >= 10 ? formatNumber(Math.round(abs)) : trim1(abs);
  return signed(body, pct) + '%';
}

function trim1(n) {
  return n.toFixed(1).replace(/\.0$/, '');
}

/**
 * Difference of B against A for one headline stat.
 * Returns { delta, text, better } where better is 'a', 'b', 'same' or '' (not comparable),
 * and text starts with ▲ (B higher), ▼ (B lower) or = (same) so the direction is readable without colour.
 */
export function diffStat(kind, a, b, stat = '') {
  if (typeof a !== 'number' || typeof b !== 'number' || Number.isNaN(a) || Number.isNaN(b)) {
    return { delta: null, text: '–', better: '' };
  }
  if (a === b) return { delta: 0, text: '= same', better: 'same' };
  const higher = b > a;
  const arrow = higher ? '▲' : '▼';
  const lowerBetter = LOWER_IS_BETTER.has(stat);
  const better = higher !== lowerBetter ? 'b' : 'a';
  if (!Number.isFinite(a) || !Number.isFinite(b)) {
    return { delta: b - a, text: `${arrow} ${higher ? 'higher' : 'lower'}`, better };
  }
  let text;
  let delta = b - a;
  if (kind === 'resist') {
    text = `${signed(String(Math.round(Math.abs(delta))), delta)} pts`;
  } else if (kind === 'movespeed') {
    delta = (b - a) * 100;
    text = `${signed(String(Math.round(Math.abs(delta))), delta)} pts`;
  } else {
    const abs = signed(formatNumber(Math.abs(delta)), delta);
    text = a > 0 ? `${pctText((delta / a) * 100)} (${abs})` : abs;
  }
  // A difference that rounds to zero reads as "same".
  if (/^[+-]?0(%| pts)?( \([+-]?0\))?$/.test(text)) return { delta, text: '= same', better: 'same' };
  return { delta, text: `${arrow} ${text}`, better };
}

/** Headline stats of both builds, matched by label: [{ label, kind, element, a, b, diff }]. */
export function compareStats(statsA, statsB) {
  const listA = headlineStats(statsA);
  const listB = headlineStats(statsB);
  const byA = new Map(listA.map((s) => [s.label, s]));
  const byB = new Map(listB.map((s) => [s.label, s]));
  // Canonical order: headline order over the union of both builds' stats.
  const order = headlineStats(new Map([...statsB, ...statsA])).map((s) => s.label);
  for (const s of [...listA, ...listB]) if (!order.includes(s.label)) order.push(s.label);
  return order.map((label) => {
    const sa = byA.get(label) || null;
    const sb = byB.get(label) || null;
    const ref = sa || sb;
    return {
      label,
      kind: ref.kind,
      element: ref.element,
      stat: ref.stat,
      a: sa ? { value: sa.value, text: sa.text, tone: sa.tone } : null,
      b: sb ? { value: sb.value, text: sb.text, tone: sb.tone } : null,
      diff: diffStat(ref.kind, sa ? sa.value : null, sb ? sb.value : null, ref.stat),
    };
  });
}

// ---------------------------------------------------------------------------
// Main skill and supports
// ---------------------------------------------------------------------------

function mainGroup(build) {
  const ms = build.mainSkill;
  if (!ms || !build.skills) return null;
  return build.skills.groups.find((g) => g.index === ms.groupIndex) || null;
}

function skillSide(build) {
  const group = mainGroup(build);
  const supports = group
    ? group.gems
        .filter((g) => g.support)
        .map((g) => ({ name: g.name, skillId: g.skillId || '', level: g.level, enabled: g.enabled }))
    : [];
  const gem = build.mainSkill && build.mainSkill.gem;
  return { name: build.mainSkill ? build.mainSkill.name : '', skillId: (gem && gem.skillId) || '', supports };
}

const key = (s) => String(s).trim().toLowerCase();

/** Split two name lists into only-A, only-B and shared (case-insensitive, order kept). */
export function splitNames(namesA, namesB) {
  const setA = new Set(namesA.map(key));
  const setB = new Set(namesB.map(key));
  const uniq = (list) => {
    const seen = new Set();
    return list.filter((n) => !seen.has(key(n)) && seen.add(key(n)));
  };
  return {
    onlyA: uniq(namesA.filter((n) => !setB.has(key(n)))),
    onlyB: uniq(namesB.filter((n) => !setA.has(key(n)))),
    shared: uniq(namesA.filter((n) => setB.has(key(n)))),
  };
}

/** Main skill of each build and how their (enabled) supports differ. */
export function compareSkills(a, b) {
  const sa = skillSide(a);
  const sb = skillSide(b);
  const enabled = (side) => side.supports.filter((s) => s.enabled).map((s) => s.name);
  return {
    a: sa,
    b: sb,
    sameSkill: !!sa.name && key(sa.name) === key(sb.name),
    supports: splitNames(enabled(sa), enabled(sb)),
  };
}

// ---------------------------------------------------------------------------
// Passives
// ---------------------------------------------------------------------------

/** Keystones, notables and ascendancy notables: only in A / only in B / shared. Null without tree data. */
export function comparePassives(a, b, treeData) {
  if (!treeData || !treeData.nodes) return null;
  const sumA = allocatedSummary(treeData, a.tree ? a.tree.nodes : new Set(), a.tree ? a.tree.variantOverrides : undefined);
  const sumB = allocatedSummary(treeData, b.tree ? b.tree.nodes : new Set(), b.tree ? b.tree.variantOverrides : undefined);
  const split = (la, lb) => {
    const idsB = new Set(lb.map((n) => n.id));
    const idsA = new Set(la.map((n) => n.id));
    return {
      onlyA: la.filter((n) => !idsB.has(n.id)).map((n) => n.name),
      onlyB: lb.filter((n) => !idsA.has(n.id)).map((n) => n.name),
      shared: la.filter((n) => idsB.has(n.id)).map((n) => n.name),
    };
  };
  return {
    points: [sumA.points, sumB.points],
    ascPoints: [sumA.ascPoints, sumB.ascPoints],
    keystones: split(sumA.keystones, sumB.keystones),
    notables: split(sumA.notables, sumB.notables),
    ascendancy: split(sumA.ascendancy, sumB.ascendancy),
  };
}

// ---------------------------------------------------------------------------
// Gear
// ---------------------------------------------------------------------------

const SLOT_ORDER = [
  'Weapon 1',
  'Weapon 2',
  'Weapon 1 Swap',
  'Weapon 2 Swap',
  'Weapon 1 Set 3',
  'Weapon 2 Set 3',
  'Helmet',
  'Body Armour',
  'Gloves',
  'Boots',
  'Amulet',
  'Ring 1',
  'Ring 2',
  'Ring 3',
  'Belt',
  'Charm 1',
  'Charm 2',
  'Charm 3',
  'Flask 1',
  'Flask 2',
];

function itemSide(it) {
  const mods = [...it.implicits, ...it.explicits].map((m) => m.text);
  return {
    name: it.name || '',
    base: it.base || '',
    rarity: (it.rarity || 'NORMAL').toLowerCase().replace(/[^a-z]/g, ''),
    signature: [it.rarity, it.name, it.base, ...mods, ...it.flags].join('\n'),
  };
}

function slotKey(it) {
  return it.nodeId ? `jewel:${it.nodeId}` : `slot:${it.slot}`;
}

function slotLabel(it, treeData) {
  if (!it.nodeId) return it.slot;
  const node = treeData && treeData.nodes ? treeData.nodes[String(it.nodeId)] : null;
  return node ? `Jewel socket (${node.n})` : 'Jewel socket';
}

/**
 * Equipped items by slot: [{ slot, a, b, status }] where status is 'same', 'mods' (same item name
 * and base, different mods), 'different', 'onlyA' or 'onlyB'.
 */
export function compareGear(a, b, treeData) {
  const rows = new Map();
  const add = (it, side) => {
    const k = slotKey(it);
    if (!rows.has(k)) rows.set(k, { key: k, slot: slotLabel(it, treeData), jewel: !!it.nodeId, a: null, b: null });
    const row = rows.get(k);
    if (!row[side]) row[side] = itemSide(it);
  };
  for (const it of a.items || []) add(it, 'a');
  for (const it of b.items || []) add(it, 'b');
  const rank = (row) => {
    if (row.jewel) return SLOT_ORDER.length + 1;
    const i = SLOT_ORDER.indexOf(row.slot);
    return i === -1 ? SLOT_ORDER.length : i;
  };
  const list = [...rows.values()];
  const index = new Map(list.map((r, i) => [r, i]));
  list.sort((x, y) => rank(x) - rank(y) || index.get(x) - index.get(y));
  return list.map((row) => {
    let status;
    if (!row.b) status = 'onlyA';
    else if (!row.a) status = 'onlyB';
    else if (row.a.signature === row.b.signature) status = 'same';
    else if (row.a.name === row.b.name && row.a.base === row.b.base) status = 'mods';
    else status = 'different';
    const strip = (s) => (s ? { name: s.name, base: s.base, rarity: s.rarity } : null);
    return { slot: row.slot, a: strip(row.a), b: strip(row.b), status };
  });
}

export const GEAR_STATUS_TEXT = {
  same: 'Same',
  mods: 'Different mods',
  different: 'Different item',
  onlyA: 'Only in A',
  onlyB: 'Only in B',
};

// ---------------------------------------------------------------------------
// Everything
// ---------------------------------------------------------------------------

/** Full comparison of two parsed builds. treeData may be null while it is still loading. */
export function compareBuilds(a, b, treeData = null) {
  return {
    headers: [buildHeader(a, treeData), buildHeader(b, treeData)],
    stats: compareStats(a.stats, b.stats),
    skills: compareSkills(a, b),
    passives: comparePassives(a, b, treeData),
    gear: compareGear(a, b, treeData),
  };
}

/** "#compare=A,B" -> [A, B], or null if the hash is not a valid compare link. */
export function parseCompareHash(hash) {
  const s = String(hash || '');
  const at = s.indexOf('#compare=');
  if (at === -1) return null;
  let raw = s.slice(at + '#compare='.length);
  try {
    raw = decodeURIComponent(raw);
  } catch {
    // keep as-is
  }
  const parts = raw.split(',').map((p) => p.replace(/\s+/g, ''));
  if (parts.length !== 2 || !parts[0] || !parts[1]) return null;
  return parts;
}
