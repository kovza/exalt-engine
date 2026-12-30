"""The public site (GitHub Pages): viewer plus About, How to set up, Privacy and Terms, which the local viewer leaves out."""

import importlib.util
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_PAGES = ("about.html", "setup.html")  # in the header
LEGAL_PAGES = ("privacy.html", "terms.html")  # in the footer
SITE_ONLY = (*PUBLIC_PAGES, *LEGAL_PAGES)
VIEWER_PAGES = {"viewer.html": "index.html", "start.html": "start.html"}  # on the site: in viewer/
REPO = "https://github.com/kovza/exalt-engine"
DISCLAIMER = "Exalt Engine is unofficial and not affiliated with Grinding Gear Games."


@pytest.fixture(scope="module")
def build_site():
    spec = importlib.util.spec_from_file_location("build_site_under_test", ROOT / "scripts" / "build_site.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def site(build_site, tmp_path_factory):
    out = tmp_path_factory.mktemp("pages") / "_site"
    build_site.build(out)
    return out


class _Refs(HTMLParser):
    """Every href/src in a page, plus the nav's links and the page's plain text."""

    def __init__(self):
        super().__init__()
        self.refs, self.nav, self.text, self.imgs, self.scripts = [], [], [], [], []
        self._in_nav = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav":
            self._in_nav = True
        for key in ("href", "src"):
            if a.get(key):
                self.refs.append(a[key])
        if tag == "a" and self._in_nav:
            self.nav.append(a.get("href"))
        if tag == "img":
            self.imgs.append(a.get("src"))
        if tag == "script":
            self.scripts.append(a.get("src"))

    def handle_endtag(self, tag):
        if tag == "nav":
            self._in_nav = False

    def handle_data(self, data):
        self.text.append(data)


def _parse(path: Path) -> _Refs:
    parser = _Refs()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.text = " ".join(" ".join(parser.text).split())
    return parser


def test_site_has_the_viewer_and_the_public_pages_but_no_tests(site):
    files = {p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()}
    viewer = {{"index.html": "viewer.html"}.get(f, f) for f in (p.relative_to(ROOT / "viewer").as_posix() for p in (ROOT / "viewer").rglob("*")
              if p.is_file() and "tests" not in p.relative_to(ROOT / "viewer").parts)}
    assert viewer <= files
    assert {*SITE_ONLY, "css/site.css"} <= files
    assert not any(f.startswith("tests/") for f in files)


def test_viewer_pages_link_to_the_public_pages_only_on_the_site(site):
    for page, source in VIEWER_PAGES.items():
        built = _parse(site / page)
        assert {"about.html", "setup.html", REPO} <= set(built.nav), page
        local = _parse(ROOT / "viewer" / source)
        assert not {"about.html", "setup.html", REPO} & set(local.nav), page
        # the built page is the viewer's page plus the header and footer links, the larger icon and its own address, with the
        # viewer under its name on the site, nothing else. Only the logo goes to the front page
        renamed = {ref.replace("index.html", "viewer.html") for ref in local.refs}
        assert set(built.refs) - renamed == {*SITE_ONLY, REPO, "img/favicon-192.png", f"https://{SITE_ADDRESS}/{page}", "index.html"}
        assert built.refs.count("index.html") == 1
        assert '<a class="app-brand" href="index.html">' in (site / page).read_text(encoding="utf-8")


def test_the_local_viewer_and_wheels_have_no_public_pages():
    # viewer/ is what the MCP server serves on 127.0.0.1 and what hatch_build.py puts in wheels
    viewer = ROOT / "viewer"
    for page in SITE_ONLY:
        assert not (viewer / page).exists()
    for path in viewer.rglob("*.html"):
        if "tests" not in path.relative_to(viewer).parts:
            assert not set(_parse(path).refs) & set(SITE_ONLY), path
    assert "website" not in (ROOT / "hatch_build.py").read_text(encoding="utf-8")


def test_the_local_viewer_server_does_not_serve_the_public_pages(tmp_path):
    from exalt_engine import build_links

    viewer = build_links.LocalViewer(build_links.BuildStore(tmp_path / "builds"))
    try:
        base = viewer.base()
        if base is None:
            pytest.skip("no local port for the viewer here")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(base + "/", timeout=5) as r:
            index = r.read().decode("utf-8")
        assert r.status == 200 and 'href="start.html"' in index
        assert not any(page in index for page in SITE_ONLY)
        for page in (*SITE_ONLY, "css/site.css"):
            with pytest.raises(urllib.error.HTTPError) as err:
                opener.open(f"{base}/{page}", timeout=5)
            assert err.value.code == 404, page
    finally:
        viewer.close()


@pytest.mark.parametrize("page", SITE_ONLY)
def test_public_pages_say_unofficial_and_carry_no_outside_art_or_scripts(site, page):
    parsed = _parse(site / page)
    assert DISCLAIMER in parsed.text
    pictures = ["img/logo-96.jpg"] + (["img/logo-400.jpg", "img/how-it-works.svg"] if page == "about.html" else [])
    assert parsed.imgs == pictures and not parsed.scripts  # our logo and diagram only: no GGG art, no code
    html = (site / page).read_text(encoding="utf-8")
    assert re.search(r'http-equiv="Content-Security-Policy" content="[^"]*script-src \'none\'', html)
    assert not re.search(r"url\(", (site / "css" / "site.css").read_text(encoding="utf-8"))
    assert set(parsed.nav) == {"viewer.html", "start.html", "viewer.html?view=builds", "about.html", "setup.html", REPO}
    if page in PUBLIC_PAGES:
        assert html.count('aria-current="page"') == 1 and f'href="{page}" aria-current="page"' in html
    else:  # Privacy and Terms aren't in the header: no tab is the current one
        assert 'aria-current' not in html


@pytest.mark.parametrize("page", ("index.html", *VIEWER_PAGES, *SITE_ONLY))
def test_every_link_on_the_site_resolves(site, page):
    for ref in _parse(site / page).refs:
        if ref.startswith(("https://", "#")):
            continue
        assert not ref.startswith(("http:", "//", "/")), ref
        assert (site / ref.split("#")[0].split("?")[0]).is_file(), f"{page}: {ref}"


def test_the_front_page_is_about_plus_the_script_for_old_links(site):
    about = (site / "about.html").read_text(encoding="utf-8")
    front = (site / "index.html").read_text(encoding="utf-8")
    script = '  <script src="js/front.js"></script>\n'
    assert front.count(script) == 1 and "script-src 'self'" in front
    # and the site's name for search results, which is data
    data = re.findall(r'  <script type="application/ld\+json">(.+?)</script>\n', front)
    assert len(data) == 1 and front.count("<script") == 2
    named = json.loads(data[0])
    assert (named["@type"], named["name"], named["url"]) == ("WebSite", "Exalt Engine", f"https://{SITE_ADDRESS}/")
    front = front.replace(f'  <script type="application/ld+json">{data[0]}</script>\n', "")
    assert front.replace(script, "").replace("script-src 'self'", "script-src 'none'") == about
    assert (site / "js" / "front.js").is_file() and not (ROOT / "viewer" / "js" / "front.js").exists()
    assert 'id="code-input"' in (site / "viewer.html").read_text(encoding="utf-8")


class _Metas(HTMLParser):
    def __init__(self):
        super().__init__()
        self.metas, self.canonical = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("property") or a.get("name")):
            self.metas.append((a.get("property") or a["name"], a["content"]))
        if tag == "link" and a.get("rel") == "canonical":
            self.canonical.append(a["href"])


@pytest.mark.parametrize("page", ("index.html", *VIEWER_PAGES, *SITE_ONLY))
def test_a_shared_link_shows_a_title_a_description_and_the_banner(site, page):
    html = (site / page).read_text(encoding="utf-8")
    parser = _Metas()
    parser.feed(html)
    metas = dict(parser.metas)
    assert len(metas) == len(parser.metas)  # each tag once
    assert metas["og:title"] == re.search(r"<title>([^<]+)</title>", html)[1]
    assert metas["og:description"] == metas["description"]
    # About is the front page, so both name the site's own address
    url = f"https://{SITE_ADDRESS}/" + ("" if page in ("index.html", "about.html") else page)
    assert metas["og:url"] == url and parser.canonical == [url]
    assert metas["twitter:card"] == "summary_large_image"
    base = f"https://{SITE_ADDRESS}/"  # these sites only take a whole address
    assert metas["og:image"].startswith(base)
    data = (site / metas["og:image"][len(base):]).read_bytes()
    assert data[:3] == b"\xff\xd8\xff" and len(data) < 300_000
    size = re.search(rb"\xff[\xc0\xc2]\x00\x11\x08(..)(..)", data, re.S)  # the JPEG's height, then width
    assert [int.from_bytes(size[i], "big") for i in (2, 1)] == [int(metas["og:image:width"]), int(metas["og:image:height"])]


@pytest.mark.parametrize("page", ("index.html", *VIEWER_PAGES, *SITE_ONLY))
def test_every_site_page_has_an_icon_big_enough_for_search_results(site, page):
    # Google asks for a square icon over 48x48 and showed a grey globe with only the 32x32 one
    html = (site / page).read_text(encoding="utf-8")
    assert html.count('<link rel="icon" type="image/png" sizes="192x192" href="img/favicon-192.png">') == 1
    data = (site / "img" / "favicon-192.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) < 100_000
    assert [int.from_bytes(data[i:i + 4], "big") for i in (16, 20)] == [192, 192]


def test_the_local_viewer_has_no_link_previews():
    for page in VIEWER_PAGES.values():
        assert "og:" not in (ROOT / "viewer" / page).read_text(encoding="utf-8")


def _app_headings(text, start, end):
    # the per-app headings between two section titles, markdown (### ...) or HTML (<h3>...</h3>)
    part = text[text.index(start):text.index(end)]
    return re.findall(r"^### (.+)$", part, re.M) or re.findall(r"<h3[^>]*>([^<]+)</h3>", part)


def _readme_sections(readme):
    # each app's text in the README's Install section, by its ### heading; quote marks and line breaks dropped
    part = readme[readme.index("## Install\n"):readme.index("### Installing uv\n")]
    part = re.sub(r"^> ?", "", part, flags=re.M)
    return {s.split("\n", 1)[0]: " ".join(s.split()) for s in re.split(r"^### ", part, flags=re.M)[1:]}


def test_setup_page_lists_the_same_apps_as_the_readme(site):
    # one heading per app, in the same order on both. The README (22 December 2026 layout) gives each
    # app a recommended Method 1, the others folded under it; the page (29 December 2026) does the same, with
    # each app folded too. The setup command says to skip it, so nobody runs it after their app's own way
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    html = (site / "setup.html").read_text(encoding="utf-8")
    apps = _app_headings(readme, "## Install\n", "### Installing uv\n")
    assert apps[:3] == ["Claude Desktop", "ChatGPT Desktop & Codex", "Claude Code"] and len(apps) == 5
    # the page uses the README's app headings (22 December 2026); its own words are "&amp;" escaped
    assert [h.replace("&amp;", "&") for h in _app_headings(html, 'id="apps-title"', 'id="uv-title"')] == apps
    sections = _readme_sections(readme)
    for app in apps[:4]:
        text = sections[app]
        assert "#### Method 1 — " in text and "(recommended)" in text.split("#### Method 1 — ", 1)[1].split("\n", 1)[0], app
        assert text.index("Method 1 — ") < text.index("Method 2 — "), app
        assert text.count("<details>") == text.count("</details>") == text.count("Method ") - 1, app  # extras folded
    page_apps = html[html.index('id="apps-title"'):html.index('id="uv-title"')].split('<details class="panel setup-app">')[1:]
    assert len(page_apps) == 5 and all("<h3>" in s.split("</summary>")[0] for s in page_apps)
    for app, part in zip(apps[:4], page_apps):
        methods = re.findall(r"<h4>Method (\d): ([^<]+?) *<", part)
        assert [int(n) for n, _ in methods] == list(range(1, len(methods) + 1)) and len(methods) >= 2, app
        # Method 1 is the recommended one and in the open, the others are folded under it
        assert part.count("setup-best") == 1 and part.index("Method 1: ") < part.index("setup-best") < part.index("Method 2: "), app
        assert part.count('<details class="setup-more">') == part.count('<summary><h4>Method ') == len(methods) - 1, app
        # the README's methods, by name and in its order (the page may have more after them)
        named = re.findall(r"Method \d — ([^(<#]+?)(?: \(recommended\)|</b>)", sections[app])
        assert named and [name for _, name in methods][:len(named)] == named, app
    assert "Method " not in page_apps[4]
    flat = " ".join(re.sub(r"^> ?", "", readme, flags=re.M).split())
    assert "use only **one installation method** to avoid duplicate tools" in flat
    assert "quit it fully, not just close the window" in flat
    assert "Skip this if your app is already set up using one of the methods above." in flat
    assert "If you use the Claude Code plugin, install the plugin first, and setup will leave Claude Code alone" in flat
    page = " ".join(_parse(site / "setup.html").text.split())
    assert "Skip it if your app is already set up another way." in page
    assert "If you use the Claude Code plugin, install the plugin first" in page
    assert "your app may list every tool twice" in page
    assert "three steps" not in readme.lower() and "three steps" not in html.lower()
    # ChatGPT on the web: both say so at the top of the ChatGPT section, where its players look, in the same
    # words. "not supported" comes late in the note: first, it made the whole section look unsupported
    chatgpt = sections["ChatGPT Desktop & Codex"]
    page_chatgpt = page[page.index("ChatGPT Desktop & Codex"):]
    note = ("ChatGPT on the web or on phones can only use servers on the internet, and Exalt Engine runs on your "
            "computer, so those versions are not supported. Use the ChatGPT desktop app instead.")
    assert page_chatgpt.startswith(f"ChatGPT Desktop & Codex Add our plugin in the app. {note}")
    assert page.lower().count("not supported") == 1
    assert chatgpt.startswith(f"ChatGPT Desktop & Codex {note}")
    assert all("not supported" not in sections[a].lower() for a in apps if a != "ChatGPT Desktop & Codex")
    # The ChatGPT desktop app and Codex (22 December 2026): the ChatGPT app's own marketplace button first
    # (no terminal), then its Add MCP server form, then the codex command's marketplace. The README stops
    # there; the setup page adds codex mcp add and the settings file by hand. Both routes in the app passed
    # on a Mac and on Windows that day; uv comes first, since every way runs uvx
    marketplace, form, cli = "Add a marketplace", "Add MCP server", "codex plugin marketplace add kovza/exalt-engine --ref release"
    page_codex = html[html.index("ChatGPT Desktop &amp; Codex</h3>"):]
    page_codex = " ".join(page_codex[:page_codex.index("Claude Code</h3>")].split())
    for name, codex in (("README", chatgpt), ("page", page_codex)):
        first = "Method 1 — " if name == "README" else "Method 1: "
        assert codex.index("Install uv") < codex.index(first) < codex.index(marketplace) < codex.index(form) < codex.index(cli), name
        assert "kovza/exalt-engine" in codex and "release" in codex and "Personal" in codex, name
        assert "STDIO" in codex and "uvx" in codex and "Arguments" in codex and "exalt-engine@latest" in codex, name
        assert "uvx exalt-engine@latest --version" in codex, name  # the form has no time limit: download first
        assert "60 seconds" in codex and "10 seconds" not in codex and "not tested" not in codex, name
        assert "tested in the ChatGPT app on Mac and Windows" in codex.replace("Tested", "tested"), name
    assert chatgpt.count("Method ") == 3 and "codex mcp add" not in chatgpt and "setup.html#chatgpt-title" in chatgpt
    assert "does not support plugins" in chatgpt
    assert page_codex.count("<h4>Method ") == 5 and page_codex.index(cli) < page_codex.index("codex mcp add exalt-engine -- uvx exalt-engine@latest")
    assert page_codex.count("startup_timeout_sec = 60") == 2 and 'args = ["exalt-engine@latest"]' in page_codex
    assert "60 seconds to start" in page_codex and "it takes no plugins" in page_codex
    assert 'id="chatgpt-title"' in html


def test_claude_desktop_installs_the_mcpb_from_its_extensions_settings(site):
    # The flow tested on Windows (22 December 2026): Settings > Desktop app > Extensions, then drop the file
    # or Advanced settings > Install Extension. The README tries a double-click first and falls back to that;
    # the page says a double-click may not open Claude Desktop on Windows
    readme = _readme_sections((ROOT / "README.md").read_text(encoding="utf-8"))["Claude Desktop"]
    page = " ".join(_parse(site / "setup.html").text.split())
    page = page[page.index("Claude Desktop Install a file."):page.index("ChatGPT Desktop & Codex Add our plugin")]
    steps = ["exalt-engine.mcpb", "Settings", "Desktop app", "Extensions", "Advanced settings", "Install Extension", "Install"]
    for name, desktop in (("README", readme), ("page", page)):
        at = 0
        for step in steps:
            at = desktop.index(step, at) + len(step)  # each step after the one before it
    assert readme.index("Double-click the downloaded file") < readme.index("If double-clicking the file doesn't prompt you")
    assert readme.index("If double-clicking") < readme.index("**Settings → Desktop app → Extensions**")
    assert "Drag the downloaded file into the installation area" in readme and "No uv required." in readme
    assert "**To update:** Turn Exalt Engine off and back on under Settings → Desktop app → Extensions." in readme
    assert "Drag .MCPB or .DXT files here to install" in page and "may not open Claude Desktop on Windows" in page
    for name, desktop in (("README", readme), ("page", page)):  # a double-click first, the Extensions page if not
        assert desktop.lower().index("double-click") < desktop.index("Desktop app"), name
    # Claude Desktop's own marketplace takes no #release, so it follows main: the page alone has it, last,
    # with a plain warning (22 December 2026)
    assert "Add marketplace" not in readme and "Explore" not in readme
    last = page.rindex("Method ")
    assert page[last:].startswith("Method 3: Plugin marketplace (last resort)")
    assert page.index("Explore", last) < page.index("Add marketplace", last) < page.index("Sync", last)
    assert "kovza/exalt-engine#release" not in page and "Use this only if the extension file won't install" in page
    assert "fail to start for up to a day" in page and "branch" not in page and "PyPI" not in page


def test_readme_updates_say_the_extension_and_plugins_update_their_own_way():
    # The README's table (22 December 2026): the extension isn't a plugin, so the line above it names both
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    updates = " ".join(readme[readme.index("### Updates\n"):readme.index("## Example prompts\n")].split())
    assert "Plugins and the Claude Desktop extension are the exception" in updates
    assert "| Claude Desktop | Turn the extension off and back on in Settings → Desktop app → Extensions |" in updates
    assert "| Claude Code | `/plugin` |" in updates and "`codex plugin marketplace upgrade`" in updates


def test_setup_page_in_page_links_have_targets(site):
    html = (site / "setup.html").read_text(encoding="utf-8")
    targets = re.findall(r'href="#([^"]+)"', html)
    assert {"uv-title", "setup-title"} <= set(targets)
    for target in targets:
        assert f'id="{target}"' in html, target
    # inside the fold-out, not on it: that is what makes the browser open it for a link
    for target in ("chatgpt-title", "setup-title"):
        assert f'<div class="setup-body" id="{target}">' in html, target


def test_setup_page_matches_the_readme_commands(site):
    # the commands players copy must be the ones the README documents
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    html = (site / "setup.html").read_text(encoding="utf-8")
    commands = re.findall(r'<code(?: class="path")?>([^<]+)</code>', html)
    assert "uvx exalt-engine setup" in commands
    # the page alone has Codex's last two ways (the README shows three); the README links to them
    page_only = {"codex mcp add exalt-engine -- uvx exalt-engine@latest", "[mcp_servers.exalt-engine]",
                 'command = "uvx"', 'args = ["exalt-engine@latest"]', "startup_timeout_sec = 60",
                 "~/.codex/config.toml", "%USERPROFILE%\\.codex\\config.toml"}
    assert page_only <= {line for c in commands for line in c.replace("&quot;", '"').splitlines()}
    for command in commands:
        for line in command.replace("&quot;", '"').splitlines():  # a block's lines are indented in a README list
            assert line in readme or line in page_only, line


def test_build_refuses_clashes_and_unsafe_output(build_site, tmp_path, monkeypatch):
    # a stand-in checkout inside tmp_path, so a broken guard could only ever empty temporary folders
    checkout = tmp_path / "checkout"
    viewer = checkout / "viewer"
    website = checkout / "website"
    for folder in (viewer, website):
        folder.mkdir(parents=True)
    monkeypatch.setattr(build_site, "ROOT", checkout)
    for page in build_site.PAGES_WITH_LINKS:
        (viewer / page).write_text("<html><head></head><body><nav></nav></body></html>")
    (website / "index.html").write_text("clash")
    with pytest.raises(SystemExit, match="overwrite"):
        build_site.build(tmp_path / "out", viewer, website)
    (website / "index.html").unlink()
    (website / "viewer.html").write_text("clash")  # the viewer's name on the site
    with pytest.raises(SystemExit, match="overwrite"):
        build_site.build(tmp_path / "out", viewer, website)
    (website / "viewer.html").unlink()
    for bad in (viewer, viewer / "out", website, checkout, tmp_path):
        with pytest.raises(SystemExit, match="refusing"):
            build_site.build(bad, viewer, website)
    assert (viewer / "index.html").is_file()
    (viewer / "start.html").write_text("<html><head></head><body><nav></nav><nav></nav></body></html>")
    with pytest.raises(SystemExit, match="expected one"):
        build_site.build(tmp_path / "out", viewer, website)


def test_setup_page_says_claude_desktop_is_easiest_with_the_extension(site):
    # The extension is Claude Desktop's easy route, but Desktop also runs the servers in its settings file
    # (docs/AI-APPS.md). setup never adds an entry there, and takes ours out only while the extension is on
    # (the engine's setup_clients), so the page mustn't say setup always removes it or that Desktop ignores it
    text = " ".join(_parse(site / "setup.html").text.split())
    html = (site / "setup.html").read_text(encoding="utf-8")
    assert "Method 1: Desktop extension Recommended" in text and "Install a file. No uv needed." in text
    assert "checks whether the extension is installed and gives you the download link if it isn't" in text
    assert "Claude Desktop can also run Exalt Engine from its settings file. Install uv , then" in text
    assert "docs/AI-APPS.md#claude-desktop" in html
    assert "If that file already has Exalt Engine in it while the extension is on, setup takes that entry out" in text
    assert "The command above also takes Exalt Engine out of Claude Desktop's settings file, if it's there" in text
    for gone in ("ignores the settings file", "ignores its settings file", "only checks for the extension",
                 "runs Exalt Engine as a desktop extension", "takes out the entry an earlier version"):
        assert gone not in text
    assert "Turn Exalt Engine off and on in Settings > Desktop app > Extensions, or quit Claude Desktop fully" in text
    assert "uninstall the extension in Settings > Desktop app > Extensions" in text
    assert "Settings > Extensions" not in text and "quit your AI app fully (not just close the window)" in text
    assert "releases/latest/download/exalt-engine.mcpb" in html


class _Header(HTMLParser):
    """The app header's tabs: (href, class, text) for each link in .app-tabs."""

    def __init__(self):
        super().__init__()
        self.tabs, self.brand, self._tab = [], [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and "app-tab" in (a.get("class") or "").split():
            self._tab = [a.get("href"), a.get("class"), ""]
        if tag == "img" and a.get("class") == "app-logo":
            self.brand.append(a.get("src"))

    def handle_endtag(self, tag):
        if tag == "a" and self._tab:
            self.tabs.append((self._tab[0], self._tab[1], " ".join(self._tab[2].split())))
            self._tab = None

    def handle_data(self, data):
        if self._tab:
            self._tab[2] += data


def _header(path: Path) -> _Header:
    parser = _Header()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


@pytest.mark.parametrize("page", SITE_ONLY)
def test_public_pages_share_the_viewer_header_and_fonts(site, page):
    viewer = _header(site / "start.html")
    public = _header(site / page)
    assert [t[2] for t in viewer.tabs] == ["New Build", "Build Viewer", "My Saved Builds"]
    assert public.tabs == viewer.tabs and public.brand == viewer.brand == ["img/logo-96.jpg"]
    refs = _parse(site / page).refs
    assert refs.index("css/viewer.css") < refs.index("css/site.css")  # the viewer's fonts and header, then prose
    assert "img/favicon-32.png" in refs


def test_setup_page_uses_the_apps_current_names(site):
    # Cursor is now Grok Build and Windsurf is now Devin Desktop (docs/AI-APPS.md); the old names only
    # appear next to the new ones, so players find the app they have
    text = " ".join(_parse(site / "setup.html").text.split())
    assert "Cursor (now Grok Build)" in text
    assert "Devin Desktop (formerly Windsurf)" in text
    assert text.count("Windsurf") == text.count("Devin Desktop (formerly Windsurf)")
    assert "docs/AI-APPS.md" in (site / "setup.html").read_text(encoding="utf-8")


SITE_ADDRESS = "exaltengine.com"


@pytest.mark.parametrize("page", ("index.html", *VIEWER_PAGES, *SITE_ONLY))
def test_every_footer_ends_with_a_link_to_the_sites_address(site, page):
    html = (site / page).read_text(encoding="utf-8")
    footer = html[html.index('<footer class="site-footer">') :]
    # the last thing in the disclaimer box: the live site (GitHub Pages, with HTTPS), and the page's only link to it
    link = f'<a href="https://{SITE_ADDRESS}/">{SITE_ADDRESS}</a>'
    assert re.search(rf'<p class="site-address">{re.escape(link)}</p>\s*</div>\s*</footer>', footer)
    body = html[html.index("<body>"):]  # the head names the page's own address for link previews
    assert len(re.findall(r"https?://(www\.)?exaltengine\.com", body)) == 1


def test_the_share_image_names_the_same_address():
    js = (ROOT / "viewer" / "js" / "sharecard.js").read_text(encoding="utf-8")
    assert f"export const SITE_ADDRESS = '{SITE_ADDRESS}';" in js


@pytest.mark.parametrize("page", ("index.html", *VIEWER_PAGES, *SITE_ONLY))
def test_every_site_page_has_the_same_public_links(build_site, site, page):
    # build_site.py adds them to the viewer's pages; website/'s pages have them written out
    html = (site / page).read_text(encoding="utf-8")
    header = html[html.index('<nav class="app-tabs"') : html.index("</nav>") + len("</nav>")]
    assert header.replace(' aria-current="page"', "").endswith(build_site.NAV_LINKS.lstrip())
    assert header.count(">Get started</a>") == 1 and "How to set up" not in header
    # GitHub, Privacy and Terms, just before the site's address
    assert html.count(build_site.FOOTER_LINKS) == 1 and html.count('class="site-links"') == 1
    assert f'href="{REPO}"' in build_site.NAV_LINKS and f'href="{REPO}"' in build_site.FOOTER_LINKS


def test_new_build_says_where_to_start_only_on_the_site(site):
    line = '<p class="start-setup">Not set up yet? <a href="setup.html">Get started</a></p>'
    assert (site / "start.html").read_text(encoding="utf-8").count(line) == 1
    assert "Not set up yet?" not in (ROOT / "viewer" / "start.html").read_text(encoding="utf-8")


def test_about_page_leads_with_what_it_is_and_credits_path_of_building(site):
    html = (site / "about.html").read_text(encoding="utf-8")
    main = html[html.index("<main") : html.index("</main>")]
    assert re.findall(r"<h1[^>]*>([^<]+)</h1>", main) == ["An open-source AI theorycrafter for Path of Exile 2"]
    order = ["A project by", ">kovza</a>", "How it works", "Good to know", "Credits", "PathOfBuildingCommunity",
             "MIT License", "Unofficial fan project", "not affiliated with or endorsed by Grinding Gear Games"]
    at = 0
    for text in order:
        at = main.index(text, at) + len(text)


# Every host the engine's code names, and the privacy page's label for it. None: not a request the engine
# makes (a link it prints, a credit, or its own viewer on 127.0.0.1). A tripwire, not a proof: it only
# sees addresses written out whole, so a new one stops the tests until someone adds it here and checks
# the privacy page.
ENGINE_HOSTS = {
    "pypi.org": "PyPI",
    "raw.githubusercontent.com": "GitHub",
    "www.pathofexile.com": "pathofexile.com",
    "github.com": None,  # the .mcpb download link setup prints
    "astral.sh": None,  # uv's install line setup prints
    "docs.astral.sh": None,
    "exaltengine.com": None,  # the ChatGPT steps' address setup prints
    "poe.ninja": None,  # credit for the shipped meta snapshot
    "127.0.0.1": None,
    "localhost": None,
}


def test_the_privacy_page_names_every_host_the_engine_reaches(site):
    hosts = set()
    for path in (ROOT / "src" / "exalt_engine").rglob("*"):
        if path.suffix in {".py", ".lua", ".html", ".json"} and "__pycache__" not in path.parts:
            hosts |= set(re.findall(r"https?://([a-zA-Z0-9.-]+)", path.read_text(encoding="utf-8", errors="replace")))
    assert hosts <= set(ENGINE_HOSTS), sorted(hosts - set(ENGINE_HOSTS))
    html = (site / "privacy.html").read_text(encoding="utf-8")
    text = _parse(site / "privacy.html").text
    for name in filter(None, ENGINE_HOSTS.values()):
        assert f"<li><strong>{name}</strong>" in html, name  # its own line in the list of requests
    # the switches it names are real settings
    for setting in re.findall(r"EXALT_[A-Z_]+", text):
        assert any(setting in p.read_text(encoding="utf-8") for p in (ROOT / "src" / "exalt_engine").glob("*.py")), setting
    assert {"EXALT_UPDATE_CHECK", "EXALT_PORTRAITS", "EXALT_ICONS"} <= set(re.findall(r"EXALT_[A-Z_]+", text))


def test_the_readme_and_the_privacy_page_say_how_big_the_portraits_are(site):
    # 4.6 MB in ten sheets to Path of Building 0.26.0 (Exalt Engine 0.1.1), one 49.1 MB file from 0.27.0
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    privacy = _parse(site / "privacy.html").text
    for text in (readme, privacy):
        assert "The portraits are about 5 MB in Exalt Engine 0.1.1, and one file of about 49 MB from the release " \
               "that brings Path of Building 0.27.0." in text
        assert "Making a build never waits for them: until the first download is ready, you see class initials." in text
        assert "EXALT_PORTRAITS=off" in text
        assert "The Claude Desktop extension has no such setting" in text


def test_privacy_and_terms_say_what_was_agreed(site):
    privacy = _parse(site / "privacy.html").text
    assert "Exalt Engine collects nothing about you" in privacy
    assert "nothing is uploaded" in privacy and "no analytics" in privacy
    # what it keeps, where, and for how long, as the engine's code says
    assert "~/Library/Application Support/exalt-engine" in privacy and "Delete the folder" in privacy
    assert "for 30 days" in privacy and "for 7 days" in privacy
    src = ROOT / "src" / "exalt_engine"
    assert "BUILD_TTL_S = 30 * 24 * 3600" in (src / "build_links.py").read_text(encoding="utf-8")
    assert "RUN_TTL = timedelta(days=7)" in (src / "tuning.py").read_text(encoding="utf-8")
    assert "~/Library/Application Support/exalt-engine/" in (src / "saved_builds.py").read_text(encoding="utf-8")
    # the folder paths may wrap, or the page scrolls sideways on narrow phones
    html = (site / "privacy.html").read_text(encoding="utf-8")
    assert len(re.findall(r'<li>(?:macOS|Windows|Linux): <code class="path">', html)) == 3
    assert ".prose code.path {\n  white-space: normal;" in (site / "css" / "site.css").read_text(encoding="utf-8")
    terms = _parse(site / "terms.html").text
    assert "MIT License" in terms and "provided as is, without warranty of any kind" in terms
    assert "not affiliated with or endorsed by Grinding Gear Games" in terms


def test_about_shows_the_readme_diagram_with_a_phone_version_that_says_the_same(site):
    wide, phone = ROOT / "docs" / "img" / "how-it-works.svg", ROOT / "website" / "img" / "how-it-works-phone.svg"
    assert (site / "img" / wide.name).read_bytes() == wide.read_bytes()
    assert (site / "img" / phone.name).read_bytes() == phone.read_bytes()

    def words(svg: Path) -> tuple[str, str]:
        text = svg.read_text(encoding="utf-8")
        shown = " ".join(re.sub(r"<[^>]+>", "", line) for line in re.findall(r"<text [^>]*>.*?</text>", text))
        return " ".join(shown.split()), re.search(r"<desc[^>]*>(.+?)</desc>", text)[1]

    assert words(wide) == words(phone) and "The winner comes back to you:" in words(phone)[0]
    # the page's text for screen readers is the README's, and each picture's size in the page is its own
    alt = r'how-it-works\.svg"[^>]* alt="([^"]+)"'
    said = re.search(alt, (ROOT / "README.md").read_text(encoding="utf-8"))[1]
    assert said == words(wide)[1]
    for page in ("index.html", "about.html"):
        html = (site / page).read_text(encoding="utf-8")
        assert re.search(alt, html)[1] == said, page
        for svg, tag in ((wide, "img src"), (phone, r'source media="\(max-width: 860px\)" srcset')):
            size = re.search(r'width="\d+" height="\d+"', svg.read_text(encoding="utf-8"))[0]
            assert re.search(rf'<{tag}="img/{re.escape(svg.name)}" {size}', html), (page, svg.name)
        assert re.search(r"[ ;\"]img-src 'self'[ ;]", html), page  # or the browser would block both
    # a new diagram alone publishes the site too
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert re.search(r'^    paths: \[(?:[^\]#]|#[^\n]*\n)*"docs/img/how-it-works\.svg"', workflow, re.M)


def test_the_diagram_is_cut_to_its_boxes_so_it_lines_up_with_the_page():
    def drawing(svg: Path) -> tuple[list[float], list[tuple[float, ...]], float]:
        """The view box, the boxes' (left, top, right, bottom) and the lowest line of text."""
        root = ET.parse(svg).getroot()  # a browser draws nothing at all from a broken SVG
        ns = "{http://www.w3.org/2000/svg}"
        view = [float(n) for n in root.get("viewBox").split()]
        assert view[2:] == [float(root.get("width")), float(root.get("height"))], svg.name
        at = [[float(r.get(k)) for k in ("x", "y", "width", "height")] for r in root.iter(f"{ns}rect") if r.get("class")]
        assert len(at) == 4, svg.name
        return view, [(x, y, x + w, y + h) for x, y, w, h in at], max(float(t.get("y")) for t in root.iter(f"{ns}text"))

    css = (ROOT / "website" / "css" / "site.css").read_text(encoding="utf-8")
    assert re.search(r"\.about-diagram \{[^}]*overflow: hidden;", css)
    rule = re.search(r"\.about-diagram img \{[^}]*width: calc\(100% \* (\d+) / (\d+)\);[^}]*margin: calc\(-100% \* (\d+) / \2\) 0 "
                     r"calc\(-100% \* (\d+) / \2\) calc\(-100% \* (\d+) / \2\);", css)
    full, shown, top, bottom, left = (int(n) for n in rule.groups())
    view, boxes, last_line = drawing(ROOT / "docs" / "img" / "how-it-works.svg")
    assert view[:3] == [0, 0, full]
    # 1 unit is left around the boxes for their outlines
    assert left == min(b[0] for b in boxes) - 1 and left + shown == max(b[2] for b in boxes) + 1
    assert top == min(b[1] for b in boxes) - 1 and view[3] - bottom >= last_line + 6

    # the phone version has no empty edges, so it is shown whole, from the same width as the page's <source>
    narrow = css[css.index("@media (max-width: 860px)"):css.index("@media (max-width: 700px)")]
    assert re.search(r"\.about-diagram img \{\s*width: 100%;\s*max-width: 400px;\s*margin: 0 auto;\s*\}", narrow)
    view, boxes, last_line = drawing(ROOT / "website" / "img" / "how-it-works-phone.svg")
    assert view[:2] == [min(b[0] for b in boxes) - 1, min(b[1] for b in boxes) - 1]
    assert view[0] + view[2] > max(b[2] for b in boxes) and view[1] + view[3] >= last_line + 6


def test_the_custom_domain_needs_no_cname_file():
    # With our own deploy-pages workflow, GitHub ignores a CNAME file and the domain is set in Settings > Pages;
    # if the site ever deploys from a branch instead, it needs one
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert "actions/deploy-pages@" in workflow and "actions/upload-pages-artifact@" in workflow
    for folder in ("viewer", "website"):
        assert not list((ROOT / folder).rglob("CNAME")), folder
    assert "It is served at exaltengine.com." in (ROOT / "docs" / "VIEWER.md").read_text(encoding="utf-8")
    assert "https://exaltengine.com/setup.html" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_readme_prompts_are_copy_boxes_and_the_start_wizard_has_its_sentence():
    # each example prompt in its own box (GitHub gives each a copy button); the Start wizard's sentence is one
    # the server tells the AI to answer with start_wizard (tried in an AI app on 21 December 2026)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    part = readme[readme.index("## Example prompts\n"):readme.index("## Kinds of build\n")]
    assert not re.search(r"^> ", part, re.M)
    boxes = re.findall(r"```text\n(.+?)\n```", part)
    assert len(boxes) >= 2 and all(box.startswith("Use exalt-engine to ") for box in boxes)
    assert "Use exalt-engine to help me start a build." in boxes
    server = " ".join((ROOT / "src" / "exalt_engine" / "server.py").read_text(encoding="utf-8").split())
    assert "If the user wants help getting started" in server and "call start_wizard with no answers" in server


def test_readme_shows_the_start_wizard_card_and_the_new_build_page():
    # Step 1 as a Claude chat showed it (the user's message, then the card); step 2 and the New Build page taken
    # with EXALT_PORTRAITS=off and EXALT_ICONS=off: initials, no GGG art (NOTICE.md says the repository has none).
    # Each picture sits under the text it shows, and stays small (PyPI's sdist carries docs/)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    part = readme[readme.index("## Example prompts\n"):readme.index("## Kinds of build\n")]
    assert "images to come" not in readme
    names = ("start-wizard-step-1.png", "start-wizard-step-2.png", "new-build-page.png")
    where = [part.index(f"docs/img/{name}") for name in names]
    assert part.index("Use exalt-engine to help me start a build.") < where[0] < where[1]
    assert where[1] < part.index("viewer's **New Build** page") < where[2]
    for name, width in zip(names, (766, 1468, 2560)):
        data = (ROOT / "docs" / "img" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and int.from_bytes(data[16:20], "big") == width, name
        assert len(data) < 300_000, name
    alts = re.findall(r'alt="([^"]+)"', part)
    assert len(alts) == 3 and "step 1 of 4" in alts[0] and "step 2 of 4" in alts[1]
    assert "Use exalt-engine to help me start a build" in alts[0]
    assert all("Duelist" in alt and "Master at Arms" in alt for alt in alts[1:])
    assert "local copy" not in readme


def test_readme_top_says_what_it_never_touches_and_keeps_the_disclaimer_small():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    top = readme[:readme.index("## How it works\n")]
    assert "**Nothing here touches the game client: no mods, no injection, no memory reading.**" in top
    small = re.search(r"<sub>(.+?)</sub>", top, re.S)
    assert small and "not affiliated with, endorsed by, or sponsored by Grinding Gear Games" in " ".join(small[1].split())


def test_readme_names_the_mcp_registry_server_for_pypi():
    # The MCP Registry checks the PyPI page for this line before it lists io.github.kovza/exalt-engine
    # (PyPI shows README.md, as pyproject.toml says); hidden on GitHub and PyPI as an HTML comment
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert readme.count("<!-- mcp-name: io.github.kovza/exalt-engine -->") == 1
    assert 'readme = "README.md"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_readme_uses_full_addresses_that_pypi_can_show():
    # PyPI shows the README without the repository around it: a relative picture or link breaks there.
    # Pictures come from raw.githubusercontent.com (it serves SVG as an image), links from github.com
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    pictures = re.findall(r'src="([^"]+)"', readme)
    links = re.findall(r"\]\(([^)\s]+)\)", readme)
    assert len(pictures) >= 2 and links
    for ref in pictures + links:
        assert ref.startswith(("https://", "#")), ref
    ours = {"https://raw.githubusercontent.com/kovza/exalt-engine/main/": pictures,
            "https://github.com/kovza/exalt-engine/blob/main/": links}
    for prefix, refs in ours.items():
        for ref in refs:
            if ref.startswith(prefix):
                assert (ROOT / ref[len(prefix):].split("#")[0]).is_file(), ref
    assert all(ref.startswith("https://raw.githubusercontent.com/kovza/exalt-engine/main/docs/img/") for ref in pictures)


def test_the_claude_code_plugin_command_picks_the_release_branch_with_a_hash():
    # Claude Code's docs pin a branch with #ref; @ is the plugin@marketplace separator, so it isn't used for branches
    command = "/plugin install exalt-engine --marketplace kovza/exalt-engine#release"
    for page in ("README.md", "website/setup.html", "docs/AI-APPS.md"):
        text = (ROOT / page).read_text(encoding="utf-8")
        assert command in text and "@release" not in text, page
