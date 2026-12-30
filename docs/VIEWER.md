# The viewer

`viewer/` is a static page: paste a PoB code (or open `…/#build=<code>`) to see the class, headline
stats, gems and links, gear, and the passive tree with allocated nodes. Decoding happens in the
browser; there is no backend.

- **My Saved Builds:** save builds in your browser (up to 50), then open, rename or delete them
  from the "My Saved Builds" tab (`index.html?view=builds`), which is grayed out until a build is
  saved. They stay in this browser only.
- **Build view:** the headline stat, stat tiles and resistances, passive and ascendancy point
  counts, and one notes panel: the engine's notes on the build under "Important notes", then the
  notes saved in the code (without the engine's "Generated with" line and an empty "Why" heading).
  A code with only its own notes shows them under "Notes". The page ends with one "About and
  disclaimer" box, closed by a link to the site, exaltengine.com.
- **Compare:** tick two saved builds, or use "Compare with…" and paste a second code, to see the
  headline stats side by side with the differences, supports, keystones and notables only one build
  has, and gear slot by slot. `…/#compare=<codeA>,<codeB>` opens a comparison directly.
- **Share image:** "Share image" downloads a 1200×630 PNG card of the build (stats, skill and
  supports, keystones, a passive tree thumbnail, and Exalt Engine's logo and exaltengine.com in its
  footer); "Copy image" puts it on the clipboard where the browser allows it.
- **Start a build** (`start.html`): pick a class and ascendancy, or the **Surprise me** card in the
  class row to leave the class, ascendancy and skill to the AI for an unusual build; the kind of
  build (open, off-meta, improve a popular build, or improve a specific build: paste your PoB code
  or describe it), optionally a skill and a note (Hardcore, budget gear, no minions...), and copy a
  ready-made prompt for any AI app with Exalt Engine connected.
- **Portraits:** the class and ascendancy pictures are Path of Exile art, © Grinding Gear Games,
  and are never in this repository or a release. The engine downloads them from Path of Building's
  GitHub at the pinned PoB commit, quietly in the background when it starts: nothing waits for them,
  `exalt-engine setup` included. From Path of Building 0.27.0 they come as one file of about 49 MB
  (class and ascendancy art only, no item or skill art; before that, ten sheets of about 4.6 MB in
  all). The engine checks the file against the fingerprint in `src/exalt_engine/data/portrait_art.json`,
  keeps two pictures per class and ascendancy (about 0.4 MB in all) in the data folder and throws
  the file away: the whole portrait for the viewer's build header and the share image, and a
  head-and-shoulders close-up for the small round pictures (the Start page and the build card).
  A broken connection is tried again from where it stopped, and only one running engine downloads.
  With two releases on one computer, the older one uses the newer one's pictures, and pictures only one
  of them has are kept.
  Where each close-up sits is a hand-picked face point, and for a few a tighter zoom, in
  `src/exalt_engine/data/portrait_faces.json`. Later releases download again only when one of these
  portraits or a face point changed, and the pictures already there stay until the new ones are
  ready. The local viewer gets them from its server; offline, before the first download, with
  `EXALT_PORTRAITS=off`, and on the public site, the class initials are shown.
  `scripts/export_portraits.py` (run by `scripts/export_data.sh`) records the positions and
  fingerprints, not the art.
- **Skill icons:** each skill gem's icon is Path of Exile art, © Grinding Gear Games, and is never in
  this repository or a release either. `exalt-engine setup` (or the engine, quietly in the
  background) downloads Path of Building's gem icon sheet (one file, about 2 MB) from its GitHub at
  the pinned PoB commit, checks it against the fingerprint in `src/exalt_engine/data/gem_icon_art.json`,
  keeps one small picture per icon (about 1.3 MB in all) in the data folder and throws the sheet
  away. The viewer shows them in the skills list, the compare view and the share image, and the build
  card shows the main skill's. On the Start page, the main skill box suggests matching skills with
  their icons as you type (any skill can still be typed). Support gems have no icons in Path of
  Building: their dots are coloured by the gem's attribute (red strength, green dexterity, blue
  intelligence), on the public site too. Offline, before the download, with `EXALT_ICONS=off`, and
  on the public site, the skills have their plain dots and the Start page a plain box.
  `scripts/export_gem_icons.py` (run by `scripts/export_data.sh`) records which icon each skill uses
  and the sheet's fingerprint, not the art.
- **Fonts and icons:** the Exo 2, Recursive and Source Code Pro fonts and the Material Symbols
  icons are bundled in `viewer/fonts/` and `viewer/img/icons/` (licenses next to them), so the
  pages load nothing from other sites.

- Local: the MCP server serves it at <http://127.0.0.1:47615/> while it runs, or run
  `python3 -m http.server` in the repo root and open <http://localhost:8000/viewer/>.
- GitHub Pages: the workflow in `.github/workflows/pages.yml` publishes the public site (enable
  Pages → "GitHub Actions" in the repository settings). `scripts/build_site.py _site` builds it:
  `viewer/` without its tests, plus the pages in `website/` (About, How to set up, Privacy, Terms),
  header links to About, How to set up ("Get started") and GitHub, a "Not set up yet?" line on New
  Build, and footer links to GitHub, Privacy and Terms. Only the public site has those pages and
  links; the local viewer and release wheels don't. It is served at exaltengine.com.
  The site's front page is the About page, and the viewer is `viewer.html`: links from when the viewer
  was the front page (`/#build=...`, `/#compare=...`, `/?view=builds`) are sent on by
  `website/js/front.js`. Every page also gets the tags that give a shared link its title, description
  and picture (`website/img/share-banner.jpg`), and an icon large enough for Google's results.
  The About page shows the README's diagram, `docs/img/how-it-works.svg`; narrow screens get
  `website/img/how-it-works-phone.svg`, the same words from top to bottom. Change both together.
