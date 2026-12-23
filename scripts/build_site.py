#!/usr/bin/env python3
"""Build the public site (GitHub Pages) into a folder: the viewer plus the public-only pages.

    python3 scripts/build_site.py _site

The site is viewer/ (without its browser tests) plus the pages in website/ (About, How to set
up, Privacy, Terms). Only this copy gets those pages, the header links to About, How to set up ("Get
started") and GitHub, the "Not set up yet?" line on New Build, and the footer links to GitHub, Privacy
and Terms: viewer/ itself is what the MCP server serves on 127.0.0.1 and
what release wheels carry, and the local viewer leaves them out.

The site's data/icons.json has no skill icons (they are Grinding Gear Games' art, which only users'
own computers download), but it has the support gems' colours, from src/exalt_engine/data/supports.json.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIEWER = ROOT / "viewer"
WEBSITE = ROOT / "website"
SUPPORTS = ROOT / "src" / "exalt_engine" / "data" / "supports.json"
ICONS_JSON = "data/icons.json"

REPO = "https://github.com/kovza/exalt-engine"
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
    site_files = _files(website, set())
    clash = {rel for _, rel in viewer_files} & {rel for _, rel in site_files}
    if clash:
        raise SystemExit(f"build_site: website/ would overwrite viewer files: {sorted(map(str, clash))}")
    if out.exists():
        shutil.rmtree(out)
    written = []
    for src, rel in viewer_files + site_files:
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.parent == viewer and rel.name in PAGES_WITH_LINKS:
            html = src.read_text(encoding="utf-8")
            html = _add_once(html, "</nav>", NAV_LINKS, rel.name)
            html = _add_once(html, ADDRESS, FOOTER_LINKS, rel.name)
            if rel.name == START_PAGE:
                html = _add_once(html, START_TAGLINE, START_SETUP, rel.name)
            dest.write_text(html, encoding="utf-8", newline="\n")
        elif src.is_relative_to(viewer) and rel.as_posix() == ICONS_JSON:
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
