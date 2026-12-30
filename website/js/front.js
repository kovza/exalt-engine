// The front page only. The build viewer used to be the front page, so links people already shared
// (/#build=..., /#compare=..., /?view=builds) still arrive here: send them on to the viewer.

function forwardOldLink() {
  const { search, hash } = window.location;
  const isBuild = hash.startsWith('#build=') || hash.startsWith('#compare=');
  if (isBuild || new URLSearchParams(search).get('view') === 'builds') {
    window.location.replace(`viewer.html${search}${hash}`);
  }
}

forwardOldLink();
window.addEventListener('hashchange', forwardOldLink); // an old link pasted into a tab that shows this page
