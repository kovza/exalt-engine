"""The viewer's in-browser unit tests, in headless Chromium.

Each viewer/tests/*.html page runs its tests in the page and sets the title to PASS or FAIL. This serves the
checkout on a free local port, opens every page and prints each result; it exits 1 if any test fails.

Run it with Playwright (CI and scripts/test-all.sh do):
    uv run --no-project --with "playwright==1.66.0" python scripts/viewer_tests.py
Chromium must be installed once: the same command with `python -m playwright install chromium`.
"""

import functools
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - the base class's name
        pass


def main() -> int:
    pages = sorted(p.name for p in (ROOT / "viewer" / "tests").glob("*.html"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/viewer/tests/"
    bad = not pages
    total = passed = 0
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
            for r in results:
                print(("PASS " if r["ok"] else "FAIL ") + r["name"] + ("" if r["ok"] else f" - {r.get('msg')}"))
            failed = [r for r in results if not r["ok"]]
            print(f"{len(results) - len(failed)}/{len(results)} passed")
            if errors:
                print("page errors:", *errors, sep="\n  ")
            bad = bad or bool(failed) or not results
            total += len(results)
            passed += len(results) - len(failed)
        browser.close()
    server.shutdown()
    print(f"Viewer tests: {passed}/{total} passed on {len(pages)} pages.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
