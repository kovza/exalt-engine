"""The in-chat build card (MCP Apps): the server offers it, binds it to the right tools, and it is self-contained."""

import json
import os
import re
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.client.extension import ClientExtension

from exalt_engine import metagame, server
from exalt_engine.build_format import CandidateBuild

CARD = Path(server.__file__).with_name("build_card.html")
CARD_TOOLS = {"tuning_report", "make_survivable", "load_saved_build"}


class _AppsSupport(ClientExtension):
    """What an AI app with MCP Apps (e.g. Claude Desktop) advertises."""

    identifier = "io.modelcontextprotocol/ui"

    def settings(self):
        return {"mimeTypes": ["text/html;profile=mcp-app"]}


def _with_client(fn, apps=False):
    async def go():
        async with Client(server.mcp, extensions=[_AppsSupport()] if apps else None) as client:
            return await fn(client)

    return anyio.run(go)


def test_the_card_is_a_ui_resource():
    async def go(client):
        listed = (await client.list_resources()).resources
        read = await client.read_resource(server.BUILD_CARD_URI)
        return listed, read

    listed, read = _with_client(go)
    card = next(r for r in listed if str(r.uri) == server.BUILD_CARD_URI)
    assert card.mime_type == "text/html;profile=mcp-app"
    body = read.contents[0]
    assert body.mime_type == "text/html;profile=mcp-app"
    assert body.text == CARD.read_text(encoding="utf-8")


def test_each_card_version_has_its_own_address(tmp_path):
    # Claude Desktop kept showing a card it had read before step 3 (by address, across restarts), whose
    # buttons looked for a PoB code that results no longer carry. A changed card gets a new address.
    html = CARD.read_text(encoding="utf-8")
    assert server.BUILD_CARD_URI == server._card_uri(html) != server._card_uri(html + " ")
    crlf = tmp_path / "card.html"
    crlf.write_bytes(html.replace("\n", "\r\n").encode())
    assert server._card_uri(crlf.read_text(encoding="utf-8")) == server.BUILD_CARD_URI  # same on every system

    async def go(client):
        tools = (await client.list_tools()).tools
        listed = {str(r.uri) for r in (await client.list_resources()).resources}
        reads = {}
        for uri in (server.BUILD_CARD_URI, "ui://exalt-engine/build-card.html",
                    "ui://exalt-engine/build-card-0123456789ab.html"):
            body = (await client.read_resource(uri)).contents[0]
            reads[uri] = (body.mime_type, body.text, (body.meta or {}).get("ui", {}).get("permissions"))
        return tools, listed, reads

    tools, listed, reads = _with_client(go)
    uris = {((t.meta or {}).get("ui") or {}).get("resourceUri") for t in tools} - {None}
    assert uris == {server.BUILD_CARD_URI, server.START_CARD_URI} and server.BUILD_CARD_URI in listed
    # older addresses (the fixed one, earlier versions') still give today's card, for chats that ask again
    for mime, text, permissions in reads.values():
        assert mime == "text/html;profile=mcp-app" and text == html and permissions == {"clipboardWrite": {}}


def test_only_the_build_tools_show_the_card():
    async def go(client):
        return (await client.list_tools()).tools

    tools = _with_client(go)
    ui = {t.name: (t.meta or {}).get("ui") or {} for t in tools}
    with_card = {n for n, u in ui.items() if u.get("resourceUri") == server.BUILD_CARD_URI and u.get("visibility") != ["app"]}
    assert with_card == CARD_TOOLS
    # the tool that gives the card a build's code and link is the card's alone (the model never sees it)
    # (and the Start wizard's card has one of its own: test_start_wizard.py)
    assert {n for n, u in ui.items() if u.get("visibility") == ["app"]} == {"card_build_links", "start_card_data",
                                                                                     "start_card_choose"}


def test_the_server_advertises_mcp_apps():
    async def go(client):
        return client.server_capabilities

    caps = _with_client(go)
    dumped = caps.model_dump(by_alias=True, exclude_none=True) if caps else {}
    assert "io.modelcontextprotocol/ui" in (dumped.get("extensions") or {})


def test_the_card_loads_nothing_from_outside():
    html = CARD.read_text(encoding="utf-8")
    # The host's default Content-Security-Policy blocks every outside script, style, image and request.
    assert not re.search(r"""<(script|link|img|iframe)[^>]+(src|href)\s*=""", html, re.I)
    assert not re.search(r"""@import|url\(|image-set|fetch\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|"""
                         r"""new Image|new Worker|import\(|<form|<object|<embed|<source|\.href\s*=|"""
                         r"""setAttribute\(\s*['"](src|href|srcset)|window\.open""", html)
    # one image source only: data: URLs the server made on this computer (the portrait and the main skill's
    # icon), each checked first
    assert re.findall(r"\.src\s*=\s*([^;]+);", html) == ["uri"]
    assert "const uri = safePortrait(portrait);" in html and "const uri = safePortrait(icon);" in html
    assert re.findall(r"(?<!function )picture\(([a-z]+),", html) == ["uri", "uri"]  # the only callers, after those checks
    assert "/^data:image\\/webp;base64,[A-Za-z0-9+/]+={0,2}$/" in html
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "eval(" not in html
    assert '"ui/initialize"' in html or "'ui/initialize'" in html
    assert "2026-01-26" in html
    assert "not affiliated with Grinding Gear Games" in html



# ---------------------------------------------------------------------------
# Real result shapes for the browser tests (viewer/tests/fixtures/card-*.json)
# ---------------------------------------------------------------------------
# The fixtures are what the server's tools return, with a fake optimizer standing in for Path of Building.
# If a tool's output changes shape, this test fails: run it with EXALT_WRITE_CARD_FIXTURES=1 to rewrite
# them, then check viewer/tests/card.test.js still passes.

FIXTURES = Path(__file__).resolve().parents[1] / "viewer" / "tests" / "fixtures"
BASE = {"class": "Sorceress", "ascendancy": "Stormweaver", "level": 90,
        "main_skill": {"name": "Spark", "supports": ["Lightning Penetration"]},
        "other_skills": [{"gems": ["Frost Bomb"]}]}


def _build(name, score, **kw):
    return {**BASE, "name": name, "why": str(score), **kw}


async def _fake_optimized(b: CandidateBuild, ctx, label, constraints=None, goal_key=None, locked_mods=None, own_runes=True):
    score = float(b.why)
    stats = {"combined_dps": score, "life": 2100.0, "energy_shield": 0, "effective_hp": 9000.0,
             "fire_res": 75, "cold_res": 40, "lightning_res": 75, "chaos_res": -20}
    if constraints:
        score = score * 0.8
        stats = {**stats, "combined_dps": score, "life": 3000.0, "cold_res": 75}
    return {
        "build": b, "summary": {"stats": stats, "warnings": [], "pob_warnings": []}, "score": score,
        "pob_code": f"code-{b.name.replace(' ', '-')}", "changes": [f"tuned {b.name}"], "runners_up": [],
        "conditions": [],
        "constraint_report": {"life": {"value": 3000, "target": 3000, "met": True}} if constraints else None,
        "constraints_met": True if constraints else None,
        "search": {"evaluations": 10, "seconds": 0.1, "stopped_early": False},
    }


async def _fake_build(build):
    return {"stats": {"CombinedDPS": 41000.0, "Life": 2100.0}, "class": build.class_name,
            "ascendancy": build.ascendancy, "level": build.level, "warnings": []}, "code-saved"


def _call(name, args, apps=True):
    async def go(client):
        return await client.call_tool(name, args)

    result = _with_client(go, apps)
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def _shape(v):
    """The keys and value kinds of a result, with lists of objects merged into one shape."""
    if isinstance(v, dict):
        return {k: _shape(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        merged = {}
        for x in v:
            if not isinstance(x, dict):
                return ["list"]
            for k, y in _shape(x).items():
                merged.setdefault(k, y)
        return [dict(sorted(merged.items()))] if merged else []
    return "null" if v is None else "bool" if isinstance(v, bool) else "num" if isinstance(v, (int, float)) else "str"


@pytest.fixture
def card_results(tmp_path, monkeypatch):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("EXALT_VIEWER_URL", raising=False)
    monkeypatch.setattr(server, "_optimized", _fake_optimized)

    async def playable(b, goal_key=None):
        return server._summarise({"level": b.level, "passivePointsUsed": 110, "passivePointsAvailable": 113})

    monkeypatch.setattr(server, "_plain_summary", playable)
    monkeypatch.setattr(server, "_build", _fake_build)
    monkeypatch.setattr(server, "_meta_availability", lambda: metagame.Availability(None, "no meta snapshot", "missing"))
    monkeypatch.setattr(server, "_benchmark", lambda: None)
    run_id = _call("start_tuning_run", {"class_name": "Sorceress", "ascendancy": "Stormweaver", "skill": "Spark",
                                        "mode": "open"})["run_id"]
    for name, b, clear in (("Storm Spark", _build("Storm Spark", 41000), None),
                           ("Spark Totems", _build("Spark Totems", 30000), None),
                           ("Frost Spark", _build("Frost Spark", 9000), None),
                           ("Arc for bosses", _build("Arc for bosses", 60000, main_skill={"name": "Arc"},
                                                     other_skills=[{"gems": ["Spark"]}]), "Spark")):
        _call("add_concept", {"run_id": run_id, "name": name, "idea": "an idea", "build": b, "clear_skill": clear})
    _call("close_first_pass", {"run_id": run_id})
    _call("tune_concept", {"run_id": run_id, "concept_id": "c1", "build": _build("Storm Spark", 42000),
                           "what_changed": "more penetration"})
    survivable = _call("make_survivable", {"run_id": run_id})
    report = _call("tuning_report", {"run_id": run_id})
    saved = _call("save_build", {"build": report["result"]["build"], "note": "league starter"})
    loaded = _call("load_saved_build", {"build_id": saved["saved"]["id"]})
    for out in (saved, loaded):  # the temporary folder's path isn't part of the shape
        out.pop("folder", None)
        out.pop("code_file", None)
        out.pop("viewer_url", None)
    links = _call("card_build_links", {"build_id": report["result"]["build_id"]})
    links["viewer_url"] = "http://127.0.0.1:47615/b/" + links["build_id"]  # the test's own port isn't part of it
    return {"report": report, "survivable": survivable, "save": saved, "saved": loaded, "links": links}


def test_with_the_card_the_ai_gets_neither_code_nor_link(card_results):
    for name in ("report", "survivable", "saved"):
        data = card_results[name]
        result = data.get("result", data)
        assert result["build_id"] and not {"pob_code", "viewer_url", "code_file"} & set(result), name
        assert result["open_from"] == "the build card's Open in viewer button", name  # not "there's no link"
    links = card_results["links"]
    assert links["pob_code"] == "code-Storm-Spark" and links["viewer_url"].endswith("/b/" + links["build_id"])


def test_every_card_result_says_which_exalt_engine_made_it(card_results):
    for name in ("report", "survivable", "saved"):
        assert card_results[name]["exalt_engine_version"] == server.__version__, name


def test_a_report_names_the_version_that_scored_its_build(card_results):
    run = server._runs().load(card_results["report"]["run_id"])
    for c, version in zip(run.concepts, ("", "0.1.0")):  # saved before it was kept, or scored before an update
        for a in c.attempts:
            a.engine_version = version
    server._runs().save(run)
    assert "exalt_engine_version" not in _call("tuning_report", {"run_id": run.id})
    assert _call("tuning_report", {"run_id": run.id, "concept_id": "c2"})["exalt_engine_version"] == "0.1.0"


def test_without_the_card_the_ai_gets_a_short_link_and_a_file(card_results):
    report = _call("tuning_report", {"run_id": card_results["report"]["run_id"]}, apps=False)["result"]
    assert report["viewer_url"].endswith("/b/" + report["build_id"]) and report["code_file"].endswith(".txt")
    assert "pob_code" not in report and "open_from" not in report


def test_card_fixtures_match_the_servers_results(card_results):
    if os.environ.get("EXALT_WRITE_CARD_FIXTURES"):
        for name, data in card_results.items():
            (FIXTURES / f"card-{name}.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for name, data in card_results.items():
        fixture = json.loads((FIXTURES / f"card-{name}.json").read_text(encoding="utf-8"))
        assert _shape(fixture) == _shape(data), (
            f"card-{name}.json no longer matches the server's {name} result; rewrite the fixtures with "
            "EXALT_WRITE_CARD_FIXTURES=1 and check viewer/tests/card.html")


def test_the_card_gets_the_portrait_this_computer_has(card_results, monkeypatch):
    """card_build_links passes the class and ascendancy on to portraits.data_uri (tested in test_portraits.py)."""
    asked = []

    def data_uri(class_name, ascendancy=None, *, base=None):
        asked.append((class_name, ascendancy))
        return "data:image/webp;base64,AAAA" if class_name else None

    monkeypatch.setattr(server.portraits, "data_uri", data_uri)
    build_id = card_results["links"]["build_id"]
    links = _call("card_build_links", {"build_id": build_id, "class_name": "Sorceress", "ascendancy": "Stormweaver"})
    assert links["portrait"] == "data:image/webp;base64,AAAA" and asked == [("Sorceress", "Stormweaver")]
    assert _call("card_build_links", {"build_id": build_id})["portrait"] is None  # an older card: initials


def test_the_card_gets_the_main_skills_icon_this_computer_has(card_results, monkeypatch):
    """card_build_links passes the main skill on to icons.data_uri (tested in test_icons.py)."""
    asked = []

    def data_uri(skill, *, base=None):
        asked.append(skill)
        return "data:image/webp;base64,BBBB" if skill else None

    monkeypatch.setattr(server.icons, "data_uri", data_uri)
    build_id = card_results["links"]["build_id"]
    links = _call("card_build_links", {"build_id": build_id, "class_name": "Sorceress", "skill": "Spark"})
    assert links["skill_icon"] == "data:image/webp;base64,BBBB" and asked == ["Spark"]
    assert _call("card_build_links", {"build_id": build_id})["skill_icon"] is None  # the skill's name alone
    with pytest.raises(AssertionError):  # _call asserts the call worked: a too-long skill name is refused
        _call("card_build_links", {"build_id": build_id, "skill": "x" * 81})
