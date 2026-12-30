"""The update notice: a daily check of PyPI (and, for a newer version, its meta.json on GitHub), kept in a file
and only read by results; a banner on the build card and one line for the AI, with the right restart step."""

import http.server
import json
import re
import threading
import time

import anyio
import pytest
from mcp import Client

from exalt_engine import __version__, entry, server, updates

from test_build_card import _AppsSupport

NEWER = "99.0.0"
POB = updates.own_meta().get("pobCommit")


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv(updates.SETTING, raising=False)
    monkeypatch.setattr(updates, "_pinned_flag", False)
    monkeypatch.setattr(updates, "_plugin_flag", False)
    monkeypatch.setattr(server, "_update_told", False)
    monkeypatch.setattr(server, "_app_name", None)
    monkeypatch.setattr(updates, "from_source", lambda: False)  # these tests run from a checkout


def pypi(*versions, yanked=(), empty=()):
    return {"info": {"version": versions[-1] if versions else ""},
            "releases": {v: ([] if v in empty else [{"filename": f"x-{v}.whl", "yanked": v in yanked}])
                         for v in versions}}


class Fetch:
    """A fake network: URL -> answer (an exception is raised); records what was asked."""

    def __init__(self, answers):
        self.answers, self.urls = answers, []

    def __call__(self, url):
        self.urls.append(url)
        answer = self.answers.get(url)
        if isinstance(answer, Exception):
            raise answer
        return answer


def meta_url(v=NEWER):
    return updates.META_URL.format(version=v)


# --- versions -------------------------------------------------------------------------------------------------


def test_versions_compare_and_only_plain_unyanked_releases_count():
    assert updates.newer("0.1.10", "0.1.9") and updates.newer("1.0", "0.9.9") and not updates.newer("0.1.0", "0.1")
    assert not updates.newer("1.0.0rc1", "0.1.0") and not updates.newer("x", "0.1.0")
    assert updates.latest_release(pypi("0.1.0", "0.1.2", "0.1.10")) == "0.1.10"
    assert updates.latest_release(pypi("0.1.0", "0.2.0", yanked=("0.2.0",))) == "0.1.0"
    assert updates.latest_release(pypi("0.1.0", "0.3.0", empty=("0.3.0",))) == "0.1.0"
    assert updates.latest_release(pypi("0.1.0", "0.4.0b1", "0.4.0.dev1")) == "0.1.0"
    assert updates.latest_release({"releases": "nope"}) is None and updates.latest_release(None) is None


def test_the_data_records_path_of_buildings_version():
    meta = updates.own_meta()
    assert re.fullmatch(r"\d+(\.\d+){1,3}", meta["pobVersion"]) and re.fullmatch(r"[0-9a-f]{40}", meta["pobCommit"])


# --- the check ------------------------------------------------------------------------------------------------


def test_it_asks_at_most_once_a_day_and_keeps_the_answer():
    fetch = Fetch({updates.PYPI_URL: pypi("0.0.1", NEWER),
                   meta_url(): {"pobCommit": "a" * 40, "pobVersion": "0.27.0", "counts": {}}})
    assert updates.refresh(now=1000, fetch=fetch)
    assert fetch.urls == [updates.PYPI_URL, meta_url()]
    cache = updates.read_cache()
    assert cache == {"latest": NEWER, "news": {NEWER: {"pob_commit": "a" * 40, "pob_version": "0.27.0"}},
                     "answered": 1000, "checked": 1000}
    # not again the same day; the next day PyPI again, but what that version brings is known
    assert not updates.refresh(now=1000 + updates.CHECK_EVERY_S - 1, fetch=fetch)
    assert updates.refresh(now=1000 + updates.CHECK_EVERY_S, fetch=fetch)
    assert fetch.urls == [updates.PYPI_URL, meta_url(), updates.PYPI_URL]
    # a check time in the future (a clock set back) doesn't stop it for good
    assert updates.refresh(now=10, fetch=fetch)


def test_nothing_newer_asks_github_nothing():
    fetch = Fetch({updates.PYPI_URL: pypi(__version__)})
    updates.refresh(now=0, fetch=fetch)
    assert fetch.urls == [updates.PYPI_URL] and updates.notice() is None


def test_offline_or_a_bad_answer_says_nothing_and_waits_a_day():
    fetch = Fetch({updates.PYPI_URL: OSError("offline")})
    assert updates.refresh(now=0, fetch=fetch)
    assert updates.notice() is None and updates.read_cache()["checked"] == 0
    assert not updates.refresh(now=60, fetch=fetch)
    # an earlier answer is kept through a failed check
    updates.refresh(now=updates.CHECK_EVERY_S, fetch=Fetch({updates.PYPI_URL: pypi(NEWER), meta_url(): None}))
    updates.refresh(now=3 * updates.CHECK_EVERY_S, fetch=fetch)
    assert updates.notice()["version"] == NEWER


def test_what_a_version_brings_is_asked_once_and_a_missing_file_is_remembered():
    # the repository is private (404): said plainly, and not asked again for that version
    fetch = Fetch({updates.PYPI_URL: pypi(NEWER), meta_url(): None})
    updates.refresh(now=0, fetch=fetch)
    assert updates.read_cache()["news"] == {NEWER: {"asked": 0}}
    updates.refresh(now=updates.CHECK_EVERY_S, fetch=fetch)
    assert fetch.urls.count(meta_url()) == 1
    assert updates.notice()["text"].startswith(f"A newer Exalt Engine ({NEWER}) is out.")
    # a week later (the repository may be public now) it is asked again
    updates.refresh(now=updates.RETRY_MISSING_S, fetch=fetch)
    assert fetch.urls.count(meta_url()) == 2
    # a network failure isn't remembered: asked again next time
    fetch = Fetch({updates.PYPI_URL: pypi("99.0.1"), meta_url("99.0.1"): TimeoutError("slow")})
    updates.refresh(now=20 * updates.CHECK_EVERY_S, fetch=fetch)
    assert updates.read_cache()["news"] == {}
    # a strange answer is checked before it is shown
    fetch = Fetch({updates.PYPI_URL: pypi("99.0.2"), meta_url("99.0.2"): {"pobCommit": "x", "pobVersion": "<b>"}})
    updates.refresh(now=30 * updates.CHECK_EVERY_S, fetch=fetch)
    assert updates.read_cache()["news"] == {"99.0.2": {"asked": 30 * updates.CHECK_EVERY_S}}


def test_the_newest_install_records_what_it_brings_for_older_ones(monkeypatch):
    # this server is the newest: no request to GitHub, and an older copy (pinned, in another app) reads it
    fetch = Fetch({updates.PYPI_URL: pypi("0.0.1", __version__)})
    updates.refresh(now=0, fetch=fetch)
    assert fetch.urls == [updates.PYPI_URL]
    news = updates.read_cache()["news"][__version__]
    assert news == {"pob_commit": POB, "pob_version": updates.own_meta()["pobVersion"]}
    monkeypatch.setattr(updates, "__version__", "0.0.1")
    monkeypatch.setattr(updates, "own_meta", lambda: {"pobCommit": "b" * 40})
    assert updates.notice()["text"].startswith(
        f"Exalt Engine {__version__} is out: it brings Path of Building {news['pob_version']}.")


def test_what_another_server_learnt_meanwhile_is_kept():
    def fetch(url):
        if url == updates.PYPI_URL:
            # another app's server writes the news while this one asks PyPI
            updates._write_cache({"latest": NEWER, "news": {NEWER: {"pob_commit": "c" * 40}}, "checked": 0})
            return pypi(NEWER)
        raise OSError("offline")

    updates._write_cache({"latest": NEWER, "news": {}, "checked": 0})
    updates.refresh(now=updates.CHECK_EVERY_S, fetch=fetch)
    assert updates.read_cache()["news"] == {NEWER: {"pob_commit": "c" * 40}}
    assert not list(updates._cache_path().parent.glob("*.tmp"))  # no temporary file left


def test_a_source_checkout_shows_nothing(monkeypatch):
    known("a" * 40)
    monkeypatch.setattr(updates, "from_source", lambda: True)
    assert updates.notice() is None


def test_the_off_switch_asks_nothing(monkeypatch):
    monkeypatch.setenv(updates.SETTING, "off")
    fetch = Fetch({updates.PYPI_URL: pypi(NEWER)})
    assert not updates.refresh(now=0, fetch=fetch) and fetch.urls == []
    assert not updates.ensure_in_background()
    monkeypatch.delenv(updates.SETTING)
    updates.refresh(now=0, fetch=Fetch({updates.PYPI_URL: pypi(NEWER), meta_url(): None}))
    monkeypatch.setenv(updates.SETTING, "off")
    assert updates.notice() is None


def test_a_source_checkout_never_checks(monkeypatch):
    monkeypatch.setattr(updates, "from_source", lambda: True)
    assert not updates.ensure_in_background()


def test_the_background_check_never_makes_anyone_wait(monkeypatch):
    done = threading.Event()

    def slow_refresh():
        time.sleep(1)
        done.set()

    monkeypatch.setattr(updates, "from_source", lambda: False)
    monkeypatch.setattr(updates, "_started", False)
    monkeypatch.setattr(updates, "START_DELAY_S", 0)
    monkeypatch.setattr(updates, "refresh", slow_refresh)
    began = time.monotonic()
    assert updates.ensure_in_background()
    assert time.monotonic() - began < 0.5 and not done.is_set()
    assert not updates.ensure_in_background()  # once per process
    assert done.wait(5)


# --- the requests themselves ----------------------------------------------------------------------------------


class _Server:
    def __init__(self, handler):
        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_a_request_sends_only_what_it_asks_and_gives_up_quickly(monkeypatch):
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.path, dict(self.headers)))
            if self.path == "/slow":
                time.sleep(3)
            body = b'{"ok": true}' if self.path != "/big" else b"[" + b"0," * updates.MAX_BYTES + b"0]"
            self.send_response(404 if self.path == "/missing" else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass  # the client gave up, as the test wants

        def log_message(self, *a):
            pass

    srv = _Server(Handler)
    monkeypatch.setattr(updates, "TIMEOUT_S", 0.5)
    try:
        assert updates._get_json(srv.url + "/pypi/exalt-engine/json") == {"ok": True}
        path, headers = seen[0]
        assert path == "/pypi/exalt-engine/json"  # no query: nothing about this computer
        names = {k.lower() for k in headers}
        assert names <= {"host", "user-agent", "accept", "accept-encoding", "connection"}
        assert headers["User-Agent"].startswith("exalt-engine/")
        assert updates._get_json(srv.url + "/missing") is None
        with pytest.raises(ValueError):
            updates._get_json(srv.url + "/big")
        began = time.monotonic()
        with pytest.raises(Exception):
            updates._get_json(srv.url + "/slow")
        assert time.monotonic() - began < 2.5
    finally:
        srv.close()


# --- what the player is told ----------------------------------------------------------------------------------


def known(pob_commit, pob_version="0.27.0"):
    updates._write_cache({"latest": NEWER, "checked": 0,
                          "news": {NEWER: {"pob_commit": pob_commit, "pob_version": pob_version}}})


def test_the_line_says_what_is_new_and_how_to_get_it_in_each_app(monkeypatch):
    known("a" * 40)
    head = f"Exalt Engine {NEWER} is out: it brings Path of Building 0.27.0. Restart Exalt Engine to get it: "
    assert updates.notice("claude-ai")["text"] == head + updates.RESTART_STEPS["claude-desktop"] + "."
    assert (head + "turn Exalt Engine off and on in Claude's Settings > Desktop app > Extensions, or quit Claude fully"
            in updates.notice("claude-ai")["text"])
    assert "/mcp" in updates.notice("claude-code")["text"]
    assert "MCP: List Servers" in updates.notice("Visual Studio Code")["text"]
    assert "Cursor's MCP settings" in updates.notice("cursor-vscode")["text"]
    assert updates.notice("some-app")["text"] == head + updates.GENERIC_STEP + "."
    assert updates.notice(None)["version"] == NEWER
    # no Path of Building version known: still says it brings an update
    known("a" * 40, None)
    assert "it brings a Path of Building update." in updates.notice()["text"]
    # the same Path of Building: just the version
    known(POB)
    assert updates.notice()["text"].startswith(f"Exalt Engine {NEWER} is out. Restart")
    # nothing newer (this version, or an older one): nothing
    updates._write_cache({"latest": __version__, "checked": 0})
    assert updates.notice() is None


def test_a_pinned_install_is_told_to_run_setup_again(monkeypatch):
    known("a" * 40)
    monkeypatch.setenv(updates.SETTING, "pinned")
    text = updates.notice("claude-code")["text"]
    assert f"pinned to {__version__}" in text and "without --pin" in text and "Restart" not in text
    assert "`" not in text  # the card shows it as plain text
    monkeypatch.delenv(updates.SETTING)
    assert "Restart" in updates.notice()["text"]
    # setup --pin writes `serve --pinned`
    monkeypatch.setattr(server, "serve", lambda: None)
    entry.main(["serve", "--pinned"])
    assert updates.setting() == "pinned"


def test_a_plugin_install_is_told_to_update_the_plugin(monkeypatch):
    known("a" * 40)
    monkeypatch.setenv(updates.SETTING, "plugin")
    text = updates.notice("claude-code")["text"]
    assert f"came with the Exalt Engine plugin, pinned to {__version__}" in text
    assert f"the plugin brings {NEWER} once its update is out" in text and "run /plugin in Claude Code" in text
    assert "setup" not in text and "Restart" not in text and "`" not in text
    # the same plugin runs in Codex and the ChatGPT desktop app, which update it their own way
    codex = updates.notice("codex-mcp-client")["text"]
    assert "codex plugin marketplace upgrade" in codex and "/plugin in Claude Code" not in codex and "`" not in codex
    assert "new thread" in codex and updates.notice("ChatGPT")["text"] == codex
    # an app it can't tell: both ways
    other = updates.notice("some-app")["text"]
    assert "/plugin in Claude Code" in other and "codex plugin marketplace upgrade" in other and "`" not in other
    monkeypatch.delenv(updates.SETTING)
    # the plugin's .mcp.json runs `serve --plugin`
    monkeypatch.setattr(server, "serve", lambda: None)
    entry.main(["serve", "--plugin"])
    assert updates.setting() == "plugin"
    monkeypatch.setenv(updates.SETTING, "off")
    assert updates.notice() is None  # off still wins


# --- which version this is ---------------------------------------------------------------------------------------


def test_up_to_date_is_said_only_when_pypi_answered_lately(monkeypatch):
    day, only = updates.CHECK_EVERY_S, f"Exalt Engine {__version__}"

    def state(now):
        got = updates.status(now=now)
        assert got["version"] == __version__ and (got["state"] == "newest") == (got["line"] == f"{only}, up to date")
        assert got["state"] == "newest" or got == {"version": __version__, "state": "unknown", "line": only}
        return got["state"]

    assert state(0) == "unknown"  # not asked yet
    updates.refresh(now=day, fetch=Fetch({updates.PYPI_URL: OSError("offline")}))
    assert state(day) == "unknown"
    updates.refresh(now=2 * day, fetch=Fetch({updates.PYPI_URL: pypi(__version__)}))
    assert state(2 * day) == state(4 * day - 1) == "newest"
    # a failed check keeps the old answer, which gets too old to say it; so does a clock set back
    updates.refresh(now=3 * day, fetch=Fetch({updates.PYPI_URL: OSError("offline")}))
    assert state(3 * day) == "newest" and state(4 * day) == state(day) == "unknown"
    # PyPI answered, but with no release to compare with
    updates.refresh(now=5 * day, fetch=Fetch({updates.PYPI_URL: pypi()}))
    assert state(5 * day) == "unknown"
    # this version was pulled back: the newest there is an older one
    updates.refresh(now=6 * day, fetch=Fetch({updates.PYPI_URL: pypi("0.0.1", __version__, yanked=(__version__,))}))
    assert updates.read_cache()["latest"] == "0.0.1" and state(6 * day) == "unknown"
    # an answer kept by a version before this one doesn't say when PyPI answered
    updates._write_cache({"latest": __version__, "checked": 6 * day})
    assert state(6 * day) == "unknown"
    updates._write_cache({"latest": __version__, "answered": 6 * day, "checked": 6 * day})
    assert state(6 * day) == "newest"
    monkeypatch.setenv(updates.SETTING, "off")
    assert state(6 * day) == "unknown"
    monkeypatch.delenv(updates.SETTING)
    monkeypatch.setattr(updates, "from_source", lambda: True)
    assert state(6 * day) == "unknown"


def test_a_newer_one_is_named_with_how_to_get_it(monkeypatch):
    known("a" * 40)
    head = f"Exalt Engine {__version__}. {NEWER} is out: "
    got = updates.status("claude-code")
    assert got == {"version": __version__, "state": "newer_out", "latest": NEWER, "line": head + "restart Exalt Engine to get it",
                   "how": updates.notice("claude-code")["text"]}
    monkeypatch.setenv(updates.SETTING, "pinned")
    assert updates.status()["line"] == head + f"this copy is pinned to {__version__}"
    monkeypatch.setenv(updates.SETTING, "plugin")
    assert updates.status()["line"] == head + "the plugin's next update brings it"


def test_the_wizard_and_the_chat_say_the_version(monkeypatch):
    for apps in (True, False):
        assert _call("start_wizard", {}, apps=apps)[0]["version_line"] == f"Exalt Engine {__version__}"
        assert _call("get_version", {}, apps=apps)[0] == updates.status()
    known("a" * 40)
    first = _call("start_wizard", {})[0]
    assert first["version_line"] == _call("get_version", {})[0]["line"] and NEWER in first["version_line"]
    assert "call get_version" in server.INSTRUCTIONS
    monkeypatch.setattr(server, "_client_name", lambda ctx: "claude-code")  # the steps are that app's
    assert "/mcp" in _call("get_version", {})[0]["how"]

    def broken(*_args):
        raise OSError("no data folder")

    monkeypatch.setattr(updates, "status", broken)  # the version is still said, and the wizard still works
    assert _call("get_version", {})[0]["line"] == _call("start_wizard", {})[0]["version_line"] == f"Exalt Engine {__version__}"


# --- in the tools' results ------------------------------------------------------------------------------------


def _call(name, args, apps=True):
    async def go():
        async with Client(server.mcp, extensions=[_AppsSupport()] if apps else None) as client:
            return [await client.call_tool(name, args) for _ in range(2)]

    return [json.loads(r.content[0].text) for r in anyio.run(go)]


def test_results_carry_the_banner_and_the_ai_is_told_once():
    first, second = _call("start_wizard", {})
    assert "update" not in first  # nothing known yet
    known("a" * 40)
    first, second = _call("start_wizard", {})
    assert first["update"]["version"] == NEWER and first["update"]["text"] == second["update"]["text"]
    assert first["update_note"].endswith(first["update"]["text"]) and "once" in first["update_note"]
    assert "update_note" not in second
    assert "update_note" not in _call("start_wizard", {}, apps=False)[0]  # once per start, not per conversation


def test_the_card_tools_carry_it(monkeypatch):
    known("a" * 40)
    # the card tools, and the wizard, are wrapped; a wrapped tool keeps its name and parameters
    for name in ("load_saved_build", "tuning_report", "make_survivable", "start_wizard", "score_build",
                 "score_pob_code", "import_pob_code", "optimize_build", "start_tuning_run", "list_saved_builds",
                 "save_build"):
        fn = getattr(server, name)
        assert fn.__wrapped__ and fn.__name__ == name
    tools = anyio.run(_list_tools)
    for name in ("load_saved_build", "tuning_report", "make_survivable"):
        assert tools[name]["properties"] and "ctx" not in tools[name]["properties"]


async def _list_tools():
    async with Client(server.mcp) as client:
        return {t.name: t.input_schema for t in (await client.list_tools()).tools}


def test_the_apps_name_is_read_from_the_connection():
    async def go():
        async with Client(server.mcp) as client:
            return await client.call_tool("start_wizard", {})

    seen = []
    real = server._client_name
    server._client_name = lambda ctx: seen.append(real(ctx)) or real(ctx)
    try:
        anyio.run(go)
    finally:
        server._client_name = real
    assert seen and isinstance(seen[0], str) and seen[0]


def test_a_tool_without_the_connection_uses_the_apps_name_seen_before(monkeypatch):
    known("a" * 40)
    monkeypatch.setattr(server, "_client_name", lambda ctx: "claude-code" if ctx == "ctx" else None)
    out = {}
    server._add_update(out, "ctx")
    later = {}
    server._add_update(later, None)
    assert "/mcp" in later["update"]["text"] and "update_note" in out and "update_note" not in later
