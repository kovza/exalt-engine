// The header's My Saved Builds tab, on every page that can read My builds (this browser's saved builds).

/**
 * Show how many builds are saved on the tab, and make it a link only when there is something to open:
 * with none saved it stays in the header, greyed out, and can't be clicked or reached with Tab.
 */
export function updateSavedTab(tab, count) {
  if (!tab) return;
  const n = Number.isInteger(count) && count > 0 ? count : 0;
  const badge = tab.querySelector('.app-tab-count');
  if (badge) {
    badge.textContent = n ? String(n) : '';
    badge.hidden = !n;
  }
  if (n) {
    tab.removeAttribute('aria-disabled');
    tab.removeAttribute('tabindex');
  } else {
    tab.setAttribute('aria-disabled', 'true');
    tab.setAttribute('tabindex', '-1');
  }
}
