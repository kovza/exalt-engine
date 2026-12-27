// Page wiring: input, URL hash, share link, and rendering of the parsed build.
// Also "My builds" (saved in localStorage) and the two-build compare view.
// All build-derived text, and everything read from localStorage, is untrusted and is written
// with textContent only.

import { clip, decodePobCode, formatNumber, headlineStats, pointBadges, PobError, statGroups } from './pob.js';
import { updateSavedTab } from './nav.js';
import { TreeView, resolveAscendancy, allocatedSummary } from './tree.js';
import {
  MAX_NAME_CHARS,
  MESSAGES,
  STORAGE_KEY,
  addBuild,
  browserStorage,
  findByCode,
  loadBuilds,
  removeBuild,
  renameBuild,
  summarizeBuild,
} from './library.js';
import { GEAR_STATUS_TEXT, buildHeader, compareBuilds, parseCompareHash } from './compare.js';
import { portraitElement, preloadPortraits } from './portraits.js';
import { gemMarker, iconFor, preloadIcons, supportColour } from './icons.js';
import { shareCardBlob, shareCardFileName } from './sharecard.js';
import { buildIdOf, fetchNotes, notesElement, notesIdFrom, notesPanelState, tidyCodeNotes } from './engine-notes.js';

const $ = (id) => document.getElementById(id);

const ui = {
  input: $('code-input'),
  show: $('show-btn'),
  share: $('share-btn'),
  status: $('status'),
  error: $('error'),
  shareFallback: $('share-fallback'),
  shareUrl: $('share-url'),
  build: $('build'),
  name: $('build-name'),
  meta: $('build-meta'),
  stats: $('stats'),
  treeWrap: $('tree-wrap'),
  treeLoading: $('tree-loading'),
  treeNotice: $('tree-notice'),
  allocCounts: $('alloc-counts'),
  buildPoints: $('build-points'),
  savedTab: $('nav-builds'),
  allocLists: $('alloc-lists'),
  skills: $('skills'),
  gear: $('gear'),
  codeNotes: $('code-notes'),
  codeNotesTitle: $('code-notes-title'),
  notes: $('notes'),
  enginePanel: $('engine-panel'),
  engineTitle: $('engine-title'),
  engineNotes: $('engine-notes'),
  inputPanel: document.querySelector('.input-panel'),
  save: $('save-btn'),
  shareImage: $('share-img-btn'),
  copyImage: $('copy-img-btn'),
  portrait: $('build-portrait'),
  portraitCredit: $('portrait-credit'),
  compareWith: $('compare-with-btn'),
  compareForm: $('compare-with'),
  compareInput: $('compare-input'),
  compareGo: $('compare-go'),
  compareCancel: $('compare-cancel'),
  library: $('library'),
  libraryCount: $('library-count'),
  libraryStatus: $('library-status'),
  libraryEmpty: $('library-empty'),
  libraryList: $('library-list'),
  libraryActions: $('library-actions'),
  libraryCompare: $('library-compare'),
  libraryPickHint: $('library-pick-hint'),
  compare: $('compare'),
  compareBack: $('compare-back'),
  compareShare: $('compare-share'),
  compareStatus: $('compare-status'),
  compareShareFallback: $('compare-share-fallback'),
  compareShareUrl: $('compare-share-url'),
  compareHeads: $('compare-heads'),
  cmpStats: $('cmp-stats'),
  cmpSkill: $('cmp-skill'),
  cmpPassives: $('cmp-passives'),
  cmpGear: $('cmp-gear'),
};

const treeView = new TreeView(ui.treeWrap);
let treeData = null;
let treeError = false;
let current = null;
let comparing = null; // { a, b } decode results while the compare view is shown
let compareOverBuild = null; // the build code whose #build= history entry the compare view was pushed on
let loadToken = 0;
const storage = browserStorage();
const picked = new Set(); // ids ticked for comparison in My builds, in tick order (first = A)

// ---------------------------------------------------------------------------
// Small DOM helpers
// ---------------------------------------------------------------------------

function h(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = clip(text, 2000);
  return node;
}

function setStatus(text) {
  ui.status.textContent = text || '';
}

function showError(message) {
  ui.error.textContent = message;
  ui.error.hidden = false;
}

function clearError() {
  ui.error.textContent = '';
  ui.error.hidden = true;
}

// ---------------------------------------------------------------------------
// Loading
// ---------------------------------------------------------------------------

function loadTreeData() {
  fetch('data/tree.json')
    .then((r) => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    })
    .then((data) => {
      treeData = data;
      treeView.setData(data);
      ui.treeLoading.hidden = true;
      if (current) renderTree(current.build);
      if (comparing) renderCompare();
    })
    .catch(() => {
      treeError = true;
      ui.treeLoading.textContent = 'Could not load the passive tree data.';
      if (current) renderTree(current.build);
      if (comparing) renderCompare();
    });
}

function codeFromHash() {
  const hash = location.hash || '';
  if (!hash.startsWith('#build=')) return '';
  const raw = hash.slice('#build='.length);
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

function shareLink(code) {
  // without ?notes=: the notes belong to the link Exalt Engine gave, not to links passed on
  return `${location.href.split('#')[0].split('?')[0]}#build=${code}`;
}

// Notes Exalt Engine keeps with the build it opened here by id (/b/<id> → ?notes=<id>#build=<code>): shown
// only beside the build whose id that is (the id is a hash of its code), never beside another code
// pasted or opened in the same tab.
const engineNotes = { id: notesIdFrom(location.search) };

async function renderEngineNotes(build) {
  ui.engineNotes.replaceChildren();
  updateNotesPanel();
  if (!engineNotes.id || !current || current.build !== build) return;
  const shown = current;
  if ((await buildIdOf(shown.code)) !== engineNotes.id || current !== shown) return;
  const notes = await fetchNotes(engineNotes.id); // each time: they can change, and it's a tiny local request
  if (current !== shown) return;
  if (notes && notes.not_supported) {
    // its damage isn't counted: the code says 0, which would read as none (the share image reads these too)
    for (const stat of ['CombinedDPS', 'TotalDPS']) build.stats.delete(stat);
    renderStats(build);
  }
  const box = notesElement(notes);
  if (!box) return;
  ui.engineNotes.replaceChildren(box);
  updateNotesPanel();
}

function updateNotesPanel() {
  const state = notesPanelState(ui.engineNotes.childElementCount > 0, !ui.codeNotes.hidden);
  ui.enginePanel.hidden = state.hidden;
  ui.engineTitle.textContent = state.title;
  ui.codeNotesTitle.hidden = !state.codeHeading;
}

function errorText(err) {
  return err instanceof PobError ? err.message : 'Something went wrong while reading this code.';
}

async function showBuild(raw, { fromHash = false } = {}) {
  if (String(raw).includes('#compare=')) {
    const pair = parseCompareHash(raw);
    if (pair) return showCompare(pair[0], pair[1]);
  }
  const token = ++loadToken;
  clearError();
  ui.shareFallback.hidden = true;
  setStatus('Reading code...');
  try {
    const result = await decodePobCode(raw);
    if (token !== loadToken) return;
    current = result;
    leaveCompareView();
    render(result.build);
    setBuildActions(true);
    if (!fromHash && codeFromHash() !== result.code) {
      history.replaceState(null, '', `#build=${result.code}`);
    }
    setStatus('');
  } catch (err) {
    if (token !== loadToken) return;
    current = null;
    leaveCompareView();
    ui.build.hidden = true;
    setBuildActions(false);
    setStatus('');
    showError(errorText(err));
  }
  renderLibrary();
}

function setBuildActions(enabled) {
  ui.share.disabled = !enabled;
  ui.shareImage.disabled = !enabled;
  ui.copyImage.disabled = !enabled;
  ui.compareWith.disabled = !enabled;
  if (!enabled) toggleCompareForm(false);
}

async function copyLink(url, { fallback, input, status }) {
  try {
    await navigator.clipboard.writeText(url);
    status('Link copied.');
    fallback.hidden = true;
  } catch {
    input.value = url;
    fallback.hidden = false;
    input.focus();
    input.select();
    status('');
  }
}

function copyShareLink() {
  if (!current) return;
  copyLink(shareLink(current.code), { fallback: ui.shareFallback, input: ui.shareUrl, status: setStatus });
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

function render(build) {
  ui.build.hidden = false;
  renderHeader(build);
  renderStats(build);
  renderSkills(build);
  renderGear(build);
  renderNotes(build);
  renderEngineNotes(build);
  renderTree(build);
}

function renderHeader(build) {
  const head = buildHeader(build, treeData);
  ui.name.textContent = head.title;
  ui.meta.textContent = head.meta;
  ui.portrait.replaceChildren(
    portraitElement(head.className, head.ascendancy, { size: 'md', decorative: true, classFallback: true })
  );
}

function renderStats(build) {
  ui.stats.replaceChildren();
  const list = headlineStats(build.stats);
  if (!list.length) {
    ui.stats.append(h('p', 'muted panel', 'This code has no saved stats. Open it in Path of Building to calculate them.'));
    return;
  }
  const tile = (s) => {
    const card = h('div', `stat stat-${s.kind}`);
    if (s.tone) card.classList.add(`tone-${s.tone}`);
    if (s.element) card.dataset.element = s.element;
    card.append(h('span', 'stat-label', s.label), h('span', 'stat-value', s.text));
    card.title = `${s.stat}: ${Number.isFinite(s.value) ? s.value : s.text}`;
    return card;
  };
  const groups = statGroups(list);
  const split = h('div', 'stats-split');
  if (groups.hero) split.append(tile(groups.hero));
  if (groups.tiles.length) {
    const tiles = h('div', 'stats-tiles');
    tiles.append(...groups.tiles.map(tile));
    split.append(tiles);
  }
  if (groups.resists.length) {
    const res = h('div', 'stats-res');
    res.append(h('h4', 'stats-res-title', 'Resistances'), ...groups.resists.map(tile));
    split.append(res);
  }
  ui.stats.append(split);
}

function renderPoints(summary) {
  const badges = summary ? pointBadges(summary.points, summary.ascPoints) : [];
  ui.buildPoints.replaceChildren(
    ...badges.map((text, i) => h('span', i ? 'points-asc' : 'points-passive', text))
  );
  ui.buildPoints.hidden = !badges.length;
}

function renderSkills(build) {
  ui.skills.replaceChildren();
  const groups = build.skills.groups;
  if (!groups.length) {
    ui.skills.append(h('p', 'muted', 'No skills in this build.'));
    return;
  }
  const mainGem = build.mainSkill && build.mainSkill.gem;
  for (const g of groups) {
    const box = h('div', 'skill-group');
    if (g.isMain) box.classList.add('is-main');
    if (!g.enabled) box.classList.add('is-disabled');
    const head = h('div', 'skill-head');
    // the main skill's icon, larger, beside its group's title (the share image draws it too)
    if (g.isMain && mainGem && g.gems.includes(mainGem) && iconFor(mainGem)) {
      const icon = gemMarker(mainGem, { size: 40, fallback: false });
      icon.classList.add('skill-head-icon');
      head.append(icon);
    }
    const actives = g.gems.filter((x) => !x.support).map((x) => x.name);
    head.append(h('span', 'skill-title', g.label || actives.join(', ') || `Group ${g.index}`));
    if (g.isMain) head.append(h('span', 'tag tag-main', 'Main skill'));
    if (!g.enabled) head.append(h('span', 'tag tag-off', 'Disabled'));
    box.append(head);
    const src = [];
    if (g.source) src.push(g.source.kind === 'item' ? `Granted by ${g.source.label}` : g.source.label);
    if (g.slot) src.push(`Slot: ${g.slot}`);
    if (src.length) box.append(h('p', 'skill-source', src.join(' · ')));
    const ul = h('ul', 'gem-list');
    for (const gem of g.gems) {
      const li = h('li', gem.support ? 'gem gem-support' : 'gem gem-active');
      if (!gem.enabled) li.classList.add('is-disabled');
      if (gem === mainGem) li.classList.add('is-main');
      li.append(gemMarker(gem)); // the skill's icon, else a dot (a support's coloured by its attribute)
      li.append(h('span', 'gem-name', gem.name));
      const bits = [];
      if (gem.level) bits.push(`Lv ${gem.level}`);
      if (gem.quality) bits.push(`Q ${gem.quality}%`);
      const meta = h('span', 'gem-meta', bits.join(' · '));
      if (gem.support) meta.prepend(h('span', 'gem-kind', 'Support'));
      if (!gem.enabled) meta.append(h('span', 'gem-kind gem-off', 'disabled'));
      li.append(meta);
      ul.append(li);
    }
    box.append(ul);
    ui.skills.append(box);
  }
  showArtCredit(); // icons drawn before may be gone
}

function modList(mods, className) {
  const ul = h('ul', `mods ${className}`);
  for (const m of mods) {
    const li = h('li', m.kind ? `mod mod-${m.kind}` : 'mod', m.text);
    if (m.raw !== m.text) li.title = m.raw;
    ul.append(li);
  }
  return ul;
}

function renderGear(build) {
  ui.gear.replaceChildren();
  if (!build.items.length) {
    ui.gear.append(h('p', 'muted', 'No equipped items.'));
    return;
  }
  const grid = h('div', 'gear-grid');
  for (const it of build.items) {
    const rarity = (it.rarity || 'NORMAL').toLowerCase().replace(/[^a-z]/g, '');
    const card = h('article', `item rarity-${rarity}`);
    let slot = it.slot;
    if (it.nodeId && treeData && treeData.nodes[String(it.nodeId)]) {
      slot = `Jewel socket (${treeData.nodes[String(it.nodeId)].n})`;
    }
    card.append(h('div', 'item-slot', slot));
    const head = h('div', 'item-head');
    if (it.name) head.append(h('div', 'item-name', it.name));
    if (it.base) head.append(h('div', it.name ? 'item-base' : 'item-name', it.base));
    card.append(head);
    if (it.implicits.length) card.append(modList(it.implicits, 'mods-implicit'));
    if (it.implicits.length && it.explicits.length) card.append(h('hr', 'mod-sep'));
    if (it.explicits.length) card.append(modList(it.explicits, 'mods-explicit'));
    for (const f of it.flags) card.append(h('div', `item-flag flag-${f.toLowerCase()}`, f));
    grid.append(card);
  }
  ui.gear.append(grid);
}

function renderNotes(build) {
  const text = tidyCodeNotes(build.notes);
  ui.notes.textContent = text;
  ui.codeNotes.hidden = !text;
  updateNotesPanel();
}

function renderAllocLists(summary) {
  ui.allocLists.replaceChildren();
  const sections = [
    ['Keystones', summary.keystones],
    ['Notables', summary.notables],
    ['Ascendancy', summary.ascendancy],
  ];
  for (const [title, list] of sections) {
    if (!list.length) continue;
    const sec = h('div', 'alloc-section');
    sec.append(h('h4', '', `${title} (${list.length})`));
    const ul = h('ul', 'alloc-list');
    for (const n of list) {
      const li = h('li');
      const btn = h('button', `node-link node-${n.type.toLowerCase()}`, n.name);
      btn.type = 'button';
      btn.title = n.stats.join('\n');
      btn.addEventListener('click', () => {
        ui.treeWrap.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        treeView.focusNode(n.id);
      });
      li.append(btn);
      if (n.stats.length) li.append(h('div', 'node-stats', n.stats.join(' · ')));
      ul.append(li);
    }
    sec.append(ul);
    ui.allocLists.append(sec);
  }
  if (!ui.allocLists.children.length) {
    ui.allocLists.append(h('p', 'muted', 'No keystones or notables allocated.'));
  }
}

function renderTree(build) {
  const spec = build.tree;
  const notices = [];
  if (!spec) {
    notices.push('This build has no passive tree.');
  }
  if (!treeData) {
    ui.allocCounts.textContent = treeError ? 'Passive tree data unavailable.' : 'Loading passive tree...';
    renderPoints(null);
    ui.allocLists.replaceChildren();
    ui.treeNotice.textContent = notices.join(' ');
    ui.treeNotice.hidden = !notices.length;
    return;
  }
  renderHeader(build); // ascendancy name may only be known once tree data has loaded
  const allocated = spec ? spec.nodes : new Set();
  if (spec && spec.treeVersion && treeData.treeVersion && spec.treeVersion !== treeData.treeVersion) {
    notices.push(
      `This build uses passive tree version ${spec.treeVersion}; the viewer has ${treeData.treeVersion}. ` +
        'Some nodes may be missing or placed differently.'
    );
  }
  const summary = allocatedSummary(treeData, allocated, spec ? spec.variantOverrides : new Map());
  if (summary.missing.length) {
    notices.push(`${summary.missing.length} allocated node(s) are not in this tree version and are not shown.`);
  }
  ui.treeNotice.textContent = notices.join(' ');
  ui.treeNotice.hidden = !notices.length;
  ui.allocCounts.textContent = `${summary.points} passive point${summary.points === 1 ? '' : 's'} · ${summary.ascPoints} ascendancy point${summary.ascPoints === 1 ? '' : 's'}`;
  renderPoints(summary);
  renderAllocLists(summary);

  const cls = (treeData.classes || []).find((c) => spec && c.id === spec.classId);
  const socketItems = new Map();
  for (const it of build.items) {
    if (it.nodeId) socketItems.set(it.nodeId, it.name || it.base);
  }
  treeView.setBuild({
    allocated,
    ascendancy: resolveAscendancy(treeData, build),
    className: build.className,
    classStart: cls ? cls.startNode : null,
    attrOverrides: spec ? spec.attrOverrides : new Map(),
    variantOverrides: spec ? spec.variantOverrides : new Map(),
    socketItems,
  });
  treeView.resize();
  treeView.fitAllocated();
}

// ---------------------------------------------------------------------------
// My builds (saved in this browser)
// ---------------------------------------------------------------------------

const EMPTY_LIBRARY_TEXT = 'No saved builds yet. Show a build and press “Save build”.';

function messageFor(error) {
  return MESSAGES[error] || 'Something went wrong with My Saved Builds.';
}

function setLibraryStatus(text) {
  ui.libraryStatus.textContent = text || '';
}

function formatDate(ts) {
  try {
    return new Date(ts).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  } catch {
    return '';
  }
}

function updateSaveButton() {
  const saved = current ? findByCode(loadBuilds(storage).builds, current.code) : null;
  ui.save.disabled = !current;
  // aria-disabled (not disabled) once saved, so keyboard focus stays on the button.
  if (saved) ui.save.setAttribute('aria-disabled', 'true');
  else ui.save.removeAttribute('aria-disabled');
  ui.save.textContent = saved ? 'Saved' : 'Save build';
}

function saveCurrent() {
  if (!current) return;
  if (ui.save.getAttribute('aria-disabled') === 'true') {
    setStatus(MESSAGES.duplicate);
    return;
  }
  const head = buildHeader(current.build, treeData);
  const res = addBuild(storage, {
    code: current.code,
    name: head.title,
    summary: summarizeBuild(current.build, head.ascendancy),
  });
  if (res.ok) {
    clearError();
    setStatus('Saved to My Saved Builds.');
  } else if (res.error === 'duplicate') {
    setStatus(MESSAGES.duplicate);
  } else {
    setStatus('');
    showError(messageFor(res.error));
  }
  renderLibrary();
}

function entryButton(text, action, label) {
  const btn = h('button', 'btn btn-small', text);
  btn.type = 'button';
  btn.dataset.action = action;
  btn.setAttribute('aria-label', label);
  return btn;
}

function focusEntry(id, action) {
  const li = Array.from(ui.libraryList.children).find((x) => x.dataset.id === id);
  const target = li && li.querySelector(`[data-action="${action}"]`);
  if (target) target.focus();
}

function renderLibrary() {
  const state = loadBuilds(storage);
  const builds = state.builds;
  for (const id of [...picked]) if (!builds.some((b) => b.id === id)) picked.delete(id);
  ui.libraryCount.textContent = state.ok && builds.length ? `(${builds.length})` : '';
  updateSavedTab(ui.savedTab, state.ok ? builds.length : 0);
  ui.libraryList.replaceChildren();
  ui.libraryEmpty.textContent = state.ok ? EMPTY_LIBRARY_TEXT : messageFor(state.error);
  ui.libraryEmpty.hidden = state.ok && builds.length > 0;
  ui.libraryActions.hidden = builds.length < 2;
  for (const entry of builds) ui.libraryList.append(libraryEntry(entry));
  updatePickState();
  updateSaveButton();
}

// The page shows either the viewer or My Saved Builds; ?view=builds is the second, so the tab can be linked to.
const VIEW_TABS = Array.from(document.querySelectorAll('.app-tab[data-view]'));

function viewFromUrl() {
  return new URLSearchParams(location.search).get('view') === 'builds' ? 'builds' : 'viewer';
}

function setView(view, { push = false } = {}) {
  const builds = view === 'builds';
  document.body.classList.toggle('view-builds', builds);
  for (const tab of VIEW_TABS) {
    if (tab.dataset.view === view) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  }
  if (builds) ui.library.open = true;
  const params = new URLSearchParams(location.search);
  if (builds) params.set('view', 'builds');
  else params.delete('view');
  const query = params.toString();
  const url = `${location.pathname}${query ? `?${query}` : ''}${location.hash}`;
  if (url !== location.pathname + location.search + location.hash) {
    history[push ? 'pushState' : 'replaceState'](history.state, '', url);
  }
}

function libraryEntry(entry) {
  const s = entry.summary;
  const li = h('li', 'lib-item');
  li.dataset.id = entry.id;
  if (current && current.code === entry.code && !comparing) li.classList.add('is-current');

  const pick = h('label', 'lib-pick');
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.checked = picked.has(entry.id);
  box.setAttribute('aria-label', `Compare ${entry.name}`);
  box.addEventListener('change', () => {
    if (box.checked) picked.add(entry.id);
    else picked.delete(entry.id);
    updatePickState();
  });
  pick.append(box, h('span', 'lib-pick-text', 'Compare'));

  const main = h('div', 'lib-main');
  const name = h('div', 'lib-name', entry.name);
  const who = s.ascendancy ? `${s.className} (${s.ascendancy})` : s.className;
  const meta = [who, s.level ? `Level ${s.level}` : '', s.mainSkill].filter(Boolean).join(' · ');
  const nums = [];
  if (s.dps !== null) nums.push(`DPS ${formatNumber(s.dps)}`);
  if (s.es !== null && (s.life === null || s.es > s.life)) nums.push(`Energy Shield ${formatNumber(s.es)}`);
  else if (s.life !== null) nums.push(`Life ${formatNumber(s.life)}`);
  const date = formatDate(entry.savedAt);
  if (date) nums.push(`Saved ${date}`);
  main.append(name, h('div', 'lib-meta', meta || 'Unknown class'), h('div', 'lib-stats', nums.join(' · ')));

  const actions = h('div', 'lib-actions');
  const open = entryButton('Open', 'open', `Open ${entry.name}`);
  const rename = entryButton('Rename', 'rename', `Rename ${entry.name}`);
  const del = entryButton('Delete', 'delete', `Delete ${entry.name}`);
  open.addEventListener('click', () => openSaved(entry));
  rename.addEventListener('click', () => startRename(li, main, actions, entry));
  del.addEventListener('click', () => deleteSaved(del, entry));
  actions.append(open, rename, del);

  li.append(pick, main, actions);
  return li;
}

function updatePickState() {
  const full = picked.size >= 2;
  for (const box of ui.libraryList.querySelectorAll('.lib-pick input')) {
    box.disabled = full && !box.checked;
  }
  ui.libraryCompare.disabled = picked.size !== 2;
  ui.libraryPickHint.textContent =
    picked.size === 2 ? 'Ready: the first one ticked is A.' : picked.size === 1 ? 'Tick one more build.' : 'Tick two builds to compare them.';
}

async function openSaved(entry) {
  setView('viewer');
  setLibraryStatus('');
  ui.input.value = entry.code;
  await showBuild(entry.code);
  if (current && current.code === entry.code) focusBuild();
}

function focusBuild() {
  ui.name.tabIndex = -1;
  ui.name.focus({ preventScroll: true });
  ui.build.scrollIntoView({ block: 'start' });
}

function startRename(li, main, actions, entry) {
  setLibraryStatus('');
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'lib-rename';
  input.maxLength = MAX_NAME_CHARS;
  input.value = entry.name;
  input.setAttribute('aria-label', `New name for ${entry.name}`);
  const save = entryButton('Save', 'rename-save', 'Save name');
  const cancel = entryButton('Cancel', 'rename-cancel', 'Cancel renaming');
  const commit = () => {
    const res = renameBuild(storage, entry.id, input.value);
    if (!res.ok) {
      setLibraryStatus(messageFor(res.error));
      if (res.error === 'empty') return input.focus();
    } else {
      setLibraryStatus('Renamed.');
    }
    renderLibrary();
    focusEntry(entry.id, 'rename');
  };
  const abort = () => {
    renderLibrary();
    focusEntry(entry.id, 'rename');
  };
  save.addEventListener('click', commit);
  cancel.addEventListener('click', abort);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      commit();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      abort();
    }
  });
  main.firstChild.replaceWith(input);
  actions.replaceChildren(save, cancel);
  li.classList.add('is-renaming');
  input.focus();
  input.select();
}

function deleteSaved(btn, entry) {
  if (btn.dataset.armed !== '1') {
    btn.dataset.armed = '1';
    btn.textContent = 'Really delete?';
    btn.classList.add('btn-danger');
    const disarm = () => {
      clearTimeout(timer);
      btn.removeEventListener('blur', disarm);
      if (!btn.isConnected) return;
      btn.dataset.armed = '';
      btn.textContent = 'Delete';
      btn.classList.remove('btn-danger');
    };
    const timer = setTimeout(disarm, 5000);
    btn.addEventListener('blur', disarm);
    return;
  }
  const items = Array.from(ui.libraryList.children);
  const at = items.findIndex((x) => x.dataset.id === entry.id);
  const res = removeBuild(storage, entry.id);
  setLibraryStatus(res.ok ? `Deleted “${clip(entry.name, MAX_NAME_CHARS)}”.` : messageFor(res.error));
  renderLibrary();
  const next = ui.libraryList.children[Math.min(at, ui.libraryList.children.length - 1)];
  if (next) focusEntry(next.dataset.id, 'open');
  else ui.library.querySelector('summary').focus();
}

function comparePicked() {
  const { builds } = loadBuilds(storage);
  const pair = [...picked].map((id) => builds.find((b) => b.id === id)).filter(Boolean);
  if (pair.length !== 2) {
    renderLibrary();
    return;
  }
  setLibraryStatus('');
  showCompare(pair[0].code, pair[1].code);
}

// ---------------------------------------------------------------------------
// Compare view
// ---------------------------------------------------------------------------

function compareLink(codeA, codeB) {
  return `${location.href.split('#')[0].split('?')[0]}#compare=${codeA},${codeB}`;
}

function toggleCompareForm(open) {
  ui.compareForm.hidden = !open;
  ui.compareWith.setAttribute('aria-expanded', String(open));
  if (open) ui.compareInput.focus();
}

function compareWithCurrent() {
  if (!current) return;
  if (!ui.compareInput.value.trim()) {
    showError('Paste the second build code first.');
    ui.compareInput.focus();
    return;
  }
  showCompare(current.code, ui.compareInput.value);
}

async function showCompare(rawA, rawB, { fromHash = false } = {}) {
  const token = ++loadToken;
  clearError();
  setStatus('Reading codes...');
  let a;
  let b;
  try {
    a = await decodePobCode(rawA);
  } catch (err) {
    return compareFailed(token, `Build A: ${errorText(err)}`);
  }
  try {
    b = await decodePobCode(rawB);
  } catch (err) {
    return compareFailed(token, `Build B: ${errorText(err)}`);
  }
  if (token !== loadToken) return;
  setStatus('');
  comparing = { a, b };
  const hash = `#compare=${a.code},${b.code}`;
  if (!fromHash && location.hash !== hash) {
    compareOverBuild = codeFromHash() || null;
    history.pushState(null, '', hash);
  } else {
    compareOverBuild = null;
  }
  ui.compareInput.value = '';
  toggleCompareForm(false);
  enterCompareView();
  renderCompare();
}

function compareFailed(token, message) {
  if (token !== loadToken) return;
  setStatus('');
  leaveCompareView();
  showError(message);
}

function enterCompareView() {
  ui.inputPanel.hidden = true;
  ui.build.hidden = true;
  ui.compare.hidden = false;
  ui.compareShareFallback.hidden = true;
  ui.compareStatus.textContent = '';
  ui.compareBack.textContent = current ? '← Back to build' : '← Back';
  renderLibrary();
  const title = $('compare-title');
  title.tabIndex = -1;
  title.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function leaveCompareView() {
  if (!comparing && ui.compare.hidden) return;
  comparing = null;
  ui.compare.hidden = true;
  ui.inputPanel.hidden = false;
  if (current) {
    ui.build.hidden = false;
    treeView.resize();
    treeView.fitAllocated();
  }
  renderLibrary();
}

function backToBuild() {
  if (current && compareOverBuild === current.code) {
    // the compare view was pushed on top of this build's entry: going back keeps history tidy,
    // and the hashchange handler leaves the compare view and moves focus
    compareOverBuild = null;
    history.back();
    return;
  }
  ++loadToken;
  leaveCompareView();
  if (current) {
    history.replaceState(null, '', `#build=${current.code}`);
    focusBuild();
  } else {
    history.replaceState(null, '', location.pathname + location.search);
    ui.input.focus();
  }
}

function renderCompare() {
  if (!comparing) return;
  const cmp = compareBuilds(comparing.a.build, comparing.b.build, treeData);
  renderCompareHeads(cmp.headers);
  renderCompareStats(cmp.stats);
  renderCompareSkills(cmp.skills);
  renderComparePassives(cmp.passives);
  renderCompareGear(cmp.gear);
}

function sideTag(tag) {
  return h('span', `cmp-tag cmp-tag-${tag.toLowerCase()}`, tag);
}

function renderCompareHeads(headers) {
  ui.compareHeads.replaceChildren();
  const sides = [comparing.a, comparing.b];
  headers.forEach((head, i) => {
    const tag = i === 0 ? 'A' : 'B';
    const card = h('article', `panel cmp-head cmp-side-${tag.toLowerCase()}`);
    const top = h('div', 'cmp-head-top');
    top.append(sideTag(tag), h('h3', 'cmp-head-title', head.title));
    const open = h('button', 'btn btn-small', 'Open this build');
    open.type = 'button';
    open.setAttribute('aria-label', `Open build ${tag}`);
    const code = sides[i].code;
    open.addEventListener('click', async () => {
      ui.input.value = code;
      await showBuild(code);
      if (current && current.code === code) focusBuild();
    });
    card.append(top, h('p', 'build-meta', head.meta || 'Unknown class'), open);
    ui.compareHeads.append(card);
  });
}

function cmpTable(caption, headings) {
  const table = h('table', 'cmp-table');
  const thead = h('thead');
  const row = h('tr');
  for (const text of headings) {
    const th = h('th', '', text);
    th.scope = 'col';
    row.append(th);
  }
  thead.append(row);
  const tbody = h('tbody');
  table.append(h('caption', 'visually-hidden', caption), thead, tbody);
  return { table, tbody };
}

function cell(label, text, className = '') {
  const td = h('td', className, text);
  td.dataset.label = label;
  return td;
}

function rowHead(text) {
  const th = h('th', '', text);
  th.scope = 'row';
  return th;
}

function renderCompareStats(stats) {
  ui.cmpStats.replaceChildren();
  if (!stats.length) {
    ui.cmpStats.append(h('p', 'muted', 'Neither code has saved stats. Open them in Path of Building to calculate them.'));
    return;
  }
  const { table, tbody } = cmpTable('Headline stats of build A and build B', ['Stat', 'A', 'B', 'B compared with A']);
  table.classList.add('cmp-stats-table');
  for (const s of stats) {
    const tr = h('tr');
    const th = rowHead(s.label);
    if (s.element) th.dataset.element = s.element;
    const tone = (side) => (side && side.tone ? `tone-${side.tone}` : '');
    const a = cell('A', s.a ? s.a.text : '–', tone(s.a));
    const b = cell('B', s.b ? s.b.text : '–', tone(s.b));
    const d = cell('B vs A', '', `cmp-diff diff-${s.diff.better || 'none'}`);
    d.append(h('span', 'cmp-diff-text', s.diff.text));
    if (s.diff.better === 'a' || s.diff.better === 'b') {
      d.append(h('span', 'cmp-better', `${s.diff.better.toUpperCase()} better`));
      (s.diff.better === 'a' ? a : b).classList.add('is-better');
    }
    tr.append(th, a, b, d);
    tbody.append(tr);
  }
  const wrap = h('div', 'cmp-table-wrap');
  wrap.append(table);
  ui.cmpStats.append(wrap, h('p', 'hint', 'Higher is better for every stat here. ▲ means B is higher than A, ▼ lower.'));
}

function renderCompareSkills(skills) {
  ui.cmpSkill.replaceChildren();
  const cols = h('div', 'cmp-cols');
  for (const tag of ['A', 'B']) {
    const side = tag === 'A' ? skills.a : skills.b;
    const only = new Set((tag === 'A' ? skills.supports.onlyA : skills.supports.onlyB).map((n) => n.toLowerCase()));
    const col = h('div', 'cmp-col');
    const title = h('h4', 'cmp-col-title');
    title.append(sideTag(tag));
    if (side.name && iconFor(side)) title.append(gemMarker(side, { size: 28, fallback: false }));
    title.append(h('span', '', side.name || 'No main skill'));
    col.append(title);
    if (!side.supports.length) {
      col.append(h('p', 'muted', 'No supports.'));
    } else {
      const ul = h('ul', 'cmp-gems');
      for (const g of side.supports) {
        const isOnly = g.enabled && only.has(g.name.toLowerCase());
        const li = h('li', `cmp-gem${isOnly ? ' is-only' : ''}${g.enabled ? '' : ' is-disabled'}`);
        // a dot only where the support's attribute is known (its colour), as the skills panel shows it
        if (supportColour(g)) li.append(gemMarker({ ...g, support: true }));
        li.append(h('span', 'gem-name', g.name));
        if (isOnly) li.append(h('span', 'tag tag-only', `Only in ${tag}`));
        if (!g.enabled) li.append(h('span', 'tag tag-off', 'Disabled'));
        ul.append(li);
      }
      col.append(ul);
    }
    cols.append(col);
  }
  const sup = skills.supports;
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  ui.cmpSkill.append(
    h(
      'p',
      'cmp-summary',
      `${skills.sameSkill ? 'Same main skill' : 'Different main skills'} · ${plural(sup.shared.length, 'shared support')} · ` +
        `${sup.onlyA.length} only in A · ${sup.onlyB.length} only in B`
    ),
    cols
  );
}

function nameChips(names, className) {
  if (!names.length) return h('p', 'muted cmp-none', 'None');
  const ul = h('ul', `cmp-chips ${className}`);
  for (const n of names) ul.append(h('li', 'cmp-chip', n));
  return ul;
}

function renderComparePassives(p) {
  ui.cmpPassives.replaceChildren();
  if (!p) {
    ui.cmpPassives.append(
      h('p', 'muted', treeError ? 'Passive tree data is unavailable, so passives cannot be compared.' : 'Loading passive tree...')
    );
    return;
  }
  ui.cmpPassives.append(
    h(
      'p',
      'cmp-summary',
      `Passive points: A ${p.points[0]} · B ${p.points[1]}. Ascendancy points: A ${p.ascPoints[0]} · B ${p.ascPoints[1]}.`
    )
  );
  let any = false;
  for (const [title, key] of [
    ['Keystones', 'keystones'],
    ['Notables', 'notables'],
    ['Ascendancy notables', 'ascendancy'],
  ]) {
    const d = p[key];
    if (!d.onlyA.length && !d.onlyB.length && !d.shared.length) continue;
    any = true;
    const block = h('div', 'cmp-passive');
    const head = h('h4', 'cmp-passive-title', title);
    head.append(h('span', 'muted', ` · ${d.shared.length} shared`));
    block.append(head);
    const cols = h('div', 'cmp-cols');
    for (const tag of ['A', 'B']) {
      const names = tag === 'A' ? d.onlyA : d.onlyB;
      const col = h('div', 'cmp-col');
      const sub = h('h5', 'cmp-sub');
      sub.append(sideTag(tag), h('span', '', `Only in ${tag} (${names.length})`));
      col.append(sub, nameChips(names, `chips-${tag.toLowerCase()}`));
      cols.append(col);
    }
    block.append(cols);
    if (d.shared.length) {
      const more = h('details', 'cmp-shared');
      more.append(h('summary', '', `Show the ${d.shared.length} shared`), nameChips(d.shared, 'chips-shared'));
      block.append(more);
    }
    ui.cmpPassives.append(block);
  }
  if (!any) ui.cmpPassives.append(h('p', 'muted', 'Neither build has keystones or notables allocated.'));
}

function itemCell(label, side) {
  const td = cell(label, '');
  if (!side) {
    td.append(h('span', 'muted', 'Empty'));
    return td;
  }
  const box = h('div', `cmp-item rarity-${side.rarity}`);
  box.append(h('span', 'cmp-item-name', side.name || side.base));
  if (side.name && side.base) box.append(h('span', 'cmp-item-base', side.base));
  td.append(box);
  return td;
}

function renderCompareGear(gear) {
  ui.cmpGear.replaceChildren();
  if (!gear.length) {
    ui.cmpGear.append(h('p', 'muted', 'Neither build has equipped items.'));
    return;
  }
  const differ = gear.filter((r) => r.status !== 'same').length;
  ui.cmpGear.append(h('p', 'cmp-summary', `${differ} of ${gear.length} slot${gear.length === 1 ? '' : 's'} differ.`));
  const { table, tbody } = cmpTable('Equipped items of build A and build B by slot', ['Slot', 'A', 'B', 'Difference']);
  for (const row of gear) {
    const tr = h('tr', row.status === 'same' ? 'is-same' : 'is-diff');
    tr.append(
      rowHead(row.slot),
      itemCell('A', row.a),
      itemCell('B', row.b),
      cell('', `${row.status === 'same' ? '' : '≠ '}${GEAR_STATUS_TEXT[row.status]}`, `cmp-status status-${row.status}`)
    );
    tbody.append(tr);
  }
  const wrap = h('div', 'cmp-table-wrap');
  wrap.append(table);
  ui.cmpGear.append(wrap);
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------

ui.show.addEventListener('click', () => showBuild(ui.input.value));
ui.input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    showBuild(ui.input.value);
  }
});
ui.share.addEventListener('click', copyShareLink);
ui.save.addEventListener('click', saveCurrent);

// ---------------------------------------------------------------------------
// Share image (see sharecard.js)
// ---------------------------------------------------------------------------

function loadedPortrait() {
  // the header portrait, if a real one loaded (shareCardBlob redraws without it if it taints the canvas)
  return ui.portrait.querySelector('.portrait-loaded img') || null;
}

function loadedSkillIcon() {
  // the main skill's icon in the skills panel, if it loaded (same-origin, so it never taints the canvas)
  return ui.skills.querySelector('.skill-head-icon.gem-icon-loaded img') || null;
}

function cardOptions() {
  // the header's logo is the viewer's own file (same origin), so drawing it never taints the canvas
  const logo = document.querySelector('.app-brand .app-logo');
  return { treeData, portrait: loadedPortrait(), skillIcon: loadedSkillIcon(), logo, title: ui.name.textContent };
}

async function downloadShareImage() {
  if (!current) return;
  setStatus('Drawing image...');
  try {
    const blob = await shareCardBlob(current.build, { ...cardOptions(), scale: 2 });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = shareCardFileName(current.build, cardOptions());
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    setStatus('Image saved.');
  } catch {
    setStatus('Could not draw the image.');
  }
}

async function copyShareImage() {
  if (!current) return;
  // Pass the Promise itself: Safari only allows the write when the ClipboardItem is made in the click.
  const item = new ClipboardItem({ 'image/png': shareCardBlob(current.build, cardOptions()) });
  try {
    await navigator.clipboard.write([item]);
    setStatus('Image copied.');
  } catch {
    setStatus('Could not copy the image; use "Share image" to download it instead.');
  }
}

ui.copyImage.hidden = !(typeof ClipboardItem === 'function' && navigator.clipboard && navigator.clipboard.write);
ui.shareImage.addEventListener('click', downloadShareImage);
ui.copyImage.addEventListener('click', copyShareImage);
// the art credit, while a portrait or a skill icon is shown (also checked after the skills are drawn again)
function showArtCredit() {
  ui.portraitCredit.hidden = !document.querySelector('.portrait-loaded, .gem-icon-loaded');
}
document.addEventListener('portraitchange', showArtCredit);
document.addEventListener('iconchange', showArtCredit);
preloadPortraits().then(() => {
  if (current && !ui.build.hidden) renderHeader(current.build);
}).catch(() => {});
preloadIcons().then(() => {
  if (current && !ui.build.hidden) renderSkills(current.build);
  if (comparing) renderCompare();
  showArtCredit();
}).catch(() => {});
ui.compareWith.addEventListener('click', () => toggleCompareForm(ui.compareForm.hidden));
ui.compareCancel.addEventListener('click', () => {
  toggleCompareForm(false);
  ui.compareWith.focus();
});
ui.compareGo.addEventListener('click', compareWithCurrent);
ui.compareInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    compareWithCurrent();
  }
});
ui.libraryCompare.addEventListener('click', () => {
  setView('viewer');
  comparePicked();
});
for (const tab of VIEW_TABS) {
  tab.addEventListener('click', (e) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return; // new tab or window
    e.preventDefault();
    if (tab.getAttribute('aria-disabled') === 'true') return;
    setView(tab.dataset.view, { push: viewFromUrl() !== tab.dataset.view });
  });
}
window.addEventListener('popstate', () => setView(viewFromUrl()));
ui.compareBack.addEventListener('click', backToBuild);
ui.compareShare.addEventListener('click', () => {
  if (!comparing) return;
  copyLink(compareLink(comparing.a.code, comparing.b.code), {
    fallback: ui.compareShareFallback,
    input: ui.compareShareUrl,
    status: (t) => (ui.compareStatus.textContent = t),
  });
});
// Another tab changed My builds.
window.addEventListener('storage', (e) => {
  if (e.key === null || e.key === STORAGE_KEY) renderLibrary();
});
$('zoom-in').addEventListener('click', () => treeView.zoomBy(1.4));
$('zoom-out').addEventListener('click', () => treeView.zoomBy(1 / 1.4));
$('fit-build').addEventListener('click', () => treeView.fitAllocated());
$('fit-all').addEventListener('click', () => treeView.fitAll());
window.addEventListener('hashchange', () => {
  if (location.hash) setView('viewer'); // a build or comparison link opened in this tab
  const pair = parseCompareHash(location.hash);
  if (pair) {
    if (!comparing || comparing.a.code !== pair[0] || comparing.b.code !== pair[1]) {
      showCompare(pair[0], pair[1], { fromHash: true });
    }
    return;
  }
  const code = codeFromHash();
  if (code && (!current || current.code !== code)) {
    ui.input.value = code;
    showBuild(code, { fromHash: true });
  } else if (comparing) {
    ++loadToken;
    compareOverBuild = null;
    leaveCompareView();
    if (current) focusBuild();
    else ui.input.focus();
  }
});

loadTreeData();
renderLibrary();
const initialPair = parseCompareHash(location.hash);
const initial = codeFromHash();
if (initialPair) {
  showCompare(initialPair[0], initialPair[1], { fromHash: true });
} else if (initial) {
  ui.input.value = initial;
  showBuild(initial, { fromHash: true });
}
// Open My builds on a bare visit; keep it folded when a link brings a build or a comparison.
ui.library.open = !initialPair && !initial;
setView(initialPair || initial ? 'viewer' : viewFromUrl());
