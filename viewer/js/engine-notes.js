// Notes Exalt Engine keeps with a build it hands out by id (its tags, what Boss DPS is made of, what the
// number assumes). The local viewer that Exalt Engine runs serves them at /n/<build id>, and its /b/<id>
// links say which build's notes to show (?notes=<id>). A pasted code, or the hosted viewer, has none.

const NOTES_ID = /^b[0-9a-f]{12}$/;
const MAX_TEXT = 2000;

function text(value, max = MAX_TEXT) {
  if (typeof value !== 'string') return '';
  const t = value.trim();
  return t.length > max ? `${t.slice(0, max - 1)}…` : t;
}

function num(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function fmt(n) {
  return Math.round(n).toLocaleString('en-US');
}

// The lines Exalt Engine writes into a code's own notes that say nothing the page doesn't: the "Generated
// with" line (the footer says it), and a "Why this breaks the game:" heading with no reason under it
// (codes made before Exalt Engine stopped writing an empty one).
const GENERATED_LINE = /^Generated with Exalt Engine \(unofficial; not affiliated with Grinding Gear Games\)\.$/;
const WHY_HEADING = 'Why this breaks the game:';

/** A code's own notes, without Exalt Engine's boilerplate lines; '' when nothing else is left. */
export function tidyCodeNotes(notes) {
  if (typeof notes !== 'string') return '';
  const lines = notes.split('\n').filter((l) => !GENERATED_LINE.test(l.trim()));
  // Exalt Engine writes the reason on the line right under the heading: keep the heading only then.
  const kept = lines.filter((l, i) => l.trim() !== WHY_HEADING || (lines[i + 1] || '').trim() !== '');
  return kept.join('\n').replace(/\n{3,}/g, '\n\n').trim();
}

/**
 * The one notes panel: Exalt Engine's notes ("Important notes") first, then the notes saved in the code
 * under their own small heading. A code from elsewhere has only its own, under the plain title "Notes".
 */
export function notesPanelState(hasEngineNotes, hasCodeNotes) {
  const engine = Boolean(hasEngineNotes);
  const code = Boolean(hasCodeNotes);
  return { hidden: !(engine || code), title: engine ? 'Important notes' : 'Notes', codeHeading: engine && code };
}

/** The build id in the page's query (?notes=b...), or null. */
export function notesIdFrom(search) {
  let id = null;
  try {
    id = new URLSearchParams(search || '').get('notes');
  } catch {
    return null;
  }
  return id && NOTES_ID.test(id) ? id : null;
}

/** A code's build id, as Exalt Engine names it ("b" + the first 12 hex digits of its SHA-256), or null
 * where the browser can't hash. The notes are shown only beside the build whose id they were asked for. */
export async function buildIdOf(code) {
  try {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(String(code)));
    const hex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
    return `b${hex.slice(0, 12)}`;
  } catch {
    return null;
  }
}

/** Fetch a build's notes from the local viewer; null when there are none or anything goes wrong. */
export async function fetchNotes(id, fetchImpl = fetch) {
  if (!NOTES_ID.test(String(id))) return null;
  try {
    const res = await fetchImpl(`/n/${id}`, { cache: 'no-store', credentials: 'same-origin' });
    if (!res.ok) return null;
    const notes = await res.json();
    return notes && typeof notes === 'object' && !Array.isArray(notes) ? notes : null;
  } catch {
    return null;
  }
}

const HIT_PARTS = ['Hit', 'Impale'];

/**
 * What Boss DPS is made of, only where it's made of more than hits: "Boss DPS = Hit 233,564 + Bleeding 82,085,
 * ×1.1 culling". With hits alone, only what changes what the number means (damage per use; made per second
 * from...), else ''. The build card says the same.
 */
export function splitText(split) {
  if (!split || typeof split !== 'object' || !Array.isArray(split.parts)) return '';
  const shown = split.parts.filter((p) => p && num(p.dps) !== null && p.dps > 0);
  const parts = shown.map((p) => `${text(p.part, 40)} ${fmt(p.dps)}`);
  if (!parts.length) return '';
  const dot = shown.some((p) => !HIT_PARTS.includes(p.part)) && shown.some((p) => HIT_PARTS.includes(p.part));
  if (!dot) {
    if (split.per_use === true) return 'Boss DPS is damage per use (damage over time not counted)';
    // the per-second math only (a stage's "up to" is its Estimate tag; a cap needs damage over time)
    const math = /^made per second from [^;]*/.exec(typeof split.note === 'string' ? split.note.trim() : '');
    return math ? `Boss DPS: ${text(math[0])}` : '';
  }
  const mult = [['culling_multiplier', 'culling'], ['reservation_multiplier', 'reservation']]
    .filter(([k]) => num(split[k]) !== null).map(([k, w]) => `×${Math.round(split[k] * 100) / 100} ${w}`);
  // a skill PoB shows per use: the number is damage per use, and its damage over time isn't in it
  const head = split.per_use === true ? 'Boss DPS (damage per use; damage over time not counted)' : 'Boss DPS';
  const note = split.per_use === true ? '' : text(split.note);
  return `${head} = ${parts.join(' + ')}${mult.length ? `, ${mult.join(', ')}` : ''}`
    + (note ? ` (${note})` : '');
}

function el(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content) node.textContent = content;
  return node;
}

let pillIds = 0;

/**
 * Pills on their own tinted strip, as on the build card: each opens its text in one darker box under the strip
 * (one open at a time; the open pill has a gold outline). Buttons, so Enter or Space opens one and Escape
 * closes it. Every text is set with textContent.
 */
export function pillStrip(pills) {
  const strip = el('div', 'pill-strip');
  const row = el('div', 'pills');
  const detail = el('p', 'pill-detail');
  detail.hidden = true;
  pillIds += 1;
  detail.id = `engine-pill-detail-${pillIds}`;
  const buttons = pills.map((p) => {
    const b = el('button', `pill${p.kind === 'warn' ? ' pill-warn' : ''}`, p.label);
    b.type = 'button';
    b.setAttribute('aria-expanded', 'false');
    b.setAttribute('aria-controls', detail.id);
    if (p.name) b.setAttribute('aria-label', p.name);
    b.addEventListener('click', () => open(b.getAttribute('aria-expanded') === 'true' ? null : b, p));
    return b;
  });
  strip.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !detail.hidden) {
      e.preventDefault();
      open(null);
    }
  });
  function open(which, p) {
    for (const b of buttons) b.setAttribute('aria-expanded', String(b === which));
    detail.textContent = which ? p.text : '';
    detail.hidden = !which;
  }
  row.append(...buttons);
  strip.append(row, detail);
  return strip;
}

// "Path of Building doesn't count part of <gem>[, so Boss DPS leaves it out]: <lines>"
const POB_GAP = /^Path of Building doesn't count part of (.+?), so Boss DPS leaves it out: (.+)$/s;

/** One plain line for a gem's effects Path of Building doesn't count, its lines behind a "PoB detail" pill. */
function pobLine(gem, lines, understated) {
  const p = el('div', 'engine-pob', `Path of Building doesn't count some of ${gem}'s effects`
    + `${understated ? ', so real damage is likely higher' : ''}.`);
  p.append(pillStrip([{ label: 'PoB detail', name: `PoB detail for ${gem}`, text: lines }]));
  return p;
}

/**
 * Path of Building's Full DPS of an imported build that uses skills in both weapon sets: one line, labelled
 * as an estimate, with each skill and its set behind a "Full DPS detail" pill. Null without such a number.
 */
export function fullDpsLine(fd) {
  if (!fd || typeof fd !== 'object' || num(fd.total) === null || !(fd.total > 0)) return null;
  if (!(num(fd.weapon_sets) >= 2)) return null;
  const skills = (Array.isArray(fd.skills) ? fd.skills : [])
    .filter((x) => x && text(x.skill, 80) && num(x.dps) !== null)
    .slice(0, 12)
    .map((x) => `${text(x.skill, 80)} ${fmt(x.dps)}${num(x.weapon_set) !== null ? ` (weapon set ${fmt(x.weapon_set)})` : ''}`);
  const detail = `${skills.length ? `${skills.join('; ')}. ` : ''}Ranking uses Boss DPS, the main skill alone; `
    + 'Full DPS doesn\'t count the time spent swapping weapons.';
  const p = el('div', 'engine-full-dps', `Full DPS, both weapon sets: ${fmt(fd.total)} (an estimate, as if every `
    + 'included skill ran all the time)');
  p.append(pillStrip([{ label: 'Full DPS detail', name: 'Full DPS detail', text: detail }]));
  return p;
}

/** The notes as page content (all text, no markup from the notes), or null when there's nothing to show. */
export function notesElement(notes) {
  if (!notes || typeof notes !== 'object') return null;
  const box = el('div', 'engine-notes');
  const list = (v) => (Array.isArray(v) ? v : []).slice(0, 12);
  const problems = list(notes.problems).map((p) => text(p)).filter(Boolean);
  if (problems.length) box.append(el('p', 'engine-warn', `Can't be played as built: ${problems.join('; ')}`));
  const lines = [
    ['not_supported', 'engine-warn', ''],
    ['picked_because', 'engine-picked', 'Picked: '],
    ['standing', 'engine-picked', ''], // a runner-up's place beside its run's answer
    ['unverified', 'engine-warn', ''],
    ['untuned_note', 'engine-warn', ''],
    ['chosen_for_cost', '', 'Chosen for cost: '],
    ['sustain_fix', '', 'Mana fix: '],
    ['totem_versions_note', '', 'Totems: '],
    ['as_imported', '', ''],
    ['runes_note', '', ''],
  ];
  for (const [key, cls, lead] of lines) {
    const t = text(notes[key]);
    if (t) box.append(el('p', cls, `${lead}${t}`));
  }
  for (const v of list(notes.verify).map((x) => text(x)).filter(Boolean)) {
    box.append(el('p', 'engine-warn', `Verify: ${v}`));
  }
  // what each chosen option of a choice passive is and does; only the names in a link from before that was sent
  const explained = list(notes.choice_notes).map((x) => text(x)).filter(Boolean).slice(0, 6);
  for (const c of explained) box.append(el('p', '', `Passive option: ${c}`));
  const chosen = list(notes.choices).map((x) => text(x)).filter(Boolean).slice(0, 6);
  if (chosen.length && !explained.length) box.append(el('p', '', `Options chosen: ${chosen.join('; ')}`));
  for (const c of list(notes.choice_passives).map((x) => text(x)).filter(Boolean).slice(0, 6)) {
    box.append(el('p', 'engine-warn', `Choice passive: ${c}`));
  }
  const allTags = (Array.isArray(notes.tags) ? notes.tags : []).slice(0, 8);
  // "likely higher" only where Exalt Engine tagged the number Likely understated (the lines add damage)
  const understated = allTags.some((t) => t && t.label === 'Likely understated');
  const assumptions = [];
  for (const a of (Array.isArray(notes.assumptions) ? notes.assumptions : []).map((x) => text(x)).filter(Boolean)) {
    const m = POB_GAP.exec(a);
    if (m) box.append(pobLine(text(m[1], 60), m[2], understated));
    else assumptions.push(a);
  }
  for (const u of list(notes.not_modelled)) {
    const lines2 = u && text(u.gem, 60) ? list(u.lines).map((l) => text(l)).filter(Boolean) : [];
    if (lines2.length) box.append(pobLine(text(u.gem, 60), lines2.join('; '), false));
  }
  const tags = allTags
    .filter((t) => t && text(t.label, 40) && text(t.text))
    // a line above already says it
    .filter((t) => !(t.label === 'Unverified' && text(notes.unverified)))
    .filter((t) => !(t.label === 'Mana fix' && text(notes.sustain_fix)));
  if (tags.length) {
    const row = el('div', 'engine-tags');
    row.append(pillStrip(tags.map((t) => ({ label: text(t.label, 40), text: text(t.text), kind: t.kind }))));
    box.append(row);
  }
  const split = splitText(notes.damage_split);
  if (split) box.append(el('p', 'engine-split', split));
  const full = fullDpsLine(notes.full_dps);
  if (full) box.append(full);
  if (assumptions.length) {
    const ul = el('ul', 'engine-assumptions');
    for (const a of assumptions.slice(0, 12)) ul.append(el('li', '', a));
    box.append(ul);
  }
  return box.childElementCount ? box : null;
}
