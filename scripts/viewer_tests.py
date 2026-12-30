"""The viewer's in-browser unit tests, in headless Chromium.

Each viewer/tests/*.html page runs its tests in the page and sets the title to PASS or FAIL. This serves the
checkout on a free local port, opens every page and prints each result; it exits 1 if any test fails.
It also builds the public site and checks that links to the viewer from when it was the front page still
open it there.

Run it with Playwright (CI and scripts/test-all.sh do):
    uv run --no-project --with "playwright==1.66.0" python scripts/viewer_tests.py
Chromium must be installed once: the same command with `python -m playwright install chromium`.
"""

import functools
import subprocess
import sys
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - the base class's name
        pass


def _serve(folder: Path) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


def site_link_tests(browser) -> list[dict]:
    """Where links to the public site's front page end up, with the site's own CSP on."""
    code = (ROOT / "viewer" / "tests" / "fixtures" / "sample-pob-code.txt").read_text(encoding="utf-8").strip()
    build, compare = f"#build={code}", f"#compare={code},{code}"
    front, viewer = "#about-title", "#code-input"
    cases = [  # (link, where it ends up, what shows there)
        ("", "", front),
        ("?utm_source=x", "?utm_source=x", front),
        (build, f"viewer.html{build}", "#build"),
        (f"index.html{build}", f"viewer.html{build}", "#build"),
        (compare, f"viewer.html{compare}", "#compare"),
        ("?view=builds", "viewer.html?view=builds", "#library"),
        ("viewer.html", "viewer.html", viewer),
    ]
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp) / "_site"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_site.py"), str(site)], check=True,
                       stdout=subprocess.DEVNULL)
        server, base = _serve(site)

        def check(name, target, shown, go):
            page = browser.new_page()
            try:
                go(page)
                page.wait_for_url(base + target, timeout=15_000)
                page.locator(shown).wait_for(state="visible", timeout=15_000)
                results.append({"name": name, "ok": True})
            except Exception as exc:
                results.append({"name": name, "ok": False, "msg": f"at {page.url[:80]}: {str(exc)[:300]}"})
            page.close()

        def paste(page):
            page.goto(base)
            page.evaluate("hash => { location.hash = hash; }", build)

        for link, target, shown in cases:
            check(f"the site's /{link[:24]} opens {target[:24] or 'the front page'}", target, shown,
                  lambda page, link=link: page.goto(base + link))
        check("an old build link pasted into the open front page opens the viewer", f"viewer.html{build}", "#build", paste)
        server.shutdown()
    return results


def main() -> int:
    pages = sorted(p.name for p in (ROOT / "viewer" / "tests").glob("*.html"))
    server, base = _serve(ROOT)
    base += "viewer/tests/"
    bad = not pages
    total = passed = 0

    def report(results):
        nonlocal bad, total, passed
        for r in results:
            print(("PASS " if r["ok"] else "FAIL ") + r["name"] + ("" if r["ok"] else f" - {r.get('msg')}"))
        good = sum(1 for r in results if r["ok"])
        print(f"{good}/{len(results)} passed")
        bad = bad or good < len(results) or not results
        total += len(results)
        passed += good

    with sync_playwright() as p:
        browser = p.chromium.launch()
        # the pages' CSP forbids eval, which wait_for_function's polling needs
        context = browser.new_context(bypass_csp=True)
        for name in pages:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: m.type == "error" and errors.append(m.text))
            page.goto(base + name)
            print(f"== {name}")
            try:
                page.wait_for_function("['PASS', 'FAIL'].includes(document.title)", timeout=60_000)
            except Exception as exc:
                print(f"tests did not finish ({exc}); page errors:", *errors, sep="\n  ")
                bad = True
                continue
            results = page.evaluate("window.__testResults") or []
            page.close()
            report(results)
            if errors:
                print("page errors:", *errors, sep="\n  ")
        print("== the public site's links")
        report(site_link_tests(browser))
        browser.close()
    server.shutdown()
    print(f"Viewer tests: {passed}/{total} passed on {len(pages)} pages and the public site.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
