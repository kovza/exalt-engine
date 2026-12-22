// Share image: draws a 1200x630 build summary card on a canvas and exports it as PNG.
// Everything taken from the build is untrusted text. It is only ever drawn with fillText
// (canvas text cannot run code) and is cleaned and capped with clip() first.
//
// Usage from app.js (example wiring; `current` and `treeData` are app.js's own variables):
//
//   import { shareCardBlob, shareCardFileName } from './sharecard.js';
//
//   // "Share image": download a PNG.
//   async function downloadShareImage() {
//     if (!current) return;
//     const blob = await shareCardBlob(current.build, { treeData, scale: 2 });
//     const url = URL.createObjectURL(blob);
//     const a = document.createElement('a');
//     a.href = url;
//     a.download = shareCardFileName(current.build, { treeData });
//     document.body.append(a);
//     a.click();
//     a.remove();
//     setTimeout(() => URL.revokeObjectURL(url), 10000);
//   }
//
//   // "Copy image": only show the button where image clipboard writes exist.
//   const canCopyImage = typeof ClipboardItem === 'function' && !!(navigator.clipboard && navigator.clipboard.write);
//   async function copyShareImage() {
//     if (!current) return;
//     // Pass the Promise itself (not an awaited Blob): Safari only allows the write if the
//     // ClipboardItem is created synchronously inside the click handler.
//     const item = new ClipboardItem({ 'image/png': shareCardBlob(current.build, { treeData }) });
//     try {
//       await navigator.clipboard.write([item]);
//       setStatus('Image copied.');
//     } catch {
//       setStatus('Could not copy the image; use "Share image" to download it instead.');
//     }
//   }
//
// Portraits: pass an already loaded HTMLImageElement as `portrait`; this module never fetches
// images. A cross-origin portrait must be loaded with img.crossOrigin = 'anonymous' (and served
// with CORS headers), or it taints the canvas and toBlob fails. shareCardBlob catches that and
// redraws the card without the portrait instead of rejecting; drawShareCard on your own canvas
// does not. The viewer's Content-Security-Policy (img-src) must also allow the portrait's origin.
// The main skill's icon works the same way: pass a loaded HTMLImageElement as `skillIcon`.

import { clip, headlineStats } from './pob.js';
import { resolveAscendancy, allocatedSummary, shortArc } from './tree.js';

export const CARD_WIDTH = 1200;
export const CARD_HEIGHT = 630;
// Exalt Engine's website, in the image's footer (plain text: the pages' footers say it too).
export const SITE_ADDRESS = 'exaltengine.com';

const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';

// Colours from viewer.css and tree.js.
const C = {
  bg: '#0d1016',
  panel: '#151a23',
  panel2: '#1b2130',
  border: '#283044',
  text: '#dfe3ec',
  muted: '#8d96aa',
  accent: '#e0b450',
  accent2: '#f3d27c',
  good: '#6fd38a',
  warn: '#e7c35a',
  bad: '#ff6b6b',
  fire: '#ff8a5c',
  cold: '#6cc3ff',
  lightning: '#ffe066',
  chaos: '#c88cff',
  keystone: '#ffb27a',
  treeBg: '#0b0d12',
  edge: '#2b3140',
  edgeAlloc: '#e0b450',
};

const TREE_NODE = {
  // [world radius, min radius in px, idle fill, idle stroke, allocated fill, allocated stroke]
  Normal: [34, 1.3, '#4b5366', null, '#e3b64c', null],
  Attribute: [30, 1.3, '#3b4252', null, '#c9a04a', null],
  Notable: [56, 2.4, '#68718a', null, '#ffd76e', '#fff3c4'],
  Keystone: [82, 3.6, '#6f5f9c', null, '#ff9a4a', '#ffe0bd'],
  Socket: [52, 2.4, null, '#5f97c2', '#2c5b7d', '#8fd6ff'],
  ClassStart: [130, 4, null, '#7d8698', null, '#f0c75e'],
};

// ---------------------------------------------------------------------------
// Pure helpers (exported for tests)
// ---------------------------------------------------------------------------

/** One clean line of untrusted text: no control or direction-override characters, capped with clip(). */
export function cleanText(s, max = 120) {
  const str = String(s ?? '')
    .replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, ' ')
    .replace(/[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  // clip() counts UTF-16 units; drop a half surrogate pair it may leave before the ellipsis.
  return clip(str, max).replace(/[\ud800-\udbff](?=…$)/, '');
}

/**
 * Shorten `text` so measure(result) <= maxWidth, ending it with an ellipsis when cut.
 * Cuts between code points (never inside a surrogate pair). Returns '' if not even the ellipsis fits.
 */
export function fitText(text, maxWidth, measure, ellipsis = '…') {
  const s = String(text ?? '');
  if (!s) return '';
  if (measure(s) <= maxWidth) return s;
  if (measure(ellipsis) > maxWidth) return '';
  const chars = Array.from(s);
  let lo = 0;
  let hi = chars.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (measure(chars.slice(0, mid).join('').trimEnd() + ellipsis) <= maxWidth) lo = mid;
    else hi = mid - 1;
  }
  return chars.slice(0, lo).join('').trimEnd() + ellipsis;
}

/**
 * Join as many names as fit in maxWidth, adding "+N more" for the rest.
 * Returns '' for an empty list; the first name is truncated if even it does not fit.
 */
export function fitList(names, maxWidth, measure, sep = ' · ') {
  const list = (names || []).filter((n) => n);
  if (!list.length) return '';
  const all = list.join(sep);
  if (measure(all) <= maxWidth) return all;
  // Not everything fits, so every prefix needs room for its "+N more".
  const more = (n) => (n > 0 ? `${sep}+${n} more` : '');
  let text = '';
  for (let i = 0; i < list.length; i++) {
    const next = text ? text + sep + list[i] : list[i];
    const rest = list.length - i - 1;
    if (measure(next + more(rest)) <= maxWidth) {
      text = next;
      continue;
    }
    if (!text) return fitText(list[0], maxWidth - measure(more(rest)), measure) + more(rest);
    return text + more(list.length - i);
  }
  return text;
}

const PRIMARY_ORDER = ['DPS', 'Life', 'Energy Shield', 'Effective HP', 'Spirit', 'Mana', 'Armour', 'Evasion', 'Movement speed'];

/**
 * Which headline stats go on the card, in drawing order (rows of `perRow`):
 * first the best `perRow` non-resistance stats (DPS, Life, ES, EHP, ...), then the resistances,
 * then any remaining stats, up to `max`.
 */
export function pickCardStats(list, { max = 8, perRow = 4 } = {}) {
  const items = Array.isArray(list) ? list.filter((s) => s && s.label && s.text) : [];
  const rank = (s) => {
    const i = PRIMARY_ORDER.indexOf(s.label);
    return i === -1 ? PRIMARY_ORDER.length : i;
  };
  const others = items.filter((s) => s.kind !== 'resist').sort((a, b) => rank(a) - rank(b));
  const resists = items.filter((s) => s.kind === 'resist');
  return [...others.slice(0, perRow), ...resists, ...others.slice(perRow)].slice(0, max);
}

/**
 * Fit world points [{x, y}] into a screen box {x, y, w, h}, keeping the aspect ratio and centring.
 * Extents below `minExtent` world units are padded so a tiny tree is not zoomed in absurdly.
 * Returns { scale, ox, oy, project(x, y) -> [sx, sy] } or null when there is nothing to fit.
 */
export function fitProjection(points, box, { pad = 0.06, minExtent = 1500 } = {}) {
  if (!box || !(box.w > 0) || !(box.h > 0)) return null;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of points || []) {
    if (!p || !Number.isFinite(p.x) || !Number.isFinite(p.y)) continue;
    minX = Math.min(minX, p.x);
    minY = Math.min(minY, p.y);
    maxX = Math.max(maxX, p.x);
    maxY = Math.max(maxY, p.y);
  }
  if (minX === Infinity) return null;
  const bw = Math.max(maxX - minX, minExtent);
  const bh = Math.max(maxY - minY, minExtent);
  const scale = Math.min(box.w / (bw * (1 + 2 * pad)), box.h / (bh * (1 + 2 * pad)));
  const ox = box.x + box.w / 2 - ((minX + maxX) / 2) * scale;
  const oy = box.y + box.h / 2 - ((minY + maxY) / 2) * scale;
  return { scale, ox, oy, project: (x, y) => [x * scale + ox, y * scale + oy] };
}

function slug(s) {
  return String(s ?? '')
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
    .replace(/-+$/, '');
}

/** Everything the card shows, as plain cleaned strings. Never throws on partial builds. */
export function shareCardModel(build, { treeData = null, title = '' } = {}) {
  const b = build && typeof build === 'object' ? build : {};
  let asc = '';
  try {
    asc = treeData ? resolveAscendancy(treeData, b) : b.ascendancy || '';
  } catch {
    asc = b.ascendancy || '';
  }
  asc = cleanText(asc, 60);
  const className = cleanText(b.className, 60);
  const who = asc || className || 'Unknown class';
  const skillName = cleanText(b.mainSkill && b.mainSkill.name, 80);

  const meta = [];
  if (Number.isFinite(b.level) && b.level > 0) meta.push(`Level ${Math.round(b.level)}`);
  if (className) meta.push(asc ? `${className} (${asc})` : className);
  else if (asc) meta.push(asc);

  let stats = [];
  try {
    stats = b.stats instanceof Map ? pickCardStats(headlineStats(b.stats)) : [];
  } catch {
    stats = [];
  }

  const groups = (b.skills && Array.isArray(b.skills.groups) ? b.skills.groups : []).filter((g) => g && Array.isArray(g.gems));
  const mainGroup = b.mainSkill ? groups.find((g) => g.index === b.mainSkill.groupIndex) : null;
  const gem = b.mainSkill && b.mainSkill.gem;
  const gemBits = [];
  if (gem && gem.level) gemBits.push(`Level ${gem.level}`);
  if (gem && gem.quality) gemBits.push(`${gem.quality}% quality`);
  const supports = mainGroup
    ? mainGroup.gems.filter((g) => g.support && g.enabled !== false).map((g) => cleanText(g.name, 60)).filter(Boolean)
    : [];
  const otherSkills = [];
  for (const g of groups) {
    if (g === mainGroup || g.enabled === false) continue;
    for (const x of g.gems) {
      const name = cleanText(x.name, 60);
      if (!x.support && x.enabled !== false && name && name !== skillName && !otherSkills.includes(name)) otherSkills.push(name);
    }
  }

  let passives = null;
  const spec = b.tree;
  if (treeData && treeData.nodes && spec && spec.nodes) {
    try {
      const sum = allocatedSummary(treeData, new Set(spec.nodes), spec.variantOverrides);
      const names = (list) => list.map((n) => cleanText(n.name, 60)).filter(Boolean);
      passives = {
        points: sum.points,
        ascPoints: sum.ascPoints,
        keystones: names(sum.keystones),
        ascendancy: names(sum.ascendancy),
        notables: names(sum.notables),
      };
    } catch {
      passives = null;
    }
  }

  const custom = cleanText(title, 120);
  return {
    title: custom || (skillName ? `${skillName} ${who}` : who),
    meta: meta.join(' · '),
    initials: Array.from(className || asc || '?').slice(0, 2).join(''),
    stats,
    skill: skillName ? { name: skillName, detail: gemBits.join(' · '), supports } : null,
    otherSkills,
    passives,
  };
}

/** A safe download name such as "spark-stormweaver.png". */
export function shareCardFileName(build, opts = {}) {
  let title = '';
  try {
    title = shareCardModel(build, opts).title;
  } catch {
    title = '';
  }
  return `${slug(title) || 'exalt-engine-build'}.png`;
}

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------

function font(weight, size) {
  return `${weight} ${size}px ${FONT}`;
}

function roundRectPath(ctx, x, y, w, h, r) {
  const rr = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function panel(ctx, x, y, w, h, { fill = C.panel, stroke = C.border, r = 10 } = {}) {
  roundRectPath(ctx, x, y, w, h, r);
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  if (stroke) {
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1;
    ctx.stroke();
  }
}

function setSpacing(ctx, px) {
  if ('letterSpacing' in ctx) ctx.letterSpacing = `${px}px`;
}

/** Draw untrusted text, fitted to maxWidth. Returns the drawn width. */
function text(ctx, str, x, y, { size = 16, weight = 400, color = C.text, maxWidth = Infinity, align = 'left', spacing = 0 } = {}) {
  ctx.font = font(weight, size);
  setSpacing(ctx, spacing);
  ctx.fillStyle = color;
  ctx.textAlign = align;
  const measure = (s) => ctx.measureText(s).width;
  const fitted = Number.isFinite(maxWidth) ? fitText(str, maxWidth, measure) : String(str);
  if (fitted) ctx.fillText(fitted, x, y);
  const w = fitted ? measure(fitted) : 0;
  setSpacing(ctx, 0);
  ctx.textAlign = 'left';
  return w;
}

function measureWith(ctx, size, weight, spacing = 0) {
  return (s) => {
    ctx.font = font(weight, size);
    setSpacing(ctx, spacing);
    const w = ctx.measureText(s).width;
    setSpacing(ctx, 0);
    return w;
  };
}

function diamond(ctx, cx, cy, r, color, lineWidth = 2) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(Math.PI / 4);
  roundRectPath(ctx, -r, -r, 2 * r, 2 * r, r * 0.25);
  const g = ctx.createLinearGradient(-r, -r, r, r);
  g.addColorStop(0, 'rgba(224, 180, 80, 0.45)');
  g.addColorStop(1, 'rgba(224, 180, 80, 0)');
  ctx.fillStyle = g;
  ctx.fill();
  ctx.strokeStyle = color;
  ctx.lineWidth = lineWidth;
  ctx.stroke();
  ctx.restore();
}

function drawBackground(ctx) {
  ctx.fillStyle = C.bg;
  ctx.fillRect(0, 0, CARD_WIDTH, CARD_HEIGHT);
  const glow = ctx.createRadialGradient(150, 40, 0, 150, 40, 700);
  glow.addColorStop(0, 'rgba(224, 180, 80, 0.13)');
  glow.addColorStop(1, 'rgba(224, 180, 80, 0)');
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, CARD_WIDTH, CARD_HEIGHT);
  const glow2 = ctx.createRadialGradient(1050, 600, 0, 1050, 600, 600);
  glow2.addColorStop(0, 'rgba(108, 195, 255, 0.06)');
  glow2.addColorStop(1, 'rgba(108, 195, 255, 0)');
  ctx.fillStyle = glow2;
  ctx.fillRect(0, 0, CARD_WIDTH, CARD_HEIGHT);
  const bar = ctx.createLinearGradient(0, 0, CARD_WIDTH, 0);
  bar.addColorStop(0, C.accent);
  bar.addColorStop(0.6, 'rgba(224, 180, 80, 0.25)');
  bar.addColorStop(1, 'rgba(224, 180, 80, 0)');
  ctx.fillStyle = bar;
  ctx.fillRect(0, 0, CARD_WIDTH, 4);
}

function drawBadge(ctx, initials, cx, cy, r) {
  ctx.beginPath();
  ctx.arc(cx, cy, r + 4, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(224, 180, 80, 0.2)';
  ctx.fill();
  const g = ctx.createRadialGradient(cx - r * 0.3, cy - r * 0.4, 0, cx, cy, r);
  g.addColorStop(0, C.accent2);
  g.addColorStop(0.6, C.accent);
  g.addColorStop(1, '#8a6a22');
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fillStyle = g;
  ctx.fill();
  ctx.textBaseline = 'middle';
  text(ctx, initials, cx, cy + 1, { size: 30, weight: 700, color: '#1a1408', align: 'center', maxWidth: r * 1.7 });
  ctx.textBaseline = 'alphabetic';
}

/** Draw the portrait in a circle. Returns false (drawing nothing) if the image is unusable. */
function drawPortrait(ctx, img, cx, cy, r) {
  if (!img) return false;
  const w = img.naturalWidth || img.width;
  const h = img.naturalHeight || img.height;
  if (!(w > 0 && h > 0) || img.complete === false) return false;
  ctx.save();
  try {
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = C.panel2;
    ctx.fill();
    ctx.clip();
    const s = Math.max((2 * r) / w, (2 * r) / h);
    ctx.drawImage(img, cx - (w * s) / 2, cy - (h * s) / 2, w * s, h * s);
  } catch {
    return false;
  } finally {
    ctx.restore();
  }
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.strokeStyle = C.accent;
  ctx.lineWidth = 3;
  ctx.stroke();
  return true;
}

function drawStats(ctx, stats, x, y, w) {
  const perRow = 4;
  const gap = 12;
  const tileH = 74;
  if (!stats.length) {
    panel(ctx, x, y, w, tileH);
    text(ctx, 'No saved stats in this code. Open it in Path of Building to calculate them.', x + 18, y + tileH / 2 + 6, {
      size: 17,
      color: C.muted,
      maxWidth: w - 36,
    });
    return y + tileH;
  }
  const tileW = (w - gap * (perRow - 1)) / perRow;
  let bottom = y;
  stats.forEach((s, i) => {
    const tx = x + (i % perRow) * (tileW + gap);
    const ty = y + Math.floor(i / perRow) * (tileH + gap);
    const big = s.kind === 'big';
    panel(ctx, tx, ty, tileW, tileH, { stroke: big ? 'rgba(224, 180, 80, 0.6)' : C.border });
    if (big) {
      const g = ctx.createLinearGradient(tx, ty, tx, ty + tileH);
      g.addColorStop(0, 'rgba(224, 180, 80, 0.12)');
      g.addColorStop(1, 'rgba(224, 180, 80, 0)');
      roundRectPath(ctx, tx, ty, tileW, tileH, 10);
      ctx.fillStyle = g;
      ctx.fill();
    }
    const labelColor = (s.element && C[s.element]) || C.muted;
    text(ctx, cleanText(s.label, 30).toUpperCase(), tx + 14, ty + 25, {
      size: 13,
      weight: 600,
      color: labelColor,
      spacing: 1,
      maxWidth: tileW - 28,
    });
    const toneColor = { good: C.good, warn: C.warn, bad: C.bad }[s.tone];
    text(ctx, cleanText(s.text, 30), tx + 14, ty + 59, {
      size: 30,
      weight: 700,
      color: big ? C.accent2 : toneColor || C.text,
      maxWidth: tileW - 28,
    });
    bottom = ty + tileH;
  });
  return bottom;
}

function sectionLabel(ctx, label, x, y, maxWidth = 200) {
  return text(ctx, label, x, y, { size: 13, weight: 600, color: C.muted, spacing: 1.5, maxWidth });
}

/**
 * Lay out chips of the given widths in rows of width `w`, at most `maxRows` rows.
 * When they do not all fit, trailing chips are dropped to make room for a "+N" chip.
 * Returns { chips: [{ index, x, row, w }], more: { count, x, row, w } | null, rows }.
 */
export function layoutChips(widths, w, { gap = 8, maxRows = 2, moreWidth = () => 40 } = {}) {
  const chips = [];
  let cx = 0;
  let row = 0;
  let overflow = false;
  for (let i = 0; i < widths.length; i++) {
    const cw = Math.min(w, widths[i]);
    if (cx > 0 && cx + cw > w) {
      row++;
      cx = 0;
    }
    if (row >= maxRows) {
      overflow = true;
      break;
    }
    chips.push({ index: i, x: cx, row, w: cw });
    cx += cw + gap;
  }
  let more = null;
  if (overflow) {
    for (;;) {
      const count = widths.length - chips.length;
      const mw = Math.min(w, moreWidth(count));
      const last = chips[chips.length - 1];
      if (!last) {
        more = { count, x: 0, row: 0, w: mw };
        break;
      }
      if (last.x + last.w + gap + mw <= w) {
        more = { count, x: last.x + last.w + gap, row: last.row, w: mw };
        break;
      }
      chips.pop();
    }
  }
  const rows = widths.length ? Math.max(more ? more.row : 0, ...chips.map((c) => c.row)) + 1 : 0;
  return { chips, more, rows };
}

/** Chips for support gems, wrapped to at most `maxRows` rows. Returns the bottom y. */
function drawChips(ctx, names, x, y, w, maxRows = 2) {
  const h = 30;
  const gap = 8;
  const size = 15;
  const measure = measureWith(ctx, size, 500);
  const pad = 34;
  const layout = layoutChips(
    names.map((n) => measure(n) + pad),
    w,
    { gap, maxRows, moreWidth: (n) => measure(`+${n}`) + 24 }
  );
  for (const c of layout.chips) {
    drawChip(ctx, fitText(names[c.index], c.w - pad, measure), x + c.x, y + c.row * (h + gap), c.w, h, size, false);
  }
  if (layout.more) {
    const m = layout.more;
    drawChip(ctx, `+${m.count}`, x + m.x, y + m.row * (h + gap), m.w, h, size, true);
  }
  return y + layout.rows * (h + gap) - gap;
}

function drawChip(ctx, label, x, y, w, h, size, isMore) {
  panel(ctx, x, y, w, h, { fill: C.panel2, stroke: C.border, r: h / 2 });
  if (!isMore) {
    ctx.save();
    ctx.translate(x + 15, y + h / 2);
    ctx.rotate(Math.PI / 4);
    ctx.fillStyle = '#9aa3b8';
    ctx.fillRect(-3.5, -3.5, 7, 7);
    ctx.restore();
  }
  text(ctx, label, isMore ? x + w / 2 : x + 26, y + h / 2 + size * 0.36, {
    size,
    weight: 500,
    color: isMore ? C.muted : C.text,
    align: isMore ? 'center' : 'left',
  });
}

/** Draw a skill icon (or the logo) in a rounded square. Returns false (drawing nothing) if the image is unusable. */
function drawIcon(ctx, img, x, y, side) {
  if (!img) return false;
  const w = img.naturalWidth || img.width;
  const h = img.naturalHeight || img.height;
  if (!(w > 0 && h > 0) || img.complete === false) return false;
  ctx.save();
  try {
    roundRectPath(ctx, x, y, side, side, 6);
    ctx.clip();
    ctx.drawImage(img, x, y, side, side);
  } catch {
    return false;
  } finally {
    ctx.restore();
  }
  roundRectPath(ctx, x, y, side, side, 6);
  ctx.strokeStyle = C.border;
  ctx.lineWidth = 1;
  ctx.stroke();
  return true;
}

/** The main skill: its icon (when given and usable), name, gem details and supports. Returns { bottom, icon }. */
function drawSkill(ctx, model, x, y, w, icon = null) {
  sectionLabel(ctx, 'MAIN SKILL', x, y + 12);
  if (!model.skill) {
    text(ctx, 'No skills in this build.', x, y + 44, { size: 20, color: C.muted, maxWidth: w });
    return { bottom: y + 52, icon: false };
  }
  const iconSide = 34;
  const shift = drawIcon(ctx, icon, x, y + 19, iconSide) ? iconSide + 12 : 0;
  const nx = x + shift;
  const nameW = text(ctx, model.skill.name, nx, y + 44, { size: 27, weight: 700, color: C.accent2, maxWidth: w - shift });
  if (model.skill.detail && shift + nameW + 24 < w) {
    text(ctx, model.skill.detail, nx + nameW + 14, y + 44, { size: 16, color: C.muted, maxWidth: w - shift - nameW - 14 });
  }
  let bottom = y + 52;
  if (model.skill.supports.length) {
    bottom = drawChips(ctx, model.skill.supports, x, y + 60, w);
  } else {
    text(ctx, 'No support gems', x, y + 76, { size: 16, color: C.muted, maxWidth: w });
    bottom = y + 82;
  }
  return { bottom, icon: shift > 0 };
}

function drawInfoLines(ctx, model, x, y, w, maxY) {
  const lines = [];
  const p = model.passives;
  if (p) {
    if (p.keystones.length) lines.push(['KEYSTONES', p.keystones, C.keystone]);
    if (p.ascendancy.length) lines.push(['ASCENDANCY', p.ascendancy, C.accent2]);
    if (p.notables.length) lines.push(['NOTABLES', p.notables, C.text]);
  }
  if (model.otherSkills.length) lines.push(['ALSO USES', model.otherSkills, C.cold]);
  const labelW = 128;
  const step = 28;
  let by = y + 18;
  for (const [label, names, color] of lines) {
    if (by > maxY) break;
    sectionLabel(ctx, label, x, by - 1, labelW - 8);
    const measure = measureWith(ctx, 17, 500);
    const str = fitList(names, w - labelW, measure);
    text(ctx, str, x + labelW, by, { size: 17, weight: 500, color, maxWidth: w - labelW });
    by += step;
  }
}

/** Passive tree thumbnail: allocated main-tree nodes and the edges between them, plus the class start. */
function drawTree(ctx, treeData, build, box) {
  const spec = build && build.tree;
  const nodes = treeData && treeData.nodes;
  if (!nodes || !spec || !spec.nodes) return false;
  const alloc = new Set(spec.nodes);
  const pts = [];
  for (const id of alloc) {
    const n = nodes[String(id)];
    if (n && !n.a && n.t !== 'ClassStart') pts.push(n);
  }
  if (!pts.length) return false;
  const cls = (treeData.classes || []).find((c) => c.id === spec.classId);
  const start = cls ? nodes[String(cls.startNode)] : null;
  if (start) pts.push(start);
  const proj = fitProjection(pts, box, { pad: 0.07, minExtent: 3000 });
  if (!proj) return false;
  const { scale: s, ox, oy } = proj;
  const inView = (n) => {
    const sx = n.x * s + ox;
    const sy = n.y * s + oy;
    return sx > box.x - 40 && sx < box.x + box.w + 40 && sy > box.y - 40 && sy < box.y + box.h + 40;
  };

  ctx.save();
  roundRectPath(ctx, box.x, box.y, box.w, box.h, 8);
  ctx.clip();
  ctx.lineCap = 'round';

  const edgePath = (list) => {
    ctx.beginPath();
    for (const [a, b, arc] of list) {
      ctx.moveTo(a.x * s + ox, a.y * s + oy);
      if (arc) {
        const { a1, a2, ccw } = shortArc(a.x, a.y, b.x, b.y, arc[0], arc[1]);
        ctx.arc(arc[0] * s + ox, arc[1] * s + oy, arc[2] * s, a1, a2, ccw);
      } else {
        ctx.lineTo(b.x * s + ox, b.y * s + oy);
      }
    }
  };
  const idle = [];
  const lit = [];
  for (const e of treeData.edges || []) {
    if (!Array.isArray(e)) continue;
    const a = nodes[String(e[0])];
    const b = nodes[String(e[1])];
    if (!a || !b || a.a || b.a || (!inView(a) && !inView(b))) continue;
    const arc = e.length >= 5 ? [e[2], e[3], e[4]] : null;
    (alloc.has(e[0]) && alloc.has(e[1]) ? lit : idle).push([a, b, arc]);
  }
  edgePath(idle);
  ctx.strokeStyle = C.edge;
  ctx.lineWidth = 1;
  ctx.globalAlpha = 0.8;
  ctx.stroke();
  ctx.globalAlpha = 1;
  edgePath(lit);
  ctx.strokeStyle = C.edgeAlloc;
  ctx.lineWidth = 2.6;
  ctx.shadowColor = 'rgba(224, 180, 80, 0.7)';
  ctx.shadowBlur = 6;
  ctx.stroke();
  ctx.shadowBlur = 0;

  const buckets = new Map();
  for (const [key, n] of Object.entries(nodes)) {
    if (n.a || !inView(n)) continue;
    const vt = n.t === 'Normal' && n.attr ? 'Attribute' : TREE_NODE[n.t] ? n.t : 'Normal';
    const on = alloc.has(Number(key));
    const k = `${on ? 1 : 0}:${vt}`;
    if (!buckets.has(k)) buckets.set(k, { on, vt, list: [] });
    buckets.get(k).list.push(n);
  }
  const ordered = Array.from(buckets.values()).sort((p, q) => p.on - q.on);
  for (const { on, vt, list } of ordered) {
    const [wr, minR, f0, s0, f1, s1] = TREE_NODE[vt];
    const fill = on ? f1 : f0;
    const stroke = on ? s1 : s0;
    const r = Math.max(wr * s, minR) * (on ? 1.6 : 1);
    ctx.beginPath();
    for (const n of list) {
      const sx = n.x * s + ox;
      const sy = n.y * s + oy;
      ctx.moveTo(sx + r, sy);
      ctx.arc(sx, sy, r, 0, Math.PI * 2);
    }
    ctx.globalAlpha = on ? 1 : 0.55;
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = on ? 1.4 : 1;
      ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;

  if (start) {
    const [sx, sy] = proj.project(start.x, start.y);
    const r = Math.max(130 * s, 6);
    ctx.beginPath();
    ctx.arc(sx, sy, r * 2.2, 0, Math.PI * 2);
    const g = ctx.createRadialGradient(sx, sy, 0, sx, sy, r * 2.2);
    g.addColorStop(0, 'rgba(240, 199, 94, 0.28)');
    g.addColorStop(1, 'rgba(240, 199, 94, 0)');
    ctx.fillStyle = g;
    ctx.fill();
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    ctx.strokeStyle = '#f0c75e';
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  ctx.restore();
  return true;
}

function drawTreePanel(ctx, model, treeData, build, x, y, w, h) {
  panel(ctx, x, y, w, h, { fill: C.treeBg, stroke: C.border, r: 12 });
  sectionLabel(ctx, 'PASSIVE TREE', x + 16, y + 28, 150);
  const p = model.passives;
  if (p) {
    const bits = [`${p.points} point${p.points === 1 ? '' : 's'}`];
    if (p.ascPoints) bits.push(`${p.ascPoints} ascendancy`);
    text(ctx, bits.join(' · '), x + w - 16, y + 28, { size: 14, color: C.muted, align: 'right', maxWidth: w - 190 });
  }
  const box = { x: x + 10, y: y + 42, w: w - 20, h: h - 52 };
  let drawn = false;
  try {
    drawn = drawTree(ctx, treeData, build, box);
  } catch {
    drawn = false;
  }
  if (!drawn) {
    text(ctx, build && build.tree ? 'No passives allocated' : 'No passive tree in this build', x + w / 2, y + h / 2 + 6, { size: 17, color: C.muted, align: 'center', maxWidth: w - 32 });
  }
  return drawn;
}

/**
 * Draw the share card onto `canvas` (an HTMLCanvasElement or OffscreenCanvas).
 * The canvas is resized to 1200x630 (times `scale`, 1 or 2).
 * opts: { treeData, portrait, skillIcon and logo (loaded HTMLImageElements), title, scale }. Without a
 * usable logo the footer falls back to a gold diamond.
 * Returns { width, height, portrait: boolean, skillIcon: boolean, tree: boolean, logo: boolean }.
 */
export function drawShareCard(canvas, build, opts = {}) {
  const { treeData = null, portrait = null, skillIcon = null, logo = null, title = '' } = opts || {};
  const scale = opts && opts.scale === 2 ? 2 : 1;
  canvas.width = CARD_WIDTH * scale;
  canvas.height = CARD_HEIGHT * scale;
  const ctx = canvas.getContext('2d');
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.textBaseline = 'alphabetic';
  const model = shareCardModel(build, { treeData, title });
  const M = 48;
  const W = CARD_WIDTH;

  drawBackground(ctx);

  // Header: portrait or class badge, title, meta line.
  const badgeR = 42;
  const hasPortrait = drawPortrait(ctx, portrait, M + badgeR, 84, badgeR);
  if (!hasPortrait) drawBadge(ctx, model.initials, M + badgeR, 84, badgeR);
  const tx = M + badgeR * 2 + 24;
  const titleMax = W - tx - M;
  let size = 44;
  const titleMeasure = (sz) => measureWith(ctx, sz, 800)(model.title);
  while (size > 32 && titleMeasure(size) > titleMax) size -= 2;
  text(ctx, model.title, tx, 88, { size, weight: 800, color: C.text, maxWidth: titleMax });
  if (model.meta) text(ctx, model.meta, tx, 121, { size: 20, color: C.muted, maxWidth: titleMax });

  ctx.fillStyle = C.border;
  ctx.fillRect(M, 150, W - 2 * M, 1);

  // Body.
  const top = 172;
  const bottom = 560;
  const showTree = !!(treeData && treeData.nodes);
  const treeW = 376;
  const leftW = showTree ? W - 2 * M - treeW - 28 : W - 2 * M;
  let treeDrawn = false;
  if (showTree) {
    treeDrawn = drawTreePanel(ctx, model, treeData, build, W - M - treeW, top, treeW, bottom - top);
  }
  let y = drawStats(ctx, model.stats, M, top, leftW);
  const skill = drawSkill(ctx, model, M, y + 20, leftW, skillIcon);
  const hasIcon = skill.icon;
  y = skill.bottom;
  drawInfoLines(ctx, model, M, y + 6, leftW, bottom + 2);

  // Footer.
  ctx.fillStyle = C.border;
  ctx.fillRect(M, 584, W - 2 * M, 1);
  const hasLogo = drawIcon(ctx, logo, M, 593, 30);
  if (!hasLogo) diamond(ctx, M + 9, 608, 7, C.accent);
  let fx = M + (hasLogo ? 40 : 26);
  fx += text(ctx, 'Made with ', fx, 614, { size: 17, color: C.muted });
  fx += text(ctx, 'Exalt Engine', fx, 614, { size: 17, weight: 700, color: C.accent2 });
  text(ctx, `  ·  ${SITE_ADDRESS}`, fx, 614, { size: 17, color: C.muted });
  const credit = hasPortrait || hasIcon
    ? 'Path of Exile art © Grinding Gear Games · Not affiliated with GGG'
    : 'Not affiliated with Grinding Gear Games';
  text(ctx, credit, W - M, 614, { size: 14, color: C.muted, align: 'right', maxWidth: 640 });

  return { width: canvas.width, height: canvas.height, portrait: hasPortrait, skillIcon: hasIcon, tree: treeDrawn, logo: hasLogo };
}

function makeCanvas() {
  if (typeof document !== 'undefined' && document.createElement) return document.createElement('canvas');
  if (typeof OffscreenCanvas === 'function') return new OffscreenCanvas(CARD_WIDTH, CARD_HEIGHT);
  throw new Error('No canvas available to draw the share image.');
}

function canvasToPng(canvas) {
  if (typeof canvas.convertToBlob === 'function') return canvas.convertToBlob({ type: 'image/png' });
  return new Promise((resolve, reject) => {
    try {
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('Could not create the image.'))), 'image/png');
    } catch (e) {
      reject(e);
    }
  });
}

/**
 * Draw the card on a hidden canvas and return it as a PNG Blob.
 * If a cross-origin portrait taints the canvas, the card is redrawn on a fresh canvas without it.
 */
export async function shareCardBlob(build, opts = {}) {
  const canvas = makeCanvas();
  drawShareCard(canvas, build, opts);
  try {
    return await canvasToPng(canvas);
  } catch (e) {
    if (!opts || !(opts.portrait || opts.skillIcon || opts.logo)) throw e;
    // A tainted canvas stays tainted, so draw again on a new one.
    const clean = makeCanvas();
    drawShareCard(clean, build, { ...opts, portrait: null, skillIcon: null, logo: null });
    return canvasToPng(clean);
  }
}
