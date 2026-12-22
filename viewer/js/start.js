// "Start a build" page: pick a class and ascendancy, get a prompt to paste into an AI chat that
// has the Exalt Engine MCP server connected. Text from tree.json and from the user is written
// with textContent only.

import { browserStorage, loadBuilds, STORAGE_KEY } from './library.js';
import { updateSavedTab } from './nav.js';
import { portraitElement, preloadPortraits } from './portraits.js';
import { preloadIcons } from './icons.js';
import { attachSkillPicker } from './skillpicker.js';

export const LIMITS = { name: 40, skill: 80, note: 300, code: 200000, description: 1000 };

// Same workflow as _LOOP in src/exalt_engine/server.py (the new_build prompt); keep them in step.
const LOOP =
  'Work like this:\n' +
  '1. Use list_classes, get_patch_notes and the search_* tools to get exact names (skills, supports, ' +
  'passives, ascendancy nodes, uniques).\n' +
  '2. Call start_tuning_run, tell me it takes about 11 steps (a few minutes), then add 4-5 genuinely different ' +
  'concepts with add_concept, close_first_pass, and tune the kept concepts with tune_concept until every ' +
  'verdict says stop.\n' +
  '3. Call tuning_report. Lead with the winner\'s Boss DPS and one line on why it won. Give me the viewer link if ' +
  'it has one, or tell me to open it from the build card (don\'t paste the PoB code: the card or the code file ' +
  'has it), the damage and defenses, each round\'s numbers, ' +
  'the runners-up and why the others were dropped, then explain in a few sentences why the winner is strong ' +
  'and what the Path of Building numbers do and do not account for. Offer a sturdier version and to save it, ' +
  'in plain words (not tool names).';

// Same lines as _MODE_LINES in src/exalt_engine/server.py; keep them in step.
const MODE_OFF_META =
  'Mode: off-meta. Call start_tuning_run with mode="off-meta": look for builds few players run, ' +
  'not the popular ones. If it runs in open mode instead, tell me why.';
const MODE_OPEN = 'Mode: open. Call start_tuning_run with mode="open": the strongest build, popular or not.';
const MODE_REFINE_META =
  'Mode: refine-meta. Call start_tuning_run with mode="refine-meta": start from what top players ' +
  'run and make it better. If it returns a starter build, add it unchanged with ' +
  'add_concept(original=true), then variations of it; if it runs in open mode instead, tell me why.';
const MODE_IMPROVE =
  'Mode: improve. Call start_tuning_run with mode="improve": my own build (below) is the original. Pass ' +
  'my code as pob_code, or if I described it, write it as a build and pass it as original_build. Add it ' +
  'unchanged with add_concept(original=true), then variations of it, and show my build beside the best ' +
  'one.';

// Same lines as _KEEP_SKILL_LINES in src/exalt_engine/server.py; keep them in step.
const KEEP_SKILL_YES = 'Keep my main skill (keep_skill=true): change what helps it, not the skill.';
const KEEP_SKILL_NO = 'Change anything (keep_skill=false): the main skill may change too.';
// Same as _OWN_CODE, _OWN_DESCRIBED and _OWN_NOTES in src/exalt_engine/server.py.
const OWN_CODE = 'My build\'s Path of Building code:\n';
const OWN_DESCRIBED = 'My build, as I describe it: ';
const OWN_NOTES = '\nWhat I said about it: ';
// Same as _XML_STARTS and _CODE_PIECE there: PoB's XML, and a pasted code's lines (all but the last) are this long.
const XML_STARTS = ['<?xml', '<PathOfBuilding'];
const CODE_PIECE = 20;
// Step 1's Surprise me choice (a value no class has).
const SURPRISE_CHOICE = '*surprise';
// Same wording as _SURPRISE in src/exalt_engine/server.py (the surprise_me prompt).
const SURPRISE =
  'Choose the class, ascendancy and main skill yourself, around an interaction most players have ' +
  'missed (a unique, a support combination, a keystone or an ascendancy node).';

/** The run modes the page offers, the first is the default. `line` goes into the prompt. */
export const MODES = [
  { value: 'open', name: 'Open', meta: 'Strongest build, meta or not.', line: MODE_OPEN },
  {
    value: 'off-meta',
    name: 'Off-meta',
    meta: 'Find something few people play.',
    needs: 'Needs poe.ninja data; without it, the run is an open build and the AI says so.',
    line: MODE_OFF_META,
  },
  {
    value: 'refine-meta',
    name: 'Improve a popular build',
    meta: 'Start from what top players run and make it better.',
    needs: 'Needs poe.ninja data; without it, the run is an open build and the AI says so.',
    line: MODE_REFINE_META,
  },
  {
    value: 'improve',
    name: 'Improve a specific build',
    meta: 'Paste your PoB code or describe your build: it is tuned and shown beside the improved one.',
    line: MODE_IMPROVE,
  },
];

// ---------------------------------------------------------------------------
// Pure helpers (no DOM)
// ---------------------------------------------------------------------------

/** Untrusted text as one short line: control characters and newlines become spaces, runs collapse. */
export function cleanText(value, max) {
  const text = String(value ?? '')
    .replace(/[\p{Cc}\p{Cf}]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return Array.from(text).slice(0, max).join('').trim();
}

function withArticle(name) {
  return `${/^[aeiou]/i.test(name) ? 'an' : 'a'} ${name}`;
}

/**
 * The user's build for an improve prompt (as the server's _own_build_text): a pasted Path of Building code
 * as one unbroken line, or their description as one short paragraph; '' when there's nothing.
 */
export function ownBuildText(value) {
  const raw = String(value ?? '').trim();
  // Path of Building's XML export: the import tool reads it as it is
  if (XML_STARTS.some((start) => raw.startsWith(start))) return OWN_CODE + raw.slice(0, LIMITS.code);
  // a code is one unbroken word, which pasting can break into long lines; a description is short words
  const parts = raw.split(/(\s+)/);
  const words = parts.filter((_, i) => i % 2 === 0);
  const breaks = [false, ...parts.filter((_, i) => i % 2 === 1).map((gap) => /[\r\n]/.test(gap))];
  let best = [0, 0];
  let bestLen = 0;
  let start = null;
  let runLen = 0;
  words.forEach((word, i) => {
    if (!/^[A-Za-z0-9_\-+/=]+$/.test(word)) {
      start = null;
      return;
    }
    // a code goes on across a line break, after a long piece; a short one or a space ends it
    if (start === null || !breaks[i] || words[i - 1].length < CODE_PIECE) {
      start = i;
      runLen = 0;
    }
    runLen += word.length;
    if (runLen > bestLen) {
      best = [start, i + 1];
      bestLen = runLen;
    }
  });
  const code = words.slice(best[0], best[1]).join('');
  if (code.length < 100) {
    const described = cleanText(value, LIMITS.description);
    return described ? OWN_DESCRIBED + described : '';
  }
  const rest = cleanText([...words.slice(0, best[0]), ...words.slice(best[1])].join(' '), LIMITS.description);
  return OWN_CODE + code.slice(0, LIMITS.code) + (rest ? OWN_NOTES + rest : '');
}

/** Improve a specific build: the user's build is the original (as the server's improve_my_build prompt). */
function improvePrompt({ own = '', keepSkill = true, note = '' }) {
  const extra = cleanText(note, LIMITS.note);
  const lines = ['Use the Exalt Engine tools to improve my Path of Exile 2 build.'];
  if (extra) lines.push(`Also keep this in mind: ${extra}`);
  lines.push(MODE_IMPROVE, keepSkill ? KEEP_SKILL_YES : KEEP_SKILL_NO,
    'Check get_patch_notes for recent changes that help or hurt this build first.', LOOP,
    ownBuildText(own) || `${OWN_DESCRIBED}(paste your Path of Building code or describe your build here)`);
  return lines.join('\n');
}

/**
 * The prompt to paste into the AI chat, in the spirit of the server's new_build prompt (improve_my_build for
 * mode "improve"). `surprise`: the AI chooses the class, ascendancy and skill, for an unusual build.
 */
export function buildPrompt({ className = '', ascendancy = '', skill = '', note = '', mode = 'open', surprise = false,
  own = '', keepSkill = true } = {}) {
  if (mode === 'improve') return improvePrompt({ own, keepSkill, note });
  const cls = cleanText(className, LIMITS.name);
  const asc = cleanText(ascendancy, LIMITS.name);
  const skl = cleanText(skill, LIMITS.skill);
  const extra = cleanText(note, LIMITS.note);
  let who;
  if (cls && asc) who = `${withArticle(cls)} (${asc})`;
  else if (cls) who = `${withArticle(cls)} (pick the ascendancy that suits the idea best)`;
  else if (asc) who = `the ${asc} ascendancy`;
  else who = 'a class and ascendancy of your choice';
  const chosen = MODES.find((m) => m.value === mode) || MODES[0];
  let what;
  if (skl) what = `built around ${skl}`;
  else if (chosen.value === 'refine-meta') what = 'starting from a popular build that fits, if there is one';
  else what = 'using whichever main skill gives the most damage';
  const lines = [surprise
    ? `Surprise me: use the Exalt Engine tools to design an unusual but genuinely strong Path of Exile 2 build. ${SURPRISE}`
    : `Use the Exalt Engine tools to design a high-damage Path of Exile 2 build for ${who}, ${what}.`];
  if (extra) lines.push(`Also keep this in mind: ${extra}`);
  lines.push(chosen.line, 'Check get_patch_notes for recent changes that help or hurt this choice first.', LOOP);
  return lines.join('\n');
}

/** Named classes and their named ascendancies from tree.json, in file order. */
export function pickableClasses(treeData) {
  const out = [];
  const seen = new Set();
  for (const c of (treeData && Array.isArray(treeData.classes) ? treeData.classes : [])) {
    const name = c && typeof c.name === 'string' ? cleanText(c.name, LIMITS.name) : '';
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const ascendancies = [];
    for (const a of Array.isArray(c.ascendancies) ? c.ascendancies : []) {
      const an = a && typeof a.name === 'string' ? cleanText(a.name, LIMITS.name) : '';
      if (an && !ascendancies.some((x) => x.name === an)) ascendancies.push({ name: an, startNode: a.startNode });
    }
    out.push({ name, ascendancies });
  }
  return out;
}

/**
 * Up to `max` notable passives of an ascendancy, taken from tree.json: nodes whose "a" is the
 * ascendancy's name and whose type is Notable. The ones furthest from the ascendancy's start node
 * (its capstones) come first, then by name. Empty when the data has none.
 */
export function ascendancyNotables(treeData, ascendancy, max = 3) {
  const nodes = treeData && treeData.nodes;
  const name = ascendancy && ascendancy.name;
  if (!nodes || !name) return [];
  const own = new Set();
  const notables = [];
  for (const [id, n] of Object.entries(nodes)) {
    if (!n || n.a !== name) continue;
    own.add(id);
    if (n.t === 'Notable' && typeof n.n === 'string' && n.n.trim()) notables.push(id);
  }
  if (!notables.length) return [];
  const dist = new Map();
  const start = String(ascendancy.startNode);
  if (own.has(start)) {
    const adj = new Map();
    for (const e of Array.isArray(treeData.edges) ? treeData.edges : []) {
      const a = String(e[0]);
      const b = String(e[1]);
      if (!own.has(a) || !own.has(b)) continue;
      if (!adj.has(a)) adj.set(a, []);
      if (!adj.has(b)) adj.set(b, []);
      adj.get(a).push(b);
      adj.get(b).push(a);
    }
    dist.set(start, 0);
    const queue = [start];
    for (let i = 0; i < queue.length; i++) {
      for (const next of adj.get(queue[i]) || []) {
        if (!dist.has(next)) {
          dist.set(next, dist.get(queue[i]) + 1);
          queue.push(next);
        }
      }
    }
  }
  const names = notables
    .map((id) => ({ name: cleanText(nodes[id].n, 60), d: dist.has(id) ? dist.get(id) : -1 }))
    .sort((x, y) => y.d - x.d || x.name.localeCompare(y.name))
    .map((x) => x.name);
  return [...new Set(names)].slice(0, max);
}

/** The one-line card summary, or '' when the data gives nothing. */
export function ascendancySummary(treeData, ascendancy, max = 3) {
  const names = ascendancyNotables(treeData, ascendancy, max);
  return names.length ? `Notables: ${names.join(', ')}` : '';
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function h(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function initPage(root) {
  const $ = (id) => document.getElementById(id);
  const ui = {
    classes: $('class-options'),
    classStatus: $('class-status'),
    ascPanel: $('asc-panel'),
    ascTitle: $('asc-title'),
    ascs: $('asc-options'),
    ascHint: $('asc-hint'),
    detailsNum: $('details-num'),
    promptNum: $('prompt-num'),
    modes: $('mode-options'),
    skill: $('skill-input'),
    note: $('note-input'),
    noteCount: $('note-count'),
    preview: $('prompt-preview'),
    expand: $('expand-btn'),
    copy: $('copy-btn'),
    status: $('copy-status'),
    credit: $('portrait-credit'),
    classPanel: $('class-panel'),
    ownPanel: $('own-panel'),
    own: $('own-input'),
    keeps: $('keep-options'),
    skillField: $('skill-field'),
  };
  const state = {
    treeData: null, classes: [], className: '', ascendancy: '', mode: MODES[0].value,
    surprise: false, // Surprise me: the AI chooses the class, ascendancy and skill (until the user picks one)
    keepSkill: true,
  };

  // the art credit in the disclaimer box, shown while a real portrait or skill icon is shown on the page
  function updateCredit() {
    ui.credit.hidden = ![...root.querySelectorAll('.portrait-loaded, .gem-icon-loaded')]
      .some((el) => el.getClientRects().length); // not one in a hidden step
  }
  // step 2's hint without a class: Surprise me leaves the ascendancy to the AI too
  function updateAscHint() {
    ui.ascHint.textContent = state.surprise ? 'The AI picks this too.' : 'Pick a class first.';
  }
  let picker = null; // the skill suggestions, once data/icons.json has skill names (the local viewer only)

  function updatePreview() {
    ui.preview.value = buildPrompt({
      className: state.className,
      ascendancy: state.ascendancy,
      skill: ui.skill.value,
      note: ui.note.value,
      mode: state.mode,
      surprise: state.surprise,
      own: ui.own.value,
      keepSkill: state.keepSkill,
    });
    ui.noteCount.textContent = `${ui.note.value.length}/${LIMITS.note}`;
    fitPreview();
  }

  // Expand shows the whole prompt; folded, it scrolls in a box of fixed height.
  function fitPreview() {
    const open = ui.preview.classList.contains('is-expanded');
    ui.preview.style.height = '';
    if (open) ui.preview.style.height = `${ui.preview.scrollHeight + 2}px`;
  }

  function toggleExpand() {
    const open = !ui.preview.classList.contains('is-expanded');
    ui.preview.classList.toggle('is-expanded', open);
    ui.expand.setAttribute('aria-expanded', String(open));
    ui.expand.textContent = open ? 'Collapse' : 'Expand';
    fitPreview();
  }

  function updateSavedCount() {
    const saved = loadBuilds(browserStorage());
    updateSavedTab(document.getElementById('nav-builds'), saved.ok ? saved.builds.length : 0);
  }

  function option(group, value, checked, content, extraClass) {
    const label = h('label', `start-option${extraClass ? ` ${extraClass}` : ''}`);
    const input = h('input', 'start-radio');
    input.type = 'radio';
    input.name = group;
    input.value = value;
    input.checked = checked;
    const card = h('span', 'start-card');
    card.append(...content);
    label.append(input, card);
    return { label, input };
  }

  function renderClasses() {
    ui.classes.replaceChildren();
    // Surprise me, one more card in the class row: picking it picks no class, ascendancy or skill, and the AI
    // chooses them
    const text = h('span', 'start-card-text');
    text.append(h('span', 'start-card-name', 'Surprise me'), h('span', 'start-card-meta', 'The AI picks it all'));
    const pick = option('class', SURPRISE_CHOICE, state.surprise, [h('span', 'start-surprise-icon'), text],
      'start-option-surprise');
    pick.label.title = 'Let the AI choose the class, ascendancy and skill: an unusual build most players have missed';
    pick.input.id = 'surprise-choice';
    pick.input.addEventListener('change', () => {
      if (pick.input.checked) surprise();
    });
    ui.classes.append(pick.label);
    for (const c of state.classes) {
      const count = c.ascendancies.length;
      const text = h('span', 'start-card-text');
      text.append(
        h('span', 'start-card-name', c.name),
        h('span', 'start-card-meta', count ? `${count} ascendanc${count === 1 ? 'y' : 'ies'}` : 'No ascendancies')
      );
      const { label, input } = option('class', c.name, c.name === state.className, [
        portraitElement(c.name, '', { size: 'md', decorative: true, closeup: true }),
        text,
      ]);
      input.addEventListener('change', () => {
        if (input.checked) selectClass(c.name, '');
      });
      ui.classes.append(label);
    }
  }

  function renderModes() {
    ui.modes.replaceChildren();
    for (const m of MODES) {
      const text = h('span', 'start-card-text');
      text.append(h('span', 'start-card-name', m.name), h('span', 'start-card-meta', m.meta));
      if (m.needs) text.append(h('span', 'start-card-meta start-card-needs', m.needs));
      const { label, input } = option('mode', m.value, m.value === state.mode, [text]);
      input.addEventListener('change', () => {
        if (!input.checked) return;
        state.mode = m.value;
        ui.status.textContent = '';
        applyMode();
        updatePreview();
      });
      ui.modes.append(label);
    }
  }

  // Improve a specific build: the build gives the class, ascendancy and main skill, so those steps rest and
  // the "Your build" panel opens.
  function applyMode() {
    const improve = state.mode === 'improve';
    ui.ownPanel.hidden = !improve;
    ui.skillField.hidden = improve;
    for (const panel of [ui.classPanel, ui.ascPanel]) {
      panel.classList.toggle('is-unused', improve);
      panel.querySelector('.start-unused').hidden = !improve;
      for (const set of panel.querySelectorAll('fieldset')) set.disabled = improve;
    }
    ui.ascHint.hidden = improve || state.classes.some((c) => c.name === state.className);
    ui.detailsNum.textContent = improve ? '5.' : '4.'; // Your build is step 4 here
    ui.promptNum.textContent = improve ? '6.' : '5.';
    updateCredit(); // the main skill's icon hides with its field
  }

  function renderKeeps() {
    ui.keeps.replaceChildren();
    const choices = [
      [true, 'Keep my main skill', 'Supports, passives, gear and ascendancy nodes change; the skill stays.'],
      [false, 'Change anything', 'The main skill may change too.'],
    ];
    for (const [keep, name, meta] of choices) {
      const text = h('span', 'start-card-text');
      text.append(h('span', 'start-card-name', name), h('span', 'start-card-meta', meta));
      const { label, input } = option('keep-skill', keep ? 'keep' : 'change', keep === state.keepSkill, [text]);
      input.addEventListener('change', () => {
        if (!input.checked) return;
        state.keepSkill = keep;
        ui.status.textContent = '';
        updatePreview();
      });
      ui.keeps.append(label);
    }
  }

  function renderAscendancies() {
    ui.ascs.replaceChildren();
    const cls = state.classes.find((c) => c.name === state.className);
    ui.ascHint.hidden = !!cls || state.mode === 'improve';
    updateAscHint();
    ui.ascs.hidden = !cls;
    ui.ascTitle.textContent = cls ? `2. ${cls.name} ascendancy` : '2. Ascendancy';
    if (!cls) return;
    const any = h('span', 'start-card-text');
    any.append(
      h('span', 'start-card-name', 'Let the AI choose'),
      h('span', 'start-card-meta', 'The AI picks the ascendancy that suits the build best.')
    );
    const anyBadge = h('span', 'portrait portrait-md portrait-fallback portrait-any');
    anyBadge.setAttribute('aria-hidden', 'true');
    anyBadge.append(h('span', 'portrait-initials', '?'));
    const first = option('ascendancy', '', !state.ascendancy, [anyBadge, any], 'start-option-any');
    first.input.addEventListener('change', () => {
      if (first.input.checked) selectAscendancy('');
    });
    ui.ascs.append(first.label);
    for (const a of cls.ascendancies) {
      const text = h('span', 'start-card-text');
      text.append(h('span', 'start-card-name', a.name));
      const summary = state.treeData ? ascendancySummary(state.treeData, a) : '';
      if (summary) text.append(h('span', 'start-card-meta', summary));
      const { label, input } = option('ascendancy', a.name, a.name === state.ascendancy, [
        portraitElement(cls.name, a.name, { size: 'md', decorative: true, closeup: true }),
        text,
      ]);
      input.addEventListener('change', () => {
        if (input.checked) selectAscendancy(a.name);
      });
      ui.ascs.append(label);
    }
  }

  function selectClass(name, ascendancy) {
    const changed = name !== state.className;
    state.className = name;
    state.ascendancy = ascendancy;
    setSurprise(false); // the user's own pick
    for (const input of ui.classes.querySelectorAll('input')) input.checked = input.value === name;
    if (changed || ascendancy) renderAscendancies();
    else for (const input of ui.ascs.querySelectorAll('input')) input.checked = input.value === ascendancy;
    ui.status.textContent = '';
    updatePreview();
    updateCredit();
  }

  function selectAscendancy(name) {
    state.ascendancy = name;
    setSurprise(false); // the user's own pick
    ui.status.textContent = '';
    updatePreview();
  }

  async function copyPrompt() {
    updatePreview();
    if (state.mode === 'improve' && !ownBuildText(ui.own.value)) {
      ui.own.focus();
      ui.status.textContent = 'Paste your build\'s PoB code or describe it first.';
      return;
    }
    try {
      await navigator.clipboard.writeText(ui.preview.value);
      ui.status.textContent = 'Prompt copied. Paste it into your AI chat.';
    } catch {
      ui.preview.focus();
      ui.preview.select();
      ui.status.textContent = 'Copying was blocked: the prompt is selected, press Ctrl+C (or Cmd+C) to copy it.';
    }
  }

  function setSurprise(on) {
    state.surprise = on;
    const choice = ui.classes.querySelector('#surprise-choice');
    if (choice) choice.checked = on;
    updateAscHint();
  }

  // Surprise me picks nothing: no class, ascendancy or skill, and the prompt asks the AI to choose all three,
  // for an unusual build of the kind selected. Picking a class (or typing a skill) is a choice again.
  function surprise() {
    selectClass('', '');
    ui.skill.value = '';
    if (picker) picker.sync();
    setSurprise(true);
    updatePreview();
  }

  ui.skill.maxLength = LIMITS.skill;
  ui.note.maxLength = LIMITS.note;
  ui.own.maxLength = LIMITS.code;
  ui.own.addEventListener('input', () => {
    ui.status.textContent = '';
    updatePreview();
  });
  ui.skill.addEventListener('input', () => {
    if (ui.skill.value.trim()) setSurprise(false); // the user's own skill
    updatePreview();
  });
  ui.note.addEventListener('input', updatePreview);
  ui.copy.addEventListener('click', copyPrompt);
  ui.expand.addEventListener('click', toggleExpand);
  window.addEventListener('resize', fitPreview);
  // Another tab changed My builds.
  window.addEventListener('storage', (e) => {
    if (e.key === null || e.key === STORAGE_KEY) updateSavedCount();
  });
  updateSavedCount();
  root.addEventListener('portraitchange', updateCredit);
  root.addEventListener('iconchange', updateCredit);
  preloadIcons().then((icons) => {
    picker = attachSkillPicker(ui.skill, icons);
  }).catch(() => {});
  renderModes();
  renderKeeps();
  renderClasses(); // Surprise me, before (or without) the class list
  applyMode();
  updatePreview();

  const treeUrl = new URL('../data/tree.json', import.meta.url);
  Promise.all([
    fetch(treeUrl).then((r) => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    }),
    preloadPortraits(),
  ])
    .then(([data]) => {
      state.treeData = data;
      state.classes = pickableClasses(data);
      if (!state.classes.length) throw new Error('no classes');
      ui.classStatus.hidden = true;
      renderClasses();
      renderAscendancies();
      applyMode();
      updateCredit();
    })
    .catch(() => {
      ui.classStatus.textContent =
        'Could not load the class list. You can still copy the prompt: the AI will pick a class.';
    });
}

const root = typeof document !== 'undefined' ? document.getElementById('start-app') : null;
if (root) initPage(root);
