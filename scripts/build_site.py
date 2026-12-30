#!/usr/bin/env python3
"""Build the public site (GitHub Pages) into a folder: the viewer plus the public-only pages.

    python3 scripts/build_site.py _site

The site is viewer/ (without its browser tests) plus the pages in website/ (About, How to set up,
Privacy, Terms) and the README's diagram, which About shows. Only this copy gets those pages, the
header links to About, How to set up ("Get started") and GitHub, the "Not set up yet?" line on New
Build, and the footer links to GitHub, Privacy and Terms: viewer/ itself is what the MCP server
serves on 127.0.0.1 and what release wheels carry, and the local viewer leaves them out.

The site's front page (index.html) is the About page, and the build viewer is viewer.html. Links to the
viewer from when it was the front page still work: website/js/front.js sends them on. Every page gets
the tags that give a shared link its title, description and picture.

The site's data/icons.json has no skill icons (they are Grinding Gear Games' art, which only users'
own computers download), but it has the support gems' colours, from src/exalt_engine/data/supports.json.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIEWER = ROOT / "viewer"
WEBSITE = ROOT / "website"
SUPPORTS = ROOT / "src" / "exalt_engine" / "data" / "supports.json"
ICONS_JSON = "data/icons.json"
# the README's diagram, shown on the About page too (narrow screens get website/img/how-it-works-phone.svg)
DIAGRAM = ROOT / "docs" / "img" / "how-it-works.svg"
SITE_DIAGRAM = "img/how-it-works.svg"

REPO = "https://github.com/kovza/exalt-engine"
SITE_URL = "https://exaltengine.com/"
# GitHub's own mark, drawn in the text's colour
GITHUB_MARK = (
    '<svg class="github-mark" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path fill="currentColor" d="'
    "M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.0"
    "1.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82."
    "72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-"
    ".08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2"
    ".2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54"
    ".73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"
    '"/></svg>'
)

# viewer pages that get the public header links, after their tabs (each has one <nav> in its header),
# and the footer links, before the site's address (each has one in its footer). website/'s pages have
# the same links written out
PAGES_WITH_LINKS = ("index.html", "start.html")
NAV_LINKS = ('  <span class="app-public">\n'
             '          <a href="about.html">About</a>\n'
             '          <a class="app-cta" href="setup.html">Get started</a>\n'
             f'          <a class="app-github" href="{REPO}" rel="noopener noreferrer" aria-label="Exalt Engine on GitHub"'
             f' title="GitHub">{GITHUB_MARK}</a>\n'
             '        </span>\n'
             '      </nav>')
ADDRESS = '<p class="site-address">'
FOOTER_LINKS = (f'<p class="site-links"><a class="github-link" href="{REPO}" rel="noopener noreferrer">{GITHUB_MARK} GitHub</a>'
                ' &middot; <a href="privacy.html">Privacy</a> &middot; <a href="terms.html">Terms</a></p>\n'
                f'      {ADDRESS}')
# New Build's prompt needs a connected AI app, so the site's copy says where to start
START_PAGE = "start.html"
START_TAGLINE = '<p class="tagline">Pick a class, copy the prompt, paste it into your AI chat.</p>'
START_SETUP = f'{START_TAGLINE}\n      <p class="start-setup">Not set up yet? <a href="setup.html">Get started</a></p>'

# On the site the viewer is viewer.html, because index.html is the About page with one script (FRONT_SCRIPT)
VIEWER_PAGE = "index.html"
SITE_VIEWER_PAGE = "viewer.html"
FRONT_SOURCE = "about.html"
FRONT_PAGE = "index.html"
FRONT_SCRIPT = "js/front.js"
VIEWER_LINK = f'href="{VIEWER_PAGE}'
BRAND_LINK = f'<a class="app-brand" {VIEWER_LINK}">'  # the logo: the front page, on every page
NO_SCRIPTS = "script-src 'none'"

# what a shared link shows on X, Reddit, Discord and the like
SHARE_IMAGE = "img/share-banner.jpg"
SHARE_IMAGE_SIZE = (1200, 630)
SHARE_IMAGE_ALT = "Exalt Engine: an open-source AI theorycrafter for Path of Exile 2"
# Google's results want an icon over 48x48 (the pages' own is 32x32), and take the site's name from this
# block on the front page. It is data, not code: the CSP lets it through
SITE_ICON = "img/favicon-192.png"
SITE_ICON_LINK = f'<link rel="icon" type="image/png" sizes="192x192" href="{SITE_ICON}">'
SITE_NAME_DATA = ('<script type="application/ld+json">{"@context": "https://schema.org", "@type": "WebSite", '
                  f'"name": "Exalt Engine", "alternateName": "exaltengine.com", "url": "{SITE_URL}"}}</script>')


def _files(base: Path, skip_dirs: set[str]) -> list[tuple[Path, Path]]:
    """(source, path relative to base) for each regular file, leaving out skip_dirs and dot-files."""
    out = []
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base)
        if rel.parts[0] in skip_dirs or any(p.startswith(".") for p in rel.parts):
            continue
        if path.is_file() and not path.is_symlink():
            out.append((path, rel))
    return out


def _add_once(html: str, marker: str, replacement: str, page: str) -> str:
    if html.count(marker) != 1:
        raise SystemExit(f"build_site: expected one {marker!r} in viewer/{page}, found {html.count(marker)}")
    return html.replace(marker, replacement)


def _viewer_links(html: str) -> str:
    """A viewer page's links to the viewer, by its name on the site. The logo's goes to the front page."""
    return html.replace(VIEWER_LINK, f'href="{SITE_VIEWER_PAGE}').replace(
        BRAND_LINK.replace(VIEWER_PAGE, SITE_VIEWER_PAGE), BRAND_LINK)


def _share_tags(html: str, page: str) -> str:
    """html with the site's larger icon and the link preview tags, from the page's own title and description."""
    title = re.findall(r"<title>([^<]+)</title>", html)
    description = re.findall(r'<meta name="description" content="([^"]+)">', html)
    if len(title) != 1 or len(description) != 1:
        raise SystemExit(f"build_site: {page} needs one title and one description")
    # the front page and About are the same page: its address is the site's own
    url = SITE_URL if page in (FRONT_PAGE, FRONT_SOURCE) else SITE_URL + page
    width, height = SHARE_IMAGE_SIZE
    text = [html_lib.escape(html_lib.unescape(t)) for t in (title[0], description[0], SHARE_IMAGE_ALT)]
    tags = [SITE_ICON_LINK, f'<link rel="canonical" href="{url}">']
    tags += [f'<meta property="og:{name}" content="{value}">' for name, value in (
        ("type", "website"), ("site_name", "Exalt Engine"), ("url", url), ("title", text[0]),
        ("description", text[1]), ("image", SITE_URL + SHARE_IMAGE), ("image:width", width),
        ("image:height", height), ("image:alt", text[2]))]
    tags.append('<meta name="twitter:card" content="summary_large_image">')  # X reads the og: tags for the rest
    return _add_once(html, "</head>", "".join(f"  {tag}\n" for tag in tags) + "</head>", page)


def _front_page(html: str) -> str:
    """The About page as the front page: the same, plus the script that sends old viewer links on and the
    site's name for search results."""
    html = _add_once(html, NO_SCRIPTS, "script-src 'self'", FRONT_SOURCE)
    return _add_once(html, "</head>", f'  <script src="{FRONT_SCRIPT}"></script>\n  {SITE_NAME_DATA}\n</head>', FRONT_SOURCE)


def support_colours(supports: Path = SUPPORTS) -> dict:
    """Each support gem's attribute by lowercase name and by skill id, as src/exalt_engine/icons.py
    support_colours gives it (this script runs without the package's dependencies, so it reads the file)."""
    rows = json.loads(supports.read_text(encoding="utf-8"))
    names, ids = {}, {}
    for row in rows:
        colour = row.get("color") if isinstance(row, dict) else None
        if colour not in ("str", "dex", "int"):
            continue
        if isinstance(row.get("name"), str) and row["name"].strip():
            names[" ".join(row["name"].split()).lower()] = colour
        if isinstance(row.get("skillId"), str) and row["skillId"]:
            ids[row["skillId"]] = colour
    return {"supports": dict(sorted(names.items())), "supportIds": dict(sorted(ids.items()))}


def build(out: Path, viewer: Path = VIEWER, website: Path = WEBSITE, supports: Path = SUPPORTS) -> list[str]:
    """Write the site to out (emptied first); returns the files written, relative to out."""
    target = out.resolve()
    # out is emptied first: never the checkout, a folder above it, or a source folder
    if any(target.is_relative_to(src.resolve()) for src in (viewer, website)) or ROOT.is_relative_to(target):
        raise SystemExit(f"build_site: refusing to write into {out}")
    viewer_files = _files(viewer, {"tests"})
    site_files = _files(website, set()) + [(DIAGRAM, Path(SITE_DIAGRAM))]
    clash = ({rel for _, rel in viewer_files} | {Path(SITE_VIEWER_PAGE)}) & {rel for _, rel in site_files}
    if clash:
        raise SystemExit(f"build_site: website/ would overwrite viewer files: {sorted(map(str, clash))}")
    if out.exists():
        shutil.rmtree(out)
    written = []

    def write_page(html: str, page: str) -> None:
        (out / page).write_text(_share_tags(html, page), encoding="utf-8", newline="\n")
        written.append(page)

    for src, rel in viewer_files + site_files:
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.parent == viewer and rel.name in PAGES_WITH_LINKS:
            html = src.read_text(encoding="utf-8")
            html = _viewer_links(html)
            html = _add_once(html, "</nav>", NAV_LINKS, rel.name)
            html = _add_once(html, ADDRESS, FOOTER_LINKS, rel.name)
            if rel.name == START_PAGE:
                html = _add_once(html, START_TAGLINE, START_SETUP, rel.name)
            write_page(html, SITE_VIEWER_PAGE if rel.name == VIEWER_PAGE else rel.name)
            continue
        if src.parent == website and rel.suffix == ".html":
            html = src.read_text(encoding="utf-8")
            write_page(html, rel.name)
            if rel.name == FRONT_SOURCE:
                write_page(_front_page(html), FRONT_PAGE)
            continue
        if src.is_relative_to(viewer) and rel.as_posix() == ICONS_JSON:
            # no icons (the public site never has the art), but the support colours
            manifest = json.loads(src.read_text(encoding="utf-8"))
            manifest.update(skills={}, names={}, **support_colours(supports))
            dest.write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        else:
            shutil.copyfile(src, dest)
        written.append(rel.as_posix())
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="folder to write the site to (emptied first)")
    args = parser.parse_args(argv)
    written = build(args.out)
    print(f"build_site: wrote {len(written)} files to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
