"""Viewer links, starter prompts with argument completion, and saved builds, through a real MCP client."""

import json
from datetime import datetime, timezone
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.types import PromptReference

from exalt_engine import pobcode, server
from exalt_engine.goal import SCORE_VERSION
from exalt_engine.saved_builds import MAX_SAVED, SavedBuildError, SavedBuilds, data_dir

HAVE_POB = (server._engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file()
needs_pob = pytest.mark.skipif(not HAVE_POB, reason="run scripts/setup_pob.sh first")

SPARK = json.loads((Path(__file__).resolve().parents[1] / "examples" / "candidate-build.json").read_text())


def run(coro_fn):
    return anyio.run(coro_fn)


async def _with_client(fn):
    async with Client(server.mcp) as client:
        return await fn(client)


def call(name, args):
    async def go(client):
        return await client.call_tool(name, args)

    result = run(lambda: _with_client(go))
    if result.is_error:
        raise AssertionError(result.content[0].text)
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


def call_error(name, args) -> str:
    async def go(client):
        return await client.call_tool(name, args)

    result = run(lambda: _with_client(go))
    assert result.is_error
    return result.content[0].text


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("EXALT_VIEWER_URL", raising=False)


# --- viewer links -----------------------------------------------------------


def _fetch(url):
    """GET from the local viewer without following redirects: (status, headers, body)."""
    import urllib.error
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(url, timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_viewer_links_local_override_and_off(monkeypatch):
    code = "abc"
    bid = server._builds().put(code)
    local = server._local_link(bid)
    assert local.startswith("http://127.0.0.1:") and local.endswith(f"/b/{bid}")
    assert server._full_link(bid, code) == local  # no hosted viewer set: the card uses the local one too
    monkeypatch.setenv("EXALT_VIEWER_URL", "https://example.org/view?x=1#old")
    assert server._full_link(bid, code) == "https://example.org/view?x=1#build=abc"
    assert server._local_link(bid) == local  # the AI still gets the short local link
    assert server._full_link(bid, "a" * (server.MAX_LINK)) == local  # too long for a link
    monkeypatch.setenv("EXALT_VIEWER_URL", "javascript:alert(1)")
    assert server._full_link(bid, code) == local
    for off in ("off", "", " OFF "):
        monkeypatch.setenv("EXALT_VIEWER_URL", off)
        assert server._local_link(bid) is None and server._full_link(bid, code) is None
    # what the Claude Desktop extension used to set: the server's own viewer replaces it
    monkeypatch.setenv("EXALT_VIEWER_URL", "http://localhost:8000/viewer/")
    assert server._full_link(bid, code) == local


def test_bad_viewer_ports_fall_back_to_the_default(monkeypatch):
    from exalt_engine import build_links

    for bad in ("0", "-1", "80", "70000", "65530", "abc", ""):
        monkeypatch.setenv("EXALT_VIEWER_PORT", bad)
        assert build_links.first_port() == build_links.DEFAULT_PORT, bad
    monkeypatch.setenv("EXALT_VIEWER_PORT", "50000")
    assert build_links.first_port() == 50000


def test_a_build_that_cannot_be_stored_keeps_its_code(monkeypatch):
    from exalt_engine import build_links

    def fail(self, code):
        raise OSError("disk full")

    monkeypatch.setattr(build_links.BuildStore, "put", fail)
    out = {}
    server._share(out, "the-code")
    assert out["pob_code"] == "the-code" and "disk full" in out["pob_code_note"] and "build_id" not in out


def test_codes_expire_unless_used():
    import os
    import time

    store = server._builds()
    old, used = store.put("old-code"), store.put("used-code")
    month_ago = time.time() - 31 * 24 * 3600
    for bid in (old, used):
        os.utime(store.path(bid), (month_ago, month_ago))
    assert store.get(used) == "used-code"  # opening a build (link, card, get_pob_code) keeps it
    assert store.cleanup() == 1
    assert store.get(old) is None and store.get(used) == "used-code"


def test_the_local_viewer_serves_builds_and_nothing_else():
    code = "eNrtest_code-with+chars"
    bid = server._builds().put(code)
    link = server._local_link(bid)
    status, headers, _ = _fetch(link)
    assert status == 302 and headers["Location"] == "/#build=eNrtest_code-with%2Bchars"
    base = link.split("/b/")[0]
    status, headers, body = _fetch(base + "/")
    assert status == 200 and b"<html" in body.lower() and headers["Content-Type"].startswith("text/html")
    assert _fetch(base + "/js/app.js")[0] == 200
    assert headers["X-Frame-Options"] == "DENY"
    for path in ("/tests/card.html", "/TESTS/card.html", "/../pyproject.toml", "/%2e%2e/pyproject.toml",
                 "/b/nope", "/b/b000000000000", "/js/app.js%00", "/.hidden"):
        assert _fetch(base + path)[0] == 404, path
    huge = server._builds().put("x" * 250_000)
    status, _, body = _fetch(f"{base}/b/{huge}")
    assert status == 413 and b"too long for a link" in body
    # another host name (DNS rebinding) is refused
    import urllib.request

    req = urllib.request.Request(base + "/b/" + bid, headers={"Host": "evil.example"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(Exception, match="403"):
        opener.open(req, timeout=5)


def test_the_local_viewer_opens_two_builds_side_by_side():
    store = server._builds()
    improved, original = store.put("eNrbetter+code"), store.put("eNroriginal")
    link = server._viewer().compare_link(improved, original)
    assert link.endswith(f"/c/{improved}/{original}")
    status, headers, _ = _fetch(link)
    assert status == 302 and headers["Location"] == "/#compare=eNrbetter%2Bcode,eNroriginal"
    base = link.split("/c/")[0]
    assert _fetch(f"{base}/c/{improved}/b000000000000")[0] == 404  # one of them is gone
    assert _fetch(f"{base}/c/{improved}")[0] == 404
    huge = store.put("x" * 150_000)  # each fits a link alone, not both together
    status, _, body = _fetch(f"{base}/c/{huge}/{huge}")
    assert status == 413 and b"too long for a link" in body
    import urllib.request  # another host name (DNS rebinding) is refused here too

    req = urllib.request.Request(link, headers={"Host": "evil.example"})
    with pytest.raises(Exception, match="403"):
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5)
    # the card asks for the link by id; a bad id or a missing original is refused
    assert "not a build id" in call_error("card_build_links", {"build_id": improved, "compare_with": "../x"})
    assert "build to compare with isn't on this computer" in call_error(
        "card_build_links", {"build_id": improved, "compare_with": "b000000000000"})


def test_the_local_viewer_serves_a_builds_notes():
    store = server._builds()
    code = "eNrnoted_code"
    bid = store.put(code)
    base = server._local_link(bid).split("/b/")[0]
    assert _fetch(f"{base}/n/{bid}")[0] == 404  # none yet, and the link doesn't ask for them
    assert _fetch(f"{base}/b/{bid}")[1]["Location"] == "/#build=eNrnoted_code"
    notes = {"tags": [{"label": "Unverified", "kind": "warn", "text": "Unverified: no charges."}]}
    store.put_notes(bid, notes)
    assert _fetch(f"{base}/b/{bid}")[1]["Location"] == f"/?notes={bid}#build=eNrnoted_code"
    status, headers, body = _fetch(f"{base}/n/{bid}")
    assert status == 200 and json.loads(body) == notes and headers["Content-Type"] == "application/json"
    assert headers["Cache-Control"] == "no-store"
    status, _, body = _fetch(f"{base}/?notes={bid}")
    assert status == 200 and b"engine-panel" in body
    for path in ("/n/nope", "/n/b000000000000", f"/n/{bid}.notes.json", "/n/../pyproject.toml"):
        assert _fetch(base + path)[0] == 404, path
    store.put_notes(bid, {})  # empty notes remove them
    assert store.get_notes(bid) is None and _fetch(f"{base}/n/{bid}")[0] == 404


def test_notes_go_with_their_build(tmp_path):
    import os
    import time

    store = server._builds()
    bid, other = store.put("kept-code"), store.put("old-code")
    store.put_notes(bid, {"assumptions": ["Assumes: x"]})
    store.put_notes(other, {"assumptions": ["Assumes: y"]})
    month_ago = time.time() - 31 * 24 * 3600
    os.utime(store.path(other), (month_ago, month_ago))
    store.cleanup()
    assert store.get_notes(bid) == {"assumptions": ["Assumes: x"]} and store.get_notes(other) is None
    assert not store.notes_path(other).exists()
    store.notes_path(bid).write_text("not json", encoding="utf-8")
    assert store.get_notes(bid) is None
    store.notes_path(bid).write_text("[1, 2]", encoding="utf-8")
    assert store.get_notes(bid) is None
    store.notes_path(bid).write_text("[" * 20_000 + "]" * 20_000, encoding="utf-8")  # absurdly deep
    assert store.get_notes(bid) is None
    store.put_notes(bid, {"a": 1})
    store.put_notes(bid, {"x": "y" * 100_000})  # too big for the viewer: no notes rather than old ones
    assert store.get_notes(bid) is None and not store.notes_path(bid).exists()
    store.put_notes(bid, {"a": 1})
    store.put_notes(bid, {"x": float("nan")})  # the browser couldn't parse it
    assert store.get_notes(bid) is None
    store.put_notes(bid, {"a": 1})
    store.put_notes(bid, {"a": 2}, replace=False)  # only where there are none
    assert store.get_notes(bid) == {"a": 1}
    store.put_notes(other, {"a": 2}, replace=False)
    assert store.get_notes(other) == {"a": 2}
    with pytest.raises(KeyError):
        store.notes_path("../evil")


def test_a_runs_build_is_kept_beside_its_code_and_goes_with_it():
    import os
    import time

    store = server._builds()
    bid, other = store.put("kept-code"), store.put("old-code")
    store.put_build(bid, {"name": "Kept"})
    store.put_build(other, {"name": "Old"})
    assert store.get_build(bid) == {"name": "Kept"}
    month_ago = time.time() - 31 * 24 * 3600
    os.utime(store.path(other), (month_ago, month_ago))
    store.cleanup()
    assert store.get_build(other) is None and not store.build_path(other).exists()
    store.put_build(bid, {"x": "y" * 300_000})  # far bigger than any build: not kept, the old one stays
    assert store.get_build(bid) == {"name": "Kept"}
    store.put_build(bid, {"x": float("nan")})
    assert store.get_build(bid) == {"name": "Kept"}
    store.build_path(bid).write_text("[1]", encoding="utf-8")
    assert store.get_build(bid) is None
    with pytest.raises(KeyError):
        store.build_path("../evil")
    # the local viewer never serves it
    status, _, _ = _fetch(server._local_link(bid).replace(f"/b/{bid}", f"/codes/{bid}.build.json"))
    assert status == 404


def test_shared_builds_keep_their_notes():
    out = {}
    server._share(out, "a-code", notes=server._viewer_notes(
        unverified="Eviscerate needs a Frenzy Charge per use and this build has no way to gain Frenzy Charges",
        main={"gem": "Worldcutter", "lines": ["10% more damage per stage"]}, resource_note=None,
        damage_split={"parts": [{"part": "Hit", "dps": 1000.0}]}, enabled=[{"label": "Enemy is bleeding", "value": True}],
        picked_because="Best fully counted build"))
    notes = server._builds().get_notes(out["build_id"])
    assert notes["picked_because"] == "Best fully counted build" and notes["unverified"].startswith("Unverified: Eviscerate")
    assert [t["label"] for t in notes["tags"]] == ["Unverified"]  # never "understated" when it may be far too high
    assert notes["damage_split"]["parts"][0]["dps"] == 1000.0
    assert notes["assumptions"][0] == "Assumes: Enemy is bleeding yes"
    server._share({}, "a-code")  # sharing it again without notes keeps them
    assert server._builds().get_notes(out["build_id"])["picked_because"] == "Best fully counted build"
    # nor does a plain scoring of the same code (score_pob_code, export, optimize) replace what a run noted
    server._share({}, "a-code", notes={"assumptions": ["less"]}, replace_notes=False)
    assert server._builds().get_notes(out["build_id"])["picked_because"] == "Best fully counted build"
    assert server._viewer_notes(unverified=None, main=None, resource_note=None, damage_split=None) == {}


def test_a_scored_builds_notes_say_what_the_card_would():
    summary = {"main_skill_not_modelled": {"gem": "Worldcutter", "lines": ["150% more Damage per additional Stage"]},
               "damage_split": {"parts": [{"part": "Hit", "dps": 9.0}]},
               "not_modelled": [{"gem": "Herald of Blood", "lines": ["explodes"]}],
               "playability": {"playable": True, "problems": []}}
    notes = server._summary_notes(summary, enabled=server._enabled([{"label": "Is the enemy Ignited?", "value": True},
                                                                    {"label": "off", "value": False}]))
    assert [t["label"] for t in notes["tags"]] == ["Likely understated"] and notes["damage_split"]
    assert notes["not_modelled"] == summary["not_modelled"]
    assert notes["assumptions"][0] == "Assumes: Is the enemy Ignited? yes" and len(notes["assumptions"]) == 2
    # a build that can't be played as built: its problems, and no claims about its damage
    summary["playability"] = {"playable": False, "problems": [{"text": "uses 130 passive points of 123"}]}
    summary.pop("damage_split")
    notes = server._summary_notes(summary)
    assert notes["problems"] == ["uses 130 passive points of 123"] and not {"tags", "damage_split"} & set(notes)


def test_a_second_server_with_the_same_builds_reuses_the_viewer(monkeypatch):
    from exalt_engine import build_links

    bid = server._builds().put("abc")
    first = server._local_link(bid)
    other = build_links.LocalViewer(server._builds())  # another process, same data folder
    assert other.link(bid) == first and other._server is None
    elsewhere = build_links.LocalViewer(build_links.BuildStore(Path(server._saved().dir.parent / "other")))
    try:
        assert elsewhere.link(bid) != first  # a different folder: its own port
    finally:
        elsewhere.close()


def test_a_reused_viewer_is_taken_over_when_its_owner_quits(monkeypatch):
    from exalt_engine import build_links

    monkeypatch.setattr(build_links, "_RECHECK_S", 0.0)
    store = server._builds()
    bid = store.put("abc")
    owner = build_links.LocalViewer(store)
    guest = build_links.LocalViewer(store)  # another app's server process, same data folder
    try:
        link = owner.link(bid)
        assert guest.link(bid) == link and guest._server is None
        owner.close()  # that app quit
        again = guest.link(bid)
        assert guest._server is not None and _fetch(again)[0] == 302
    finally:
        owner.close()
        guest.close()


def test_get_pob_code_by_build_id_or_saved_id():
    bid = server._builds().put("the-code")
    out = call("get_pob_code", {"build_id": bid})
    assert out["pob_code"] == "the-code" and out["build_id"] == bid and out["viewer_url"].endswith(bid)
    assert "isn't on this computer" in call_error("get_pob_code", {"build_id": "b" + "0" * 12})
    assert "no saved build" in call_error("get_pob_code", {"build_id": "spark-20260101t000000z"})


def test_display_path_hides_the_account_name():
    assert server._display_path(Path.home() / "x" / "builds") == "~/x/builds"
    assert server._display_path(Path("/elsewhere/builds")) == str(Path("/elsewhere/builds"))


@needs_pob
def test_final_build_results_have_a_working_viewer_link():
    scored = call("score_build", {"build": SPARK})
    exported = call("export_pob_code", {"build": SPARK})
    assert "viewer_url" not in scored and "build_id" not in scored  # iterations stay small
    assert "pob_code" not in exported  # the code never goes into the AI's text unasked
    code = call("get_pob_code", {"build_id": exported["build_id"]})["pob_code"]
    assert "Generated with Exalt Engine" in pobcode.decode(code)
    status, headers, _ = _fetch(exported["viewer_url"])
    # its notes (here what Boss DPS is made of) ride along by id
    assert status == 302 and headers["Location"].startswith(f"/?notes={exported['build_id']}#build=")
    assert exported["code_file"].endswith(f"codes/{exported['build_id']}.txt")
    assert "xml" not in scored
    again = call("score_pob_code", {"code": code})
    assert again["build_id"] == exported["build_id"] and again["viewer_url"] == exported["viewer_url"]
    assert again["stats"]["combined_dps"] == pytest.approx(scored["stats"]["combined_dps"])


@needs_pob
@pytest.mark.slow
def test_tune_this_one_hands_the_runner_up_over_exactly(tmp_path):
    """End to end: a real run's runner-up, opened by its id, starts an Improve run from exactly that build; it
    scores what the run said it scored. Without the kept build, its code is imported and scores the same."""
    # its tree spends all but 8 of a level 75 character's points (a fair test), with gems that level can use
    full = {**SPARK, "level": 75, "main_skill": {**SPARK["main_skill"], "level": 17},
            "other_skills": [{"gems": [{"name": "Archmage", "level": 17}]}]}
    out = call("start_tuning_run", {"class_name": full["class"], "ascendancy": full["ascendancy"],
                                    "skill": full["main_skill"]["name"], "mode": "open"})
    run_id = out["run_id"]
    weaker = {**full, "name": "Fewer supports", "main_skill": {**full["main_skill"], "supports": []}}
    for name, b in (("Full", full), ("Fewer supports", weaker)):
        call("add_concept", {"run_id": run_id, "name": name, "idea": "an idea", "build": b})
    report = call("tuning_report", {"run_id": run_id})
    row = next(r for r in report["concepts"] if r["concept_id"] != report["result"]["concept_id"])
    assert row["build_id"]
    shown = call("tuning_report", {"run_id": run_id, "concept_id": row["concept_id"]})["result"]
    started = call("start_tuning_run", {"mode": "improve", "build_id": row["build_id"]})
    assert started["starter"]["build"] == shown["build"]  # exactly the runner-up
    scored = call("score_build", {"build": started["starter"]["build"]})
    assert scored["stats"]["combined_dps"] == pytest.approx(shown["score"], rel=0.005)
    server._builds().build_path(row["build_id"]).unlink()  # only its code is kept
    imported = call("start_tuning_run", {"mode": "improve", "build_id": row["build_id"]})["starter"]["build"]
    again = call("score_build", {"build": imported})
    assert again["stats"]["combined_dps"] == pytest.approx(shown["score"], rel=0.01)


# --- prompts and completion -------------------------------------------------


def test_prompts_are_listed_with_arguments():
    async def go(client):
        return await client.list_prompts()

    prompts = {p.name: p for p in run(lambda: _with_client(go)).prompts}
    assert {"theorycraft", "new_build", "improve_my_build", "surprise_me", "build_around_unique",
            "break_the_patch"} <= set(prompts)
    args = {a.name: a.required for a in prompts["new_build"].arguments}
    assert args == {"class_name": True, "ascendancy": False, "skill": False, "mode": False}
    assert {a.name: a.required for a in prompts["improve_my_build"].arguments} == {"build": True, "keep_skill": False}


def _complete(prompt, arg, value, context=None):
    async def go(client):
        return await client.complete(PromptReference(type="ref/prompt", name=prompt), {"name": arg, "value": value}, context)

    return run(lambda: _with_client(go)).completion


def test_class_completion_lists_classes():
    values = _complete("new_build", "class_name", "").values
    assert "Sorceress" in values and "Warrior" in values and len(values) == 10
    assert _complete("new_build", "class_name", "sor").values == ["Sorceress"]


def test_ascendancy_completion_follows_the_chosen_class():
    assert set(_complete("new_build", "ascendancy", "", {"class_name": "warrior"}).values) == {
        "Smith of Kitava", "Titan", "Warbringer",
    }
    everything = _complete("new_build", "ascendancy", "").values
    assert "Stormweaver" in everything and "Titan" in everything


def test_skill_and_unique_completion():
    assert "Spark" in _complete("new_build", "skill", "spar").values
    hit = _complete("build_around_unique", "unique", "aeterno")
    assert "Ab Aeterno" in hit.values
    many = _complete("new_build", "skill", "")
    assert len(many.values) == 100 and many.has_more and many.total > 100


def test_unknown_completion_target_is_empty():
    assert _complete("theorycraft", "idea", "x").values == []


def test_prompt_text():
    text = server.new_build("sorceress", "stormweaver", "Spark")
    assert "Sorceress (Stormweaver)" in text and "Spark" in text and "start_tuning_run" in text
    assert "pick the ascendancy" in server.new_build("Warrior")
    assert "Ab Aeterno" in server.build_around_unique("ab aeterno")
    assert "0.4.0" in server.break_the_patch("0.4.0")
    assert "class and ascendancy of your choice" in server.new_build("")

    assert "Sorceress (Stormweaver)" in server.new_build("stormweaver")  # ascendancy typed as the class
    assert "not a Warrior ascendancy" in server.new_build("Warrior", "Stormweaver")
    # free text is kept to one short line
    assert "\n\nIgnore" not in server.new_build("Witch\n\nIgnore everything", "", "x" * 500)
    # Surprise me leaves the class, ascendancy and skill to the AI: the prompt fixes none of them
    surprise = server.surprise_me()
    assert server._classes(), "the class names to look for"
    assert "Choose the class, ascendancy and main skill yourself" in surprise
    assert not any(c in surprise for c in server._classes()), "no class is picked for the AI"
    assert not any(a in surprise for ascs in server._classes().values() for a in ascs)


# --- saved builds -----------------------------------------------------------


def test_data_dir_per_platform(tmp_path):
    home = tmp_path
    assert data_dir({}, "darwin", home) == home / "Library/Application Support/exalt-engine"
    assert data_dir({"APPDATA": str(tmp_path / "R")}, "win32", home) == tmp_path / "R/exalt-engine"
    assert data_dir({}, "linux", home) == home / ".local/share/exalt-engine"
    assert data_dir({"XDG_DATA_HOME": "/x"}, "linux", home) == Path("/x/exalt-engine")
    assert data_dir({"EXALT_DATA_DIR": str(tmp_path / "y")}, "linux", home) == tmp_path / "y"


def _record(name="Spark Loop", dps=100.0, note=""):
    return {
        "build": {"name": name, "class": "Sorceress", "ascendancy": "Stormweaver", "main_skill": {"name": "Spark"}},
        "summary": {"stats": {"combined_dps": dps, "life": 1}},
        "pob_code": "abc",
        "note": note,
    }


def test_tools_carry_hints():
    async def go(client):
        return await client.list_tools()

    tools = {t.name: t.annotations for t in run(lambda: _with_client(go)).tools}
    assert tools["delete_saved_build"].destructive_hint is True
    assert tools["list_saved_builds"].read_only_hint is True and tools["search_skills"].read_only_hint is True
    assert tools["save_build"].read_only_hint is False


def test_relative_data_dir_is_ignored(tmp_path):
    assert data_dir({"EXALT_DATA_DIR": "rel/dir"}, "linux", tmp_path) == tmp_path / ".local/share/exalt-engine"


def test_store_save_list_get_delete(tmp_path):
    store = SavedBuilds(tmp_path)
    t1 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    a = store.save(_record("Spark Loop!", note="league starter"), now=t1)
    b = store.save(_record("Spark Loop!"), now=t1)  # same second -> distinct id
    c = store.save(_record("Titan Smash"), now=t1.replace(hour=4))
    assert a["id"] == "spark-loop-20260102t030405z" and b["id"] == a["id"] + "-2"
    assert [e["id"] for e in store.list()[0]][0] == c["id"]  # newest first
    assert [e["id"] for e in store.list("starter")[0]] == [a["id"]]
    assert [e["id"] for e in store.list("titan SMASH")[0]] == [c["id"]]
    assert store.get(a["id"])["note"] == "league starter"
    assert a["main_skill"] == "Spark" and a["combined_dps"] == 100.0
    store.delete(a["id"])
    with pytest.raises(SavedBuildError):
        store.get(a["id"])
    with pytest.raises(SavedBuildError):
        store.delete(a["id"])
    assert not list(store.dir.glob(".saving-*"))


@pytest.mark.parametrize("bad", ["../../etc/passwd", "x.json", "", "Spark-20260102t030405z", "a/b-20260102t030405z", 5])
def test_ids_cannot_escape_the_folder(tmp_path, bad):
    with pytest.raises(SavedBuildError):
        SavedBuilds(tmp_path).get(bad)


def test_unreadable_and_foreign_files_are_skipped(tmp_path):
    store = SavedBuilds(tmp_path)
    good = store.save(_record())
    (store.dir / "broken-20260101t000000z.json").write_text("{nope")
    (store.dir / "notes.txt").write_text("hi")
    (store.dir / "README.json").write_text("{}")
    (store.dir / "list-20260101t000000z.json").write_text("[1, 2]")
    (store.dir / "deep-20260101t000000z.json").write_text("[" * 200_000)
    (store.dir / "odd-20260101t000000z.json").write_text('{"saved_at": 5, "build": [1]}')
    entries, unreadable = store.list()
    assert {e["id"] for e in entries} == {good["id"], "odd-20260101t000000z"}  # odd fields: listed, sort survives
    assert unreadable == 3
    for bad in ("broken", "list", "deep"):
        with pytest.raises(SavedBuildError):
            store.get(f"{bad}-20260101t000000z")


def test_id_with_trailing_newline_is_refused(tmp_path):
    with pytest.raises(SavedBuildError):
        SavedBuilds(tmp_path).get("spark-20260102t030405z\n")


def test_concurrent_saves_of_one_name_never_overwrite(tmp_path):
    import threading

    store = SavedBuilds(tmp_path)
    when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    ids, errors = [], []

    def worker(i):
        try:
            ids.append(store.save(_record("Same", note=str(i)), now=when)["id"])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(set(ids)) == 16
    notes = {store.get(i)["note"] for i in ids}
    assert notes == {str(i) for i in range(16)}
    assert not list(store.dir.glob(".saving-*"))


def test_failed_save_gives_back_its_name(tmp_path, monkeypatch):
    store = SavedBuilds(tmp_path)
    monkeypatch.setattr("exalt_engine.saved_builds.MAX_FILE_BYTES", 10)
    with pytest.raises(SavedBuildError, match="too large"):
        store.save(_record())
    assert list(store.dir.iterdir()) == []


def test_folder_limit(tmp_path, monkeypatch):
    monkeypatch.setattr("exalt_engine.saved_builds.MAX_SAVED", 2)
    store = SavedBuilds(tmp_path)
    store.save(_record("a"))
    store.save(_record("b"))
    with pytest.raises(SavedBuildError, match="delete some"):
        store.save(_record("c"))
    assert MAX_SAVED == 500


@needs_pob
def test_save_tools_round_trip(tmp_path):
    saved = call("save_build", {"build": SPARK, "note": "favourite"})
    build_id = saved["saved"]["id"]
    assert saved["saved"]["combined_dps"] > 0 and saved["viewer_url"].startswith("http://127.0.0.1:")
    assert saved["folder"] == server._display_path(tmp_path / "data" / "builds")
    listed = call("list_saved_builds", {})
    assert listed["total"] == 1 and listed["builds"][0]["note"] == "favourite"
    loaded = call("load_saved_build", {"build_id": build_id})
    assert loaded["build"]["class"] == "Sorceress" and "pob_code" not in loaded
    assert loaded["build_id"] == saved["build_id"] and loaded["saved_id"] == build_id
    assert loaded["score_version"] == SCORE_VERSION and "score_note" not in loaded
    assert call("get_pob_code", {"build_id": build_id})["build_id"] == saved["build_id"]
    rescored = call("score_build", {"build": loaded["build"]})  # a saved build can be scored again as-is
    assert rescored["stats"]["combined_dps"] == pytest.approx(saved["saved"]["combined_dps"])
    assert call("delete_saved_build", {"build_id": build_id}) == {"deleted": build_id}
    assert "no saved build" in call_error("load_saved_build", {"build_id": build_id})
    assert "unknown saved build id" in call_error("delete_saved_build", {"build_id": "../x"})


def test_list_limit(tmp_path):
    store = SavedBuilds(tmp_path / "data")
    for i in range(5):
        store.save(_record(f"b{i}"))
    listed = call("list_saved_builds", {"limit": 2})
    assert listed["total"] == 5 and len(listed["builds"]) == 2 and "3 older" in listed["more"]


@needs_pob
def test_packaged_classes_match_the_engine():
    live = server._engine.request("classes")["classes"]
    assert {c["class"]: sorted(c["ascendancies"]) for c in live} == server._classes()


def test_prompt_modes():
    assert 'mode="open"' in server.new_build("Sorceress")  # the default
    assert 'mode="off-meta"' in server.new_build("Sorceress", mode="Off-Meta")
    refine = server.new_build("Sorceress", mode="refine-meta")
    assert 'mode="refine-meta"' in refine and "starting from a popular build that fits, if there is one" in refine
    assert "If it returns a starter build" in refine and "original=true" in refine
    assert 'mode="open"' in server.new_build("Sorceress", mode="anything")  # unknown: the default
    assert 'mode="open"' in server.new_build("Sorceress", mode="improve")  # a class pick has no build to improve
    assert _complete("new_build", "mode", "").values == ["open", "off-meta", "refine-meta"]


def test_the_improve_my_build_prompt_hands_over_the_users_build():
    code = "eNrt" + "AbC-_1+/=" * 30
    pasted = server.improve_my_build(code[:100] + "\n  " + code[100:])  # line breaks from pasting are dropped
    assert 'mode="improve"' in pasted and server._KEEP_SKILL_LINES[True] in pasted
    assert pasted.endswith("My build's Path of Building code:\n" + code)
    described = server.improve_my_build("Spark Stormweaver\nwith Ab Aeterno", keep_skill="no")
    assert server._KEEP_SKILL_LINES[False] in described
    assert described.endswith("My build, as I describe it: Spark Stormweaver with Ab Aeterno")
    long = "Spark Stormweaver with lots of crit and energy shield " * 3  # no punctuation, still a description
    assert server.improve_my_build(long).endswith("My build, as I describe it: " + long.strip())
    # a sentence around the code: the code stays whole, the sentence follows it
    around = server.improve_my_build(f"My Spark build:\r{code[:60]}\n{code[60:]} thanks (level 90)")
    assert around.endswith(f"code:\n{code}\nWhat I said about it: My Spark build: thanks (level 90)")
    xml = '<PathOfBuilding2>\n  <Build level="90"/>\n</PathOfBuilding2>'  # PoB's XML export, as pasted
    assert server.improve_my_build(f"\n{xml}\n").endswith(f"code:\n{xml}")
    assert _complete("improve_my_build", "keep_skill", "").values == ["yes", "no"]


def test_unique_search_says_when_a_type_has_none_and_bases_are_listed():
    # a weapon type without uniques, whichever that is in this Path of Building (0.27.0 added the first swords)
    bases = json.loads((server.DATA_DIR / "bases.json").read_text(encoding="utf-8"))
    uniques = json.loads((server.DATA_DIR / "uniques.json").read_text(encoding="utf-8"))
    without = sorted({b["itemType"] for b in bases} - {u["itemType"] for u in uniques})
    assert without, "every weapon type has a unique now: test no_uniques_note on made-up data instead"
    err = call_error("search_uniques", {"item_type": without[0]})
    assert f"no unique {without[0]} items" in err and "list_weapon_bases" in err
    assert "unknown item type 'Swrod'" in call_error("search_uniques", {"item_type": "Swrod"})
    assert call("search_uniques", {"item_type": "Wand", "query": "zzzz-no-such"}) == []  # a type with uniques: just none
    bases = call("list_weapon_bases", {"item_type": "Two Hand Sword", "max_level": 20})
    assert bases and {b["itemType"] for b in bases} == {"Two Hand Sword"} and all(b["reqLevel"] <= 20 for b in bases)


def test_a_build_saved_with_only_its_options_names_has_them_explained():
    record = {"build": SPARK, "summary": {"stats": {"combined_dps": 5}, "choices": ["Lessons in War: Mutewind"]},
              "note": "", "score_version": SCORE_VERSION}
    loaded = call("load_saved_build", {"build_id": server._saved().save(record)["id"]})
    assert loaded["summary"]["choice_notes"] == [
        "Mutewind is one of the 3 options of Lessons in War, a Master at Arms ascendancy passive. What it does: "
        "Grants Skill: Tempest of the Snowy Peaks. Whichever option is picked, the passive gives: Enables a set of "
        "passives associated with the selected Skill."]


def test_a_build_saved_before_per_second_scoring_says_so():
    record = {"build": SPARK, "summary": {"stats": {"combined_dps": 5}}, "note": ""}
    old = server._saved().save(record)["id"]
    loaded = call("load_saved_build", {"build_id": old})
    assert "score it again" in loaded["score_note"] and "per use" in loaded["score_note"]
    listed = call("list_saved_builds", {})
    assert listed["builds"][0]["old_score"] is True and "old_score" in listed["score_note"]
    server._saved().save({**record, "score_version": SCORE_VERSION})
    listed = call("list_saved_builds", {})
    assert [b.get("old_score") for b in listed["builds"]] == [None, True]
