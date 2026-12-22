"""The viewer's fonts, icons and logo are bundled, licensed and loaded from the viewer itself."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIEWER = ROOT / "viewer"
CSS = VIEWER / "css" / "viewer.css"


def _css_urls(text: str) -> list[str]:
    return [u.strip("'\"") for u in re.findall(r"url\(([^)]+)\)", text)]


def test_every_css_url_is_a_file_in_the_viewer():
    # the CSP is default-src 'self': nothing may come from another site
    urls = _css_urls(CSS.read_text(encoding="utf-8"))
    assert urls
    for url in urls:
        assert not re.match(r"^[a-z]+:|^//|^/", url), url
        assert (CSS.parent / url).resolve().is_file(), url


def test_each_bundled_font_is_used_and_has_its_license():
    css = CSS.read_text(encoding="utf-8")
    fonts = {
        "exo2.woff2": ("Exo 2", "OFL-Exo2.txt"),
        "recursive.woff2": ("Recursive", "OFL-Recursive.txt"),
        "source-code-pro.woff2": ("Source Code Pro", "OFL-SourceCodePro.txt"),
    }
    assert {p.name for p in (VIEWER / "fonts").glob("*.woff2")} == set(fonts)
    for file, (family, license_file) in fonts.items():
        assert (VIEWER / "fonts" / file).read_bytes()[:4] == b"wOF2", file
        assert re.search(rf"font-family: ?['\"]{family}['\"];[^}}]*url\(['\"]?\.\./fonts/{file}", css), file
        assert "SIL Open Font License" in (VIEWER / "fonts" / license_file).read_text(encoding="utf-8")
    notice = (VIEWER / "NOTICE.txt").read_text(encoding="utf-8")
    assert all(f"fonts/{lic}" in notice for _, lic in fonts.values())


def test_icons_are_plain_svgs_under_their_license():
    icons = sorted((VIEWER / "img" / "icons").glob("*.svg"))
    assert icons
    css = CSS.read_text(encoding="utf-8")
    for icon in icons:
        svg = icon.read_text(encoding="utf-8")
        assert svg.lstrip().startswith("<svg") and "<script" not in svg and "href" not in svg, icon.name
        assert f"icons/{icon.name}" in css, f"{icon.name} is unused"
    assert "Apache License" in (VIEWER / "img" / "icons" / "LICENSE.txt").read_text(encoding="utf-8")
    assert "img/icons/LICENSE.txt" in (VIEWER / "NOTICE.txt").read_text(encoding="utf-8")


def test_pages_load_no_outside_fonts_or_styles():
    for page in VIEWER.glob("*.html"):
        html = page.read_text(encoding="utf-8")
        for ref in re.findall(r'<link [^>]*href="([^"]+)"', html):
            assert not re.match(r"^[a-z]+:|^//", ref), f"{page.name}: {ref}"
            assert (VIEWER / ref).is_file(), f"{page.name}: {ref}"
