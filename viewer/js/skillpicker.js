// The Start page's main skill box: as you type, up to 8 matching skills drop down under it, each with its
// icon, and a known skill's icon shows beside the box. Free text still works: any skill can be typed.
//
// The names and icons come from data/icons.json (icons.js), which only the local viewer's server fills, with
// the icons Exalt Engine made on this computer. On the public site, with icons switched off (EXALT_ICONS=off)
// or not downloaded yet, it has no names, and the box stays a plain text box: nothing here is attached.
//
// ARIA 1.2 combobox: the input is the combobox, the list a listbox of options; the active option is given by
// aria-activedescendant, so focus stays in the box. Down and Up move, Enter picks, Escape closes.

import { gemMarker } from './icons.js';

export const MAX_SUGGESTIONS = 8;

const fold = (text) => String(text || '').replace(/\s+/g, ' ').trim().toLowerCase();

/**
 * The skills matching what was typed, as { name, url }: names that start with it first, then names
 * containing it, each alphabetically; none for an empty query.
 */
export function matchSkills(query, manifest, limit = MAX_SUGGESTIONS) {
  const q = fold(query);
  if (!q || !manifest || !manifest.labels || !manifest.labels.size) return [];
  const starts = [];
  const contains = [];
  for (const [key, name] of manifest.labels) {
    if (key.startsWith(q)) starts.push(name);
    else if (key.includes(q)) contains.push(name);
  }
  const byName = (a, b) => a.localeCompare(b, 'en');
  return [...starts.sort(byName), ...contains.sort(byName)]
    .slice(0, limit)
    .map((name) => ({ name, url: manifest.names.get(fold(name)) }));
}

/** The skill named exactly what was typed (any case and spacing), or null. */
export function knownSkill(text, manifest) {
  const key = fold(text);
  return key && manifest && manifest.labels && manifest.labels.has(key) ? manifest.labels.get(key) : null;
}

/**
 * Turn the skill input into the suggestion box. Does nothing (returns null) when the manifest has no
 * skill names. Returns { sync, close }: call sync() after changing the input's value from code.
 * The input's wrapper (its parent) holds the icon beside it and the list under it.
 * A pick sets the value and fires the input's "input" event, as typing does.
 */
export function attachSkillPicker(input, manifest) {
  if (!input || !manifest || !manifest.labels || !manifest.labels.size) return null;
  const box = input.parentElement;
  if (box.querySelector('.skill-suggestions')) return null; // attached already
  const doc = input.ownerDocument;
  const listId = `${input.id || 'skill'}-suggestions`;
  const list = doc.createElement('ul');
  list.id = listId;
  list.className = 'skill-suggestions';
  list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', 'Skills');
  list.hidden = true;
  list.addEventListener('mousedown', (e) => e.preventDefault()); // a press on the list keeps the focus in the box
  const slot = doc.createElement('span');
  slot.className = 'skill-box-icon';
  box.classList.add('skill-box-ready');
  box.prepend(slot);
  box.append(list);
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'false');
  input.setAttribute('aria-controls', listId);

  let matches = [];
  let active = -1;
  let shownIcon = null;
  let picking = false;

  function changed() {
    // the page shows the art credit while an icon is on it
    input.dispatchEvent(new CustomEvent('iconchange', { bubbles: true }));
  }

  function showIcon() {
    const name = knownSkill(input.value, manifest);
    if (name === shownIcon) return;
    shownIcon = name;
    slot.replaceChildren();
    if (name) slot.append(gemMarker({ name }, { size: 28, fallback: false, manifest }));
    changed();
  }

  function setActive(i) {
    active = i;
    list.querySelectorAll('[role="option"]').forEach((li, n) => li.setAttribute('aria-selected', String(n === i)));
    if (i >= 0) {
      const li = list.children[i];
      input.setAttribute('aria-activedescendant', li.id);
      li.scrollIntoView({ block: 'nearest' });
    } else {
      input.removeAttribute('aria-activedescendant');
    }
  }

  function close() {
    if (list.hidden) return;
    list.hidden = true;
    list.replaceChildren();
    matches = [];
    setActive(-1);
    input.setAttribute('aria-expanded', 'false');
    changed();
  }

  function open() {
    matches = matchSkills(input.value, manifest);
    // nothing to suggest, or only what is already typed
    if (!matches.length || (matches.length === 1 && fold(matches[0].name) === fold(input.value))) {
      close();
      return;
    }
    list.replaceChildren(...matches.map((m, i) => {
      const li = doc.createElement('li');
      li.id = `${listId}-${i}`;
      li.className = 'skill-suggestion';
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', 'false');
      const name = doc.createElement('span');
      name.className = 'skill-suggestion-name';
      name.textContent = m.name;
      li.append(gemMarker({ name: m.name }, { size: 24, fallback: false, manifest }), name);
      li.addEventListener('mouseenter', () => setActive(i)); // one highlight, for the mouse and the keys
      li.addEventListener('click', () => pick(i));
      return li;
    }));
    active = -1;
    input.removeAttribute('aria-activedescendant');
    list.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    changed(); // the icons it replaced are gone
  }

  function pick(i) {
    const m = matches[i];
    if (!m) return;
    input.value = m.name;
    close();
    showIcon();
    picking = true; // the page hears it as typing; the list stays closed
    try {
      input.dispatchEvent(new Event('input', { bubbles: true }));
    } finally {
      picking = false;
    }
  }

  input.addEventListener('input', () => {
    showIcon();
    if (!picking) open();
  });
  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return; // an input method's own keys (Enter ends its composition)
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (list.hidden) open();
      if (list.hidden) return;
      e.preventDefault();
      const n = matches.length;
      setActive(e.key === 'ArrowDown' ? (active + 1) % n : (active <= 0 ? n - 1 : active - 1));
    } else if (e.key === 'Enter') {
      if (!list.hidden && active >= 0) {
        e.preventDefault();
        pick(active);
      } else {
        close(); // the typed text stands
      }
    } else if (e.key === 'Escape') {
      if (!list.hidden) {
        e.preventDefault();
        close();
      }
    }
  });
  input.addEventListener('blur', close);

  showIcon();
  return {
    sync() {
      close();
      showIcon();
    },
    close,
  };
}
