"""The Start wizard: four steps on a card (or as questions in the chat), answers that come back as the same plan the
prompts give, and a pasted Path of Building code that is kept on this computer and passed on by its id."""

import json
import os
import re
from pathlib import Path

import anyio
import pytest
from mcp import Client

from exalt_engine import metagame, server
from exalt_engine.build_links import valid_id

from test_build_card import _AppsSupport

ROOT = Path(__file__).resolve().parents[1]
CARD = Path(server.__file__).with_name("start_card.html")
FIXTURES = ROOT / "viewer" / "tests" / "fixtures"
SAMPLE_CODE = (ROOT / "examples" / "sample-pob-code.txt").read_text()


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("EXALT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("EXALT_VIEWER_URL", raising=False)
    monkeypatch.setattr(server, "_meta_availability", lambda: metagame.Availability(None, "no meta snapshot", "missing"))


def _client(fn, apps=False):
    async def go():
        async with Client(server.mcp, extensions=[_AppsSupport()] if apps else None) as client:
            return await fn(client)

    return anyio.run(go)


def call(args, apps=False, error=False):
    result = _client(lambda c: c.call_tool("start_wizard", args), apps)
    if error:
        assert result.is_error, result.content[0].text
        return result.content[0].text
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


# --- the steps ------------------------------------------------------------------------------------------------


def test_the_steps_are_on_a_card_or_asked_in_the_chat():
    with_card = call({}, apps=True)
    plain = call({})
    assert with_card["steps"] == plain["steps"]
    assert "on the card" in with_card["how"] and "don't ask these questions in the chat" in with_card["how"]
    assert server._WIZARD_MESSAGE in with_card["how"] and "plan_id" in with_card["how"]
    assert "don't answer them yourself" in with_card["how"]
    assert "one message at a time" in plain["how"] and "call start_wizard with the answers" in plain["how"]
    assert "Never fill in an answer the user didn't give" in plain["how"]
    steps = {s["id"]: s for s in plain["steps"]}
    assert [s["step"] for s in plain["steps"]] == [1, 2, 2, 3, 3, 4, 4]
    assert [o["value"] for o in steps["what"]["options"]] == ["new", "improve", "surprise"]
    classes = {c["name"]: c["ascendancies"] for c in steps["class"]["classes"]}
    assert "Stormweaver" in classes["Sorceress"] and len(classes) == 10
    assert [o["value"] for o in steps["keep_skill"]["options"]] == [True, False]
    modes = {o["value"]: o for o in steps["mode"]["options"]}
    assert list(modes) == ["open", "off-meta", "refine-meta"]
    # without poe.ninja data, the two modes that need it say so
    assert "needs" not in modes["open"] and "poe.ninja" in modes["off-meta"]["needs"] and modes["refine-meta"]["needs"]


def test_with_poe_ninja_data_no_mode_needs_anything(monkeypatch):
    monkeypatch.setattr(server, "_meta_availability", lambda: metagame.Availability({"builds": []}, None, "ok"))
    modes = {s["id"]: s for s in call({})["steps"]}["mode"]["options"]
    assert not any("needs" in o for o in modes)
    assert "mode_note" not in call({"what": "new", "class_name": "Monk", "mode": "off-meta"})


# --- the plan: the same text the prompts give -------------------------------------------------------------------


def test_a_new_build_gets_the_new_build_prompts_plan():
    out = call({"what": "new", "class_name": "sorceress", "ascendancy": "stormweaver", "skill": "spark",
                "mode": "off-meta"})
    assert out["wizard"] == "plan"
    assert out["plan"] == server.new_build("Sorceress", "Stormweaver", "Spark", "off-meta")
    assert out["call"] == {"what": "new", "class_name": "Sorceress", "ascendancy": "Stormweaver", "skill": "Spark",
                           "mode": "off-meta"}
    assert out["chosen"] == "a new Sorceress build (Stormweaver), around Spark, something few people play"
    assert out["mode_note"] == server._WIZARD_NO_DATA
    assert "Follow the plan now" in out["next"]
    # left to the AI
    out = call({"what": "new", "class_name": "Warrior"})
    assert out["plan"] == server.new_build("Warrior", "", "", "open") and "mode_note" not in out
    assert out["call"] == {"what": "new", "class_name": "Warrior", "mode": "open"}
    assert out["chosen"] == ("a new Warrior build (ascendancy left to the AI), main skill left to the AI, "
                             "strongest build, meta or not")
    # an ascendancy given as the class
    assert call({"what": "new", "class_name": "titan"})["call"]["ascendancy"] == "Titan"


@pytest.mark.parametrize("mode", ["open", "off-meta", "refine-meta"])
def test_every_kind_of_build_has_its_mode_line(mode):
    plan = call({"what": "new", "class_name": "Monk", "mode": mode})["plan"]
    assert server._MODE_LINES[mode] in plan and server._LOOP in plan


# --- with the card, only the player's choices on it start a run ---------------------------------------------------


def _choose(args):
    async def go(client):
        chosen = await client.call_tool("start_card_choose", args)
        assert not chosen.is_error, chosen.content[0].text
        chosen = json.loads(chosen.content[0].text)
        again = await client.call_tool("start_wizard", chosen["call"])
        return chosen, json.loads(again.content[0].text)

    return _client(go, apps=True)


def test_when_the_card_doesnt_show_the_ai_can_ask_in_the_chat():
    # Apps that say they show cards sometimes don't draw this one (ChatGPT and Claude Desktop, at times): the first
    # reply, the one the AI acts on, tells the user how to say so or get the card again, and carries the chat
    # questions and the no_card route.
    how = call({}, apps=True)["how"]
    first_line, rest = how.split("Then stop and wait", 1)
    assert "if no card shows they can say so and you'll ask here" in first_line
    assert "\"show the card\" brings it back" in first_line
    assert "While the card shows, don't ask these questions in the chat" in rest
    assert "If they ask for the card again, call start_wizard with no answers again for a fresh one" in rest
    assert call({}, apps=True) == call({}, apps=True)  # each call is a fresh card with the same steps
    fallback = rest.split("If the user says there's no card, or answers the steps in the chat instead, ", 1)[1]
    # the questions come under that condition only, so apps that draw the card still wait
    assert fallback == ("then and only then carry on in the chat: ask " + server._WIZARD_QUESTIONS + " Then call "
                        "start_wizard with their answers and no_card=true, and follow the plan it returns. "
                        "Never fill in an answer the user didn't give.")
    assert call({})["how"] == "Ask " + server._WIZARD_QUESTIONS + (  # the same questions as without the card
        " Then call start_wizard with the answers and follow the plan it returns. Never fill in an answer the user "
        "didn't give.")
    # the tool's own words agree: what may come with no_card=true, which covers answers typed in the chat
    params = {t.name: t for t in _client(lambda c: c.list_tools()).tools}["start_wizard"].input_schema["properties"]
    assert "or with no_card=true when the card isn't showing" in params["what"]["description"]
    assert "or answers the steps in the chat themselves" in params["no_card"]["description"]
    error = call({"what": "surprise"}, apps=True, error=True)
    assert "If they say the card isn't showing, or answered the steps in the chat" in error and "no_card=true" in error
    # and that route gives the plan, with the user's answers only
    plan = call({"what": "new", "class_name": "Monk", "no_card": True}, apps=True)
    assert plan == call({"what": "new", "class_name": "Monk"})


def test_in_the_chat_the_steps_come_one_at_a_time_or_all_at_once():
    # Asked in the chat, the steps guide the player one by one, asking only what their answers still need; a player
    # who knows what they want can answer everything in one line.
    q = server._WIZARD_QUESTIONS
    assert q.startswith("these questions one message at a time")
    assert "start with the first, then ask only the steps its answer needs" in q
    assert "Surprise me goes straight to the last step" in q
    assert "say once that they can also answer everything in one line" in q
    assert "When a reply answers several questions, don't ask those again: ask only what's still missing" in q
    for how in (call({})["how"], call({}, apps=True)["how"]):
        assert q in how and "Never fill in an answer the user didn't give" in how
    # the example's answers are ones the steps offer
    steps = {s["id"]: s for s in call({})["steps"]}
    assert "Monk" in {c["name"] for c in steps["class"]["classes"]}
    assert any(o["label"].lower().startswith("strongest") for o in steps["mode"]["options"])


def test_with_the_card_the_ai_cant_answer_the_steps_itself():
    text = call({"what": "surprise"}, apps=True, error=True)
    assert "the user picks on the card" in text and "call start_wizard with no answers" in text
    assert "If they already told you what they want, skip the wizard" in text
    assert "picks on the card" in call({"what": "new", "class_name": "Monk"}, apps=True, error=True)
    # without the card, the AI asks and passes the user's answers; so with it, when the user says it isn't showing
    assert call({"what": "surprise"})["wizard"] == "plan"
    assert "no_card=true" in text and call({"what": "surprise", "no_card": True}, apps=True)["wizard"] == "plan"


def test_the_cards_choices_come_back_to_the_ai_by_plan_id():
    chosen, again = _choose({"what": "new", "class_name": "sorceress", "ascendancy": "stormweaver", "skill": "spark",
                             "mode": "off-meta"})
    assert re.fullmatch(r"w[0-9a-f]{12}", chosen["call"]["plan_id"]) and list(chosen["call"]) == ["plan_id"]
    assert chosen["plan"] == server.new_build("Sorceress", "Stormweaver", "Spark", "off-meta")
    assert again == chosen  # the same plan, for the AI
    # a pasted code is kept here as with the chat's answers
    chosen, again = _choose({"what": "improve", "build": "it feels slow:\n" + SAMPLE_CODE.strip()})
    assert "build_id" in chosen["plan"] and again["plan"] == chosen["plan"]
    assert "What I said about it: it feels slow:" in chosen["plan"]
    # the card's checks are the same
    assert _client(lambda c: c.call_tool("start_card_choose", {"what": "new", "class_name": "Nope"}), apps=True).is_error


def test_the_kept_plan_isnt_changed_by_what_results_carry(monkeypatch):
    monkeypatch.setattr(server.updates, "notice", lambda name=None: {"version": "9.9.9", "text": "Exalt Engine 9.9.9 is out."})
    monkeypatch.setattr(server, "_update_told", True)  # (told already: no update_note)
    chosen, again = _choose({"what": "surprise"})
    kept = server._WIZARD_PLANS[chosen["call"]["plan_id"]][1]
    assert again["update"]["version"] == "9.9.9" and "update" not in kept


def test_a_plan_id_that_isnt_here_is_refused(monkeypatch):
    for pid in ("w0123456789ab", "nope", "W0123456789AB"):
        assert "isn't on this server" in call({"plan_id": pid}, apps=True, error=True)
    assert "at most 20" in call({"plan_id": "w" + "0" * 40}, apps=True, error=True)
    chosen, _ = _choose({"what": "surprise"})
    pid = chosen["call"]["plan_id"]
    made, plan = server._WIZARD_PLANS[pid]
    monkeypatch.setitem(server._WIZARD_PLANS, pid, (made - server._WIZARD_PLAN_S - 1, plan))
    assert "over an hour ago" in call({"plan_id": pid}, apps=True, error=True)


def test_surprise_me_gets_its_prompts_plan():
    out = call({"what": "surprise", "class_name": "ignored"})
    assert out["plan"] == server.surprise_me() and out["call"] == {"what": "surprise"}


def test_wrong_answers_say_whats_wrong():
    assert "needs a class" in call({"what": "new"}, error=True)
    text = call({"what": "new", "class_name": "Necromancer"}, error=True)
    assert "isn't a class" in text and "Sorceress" in text
    text = call({"what": "new", "class_name": "Warrior", "ascendancy": "Stormweaver"}, error=True)
    assert "Stormweaver isn't a Warrior ascendancy" in text and "Titan" in text
    assert "one of them" in call({"what": "improve"}, error=True)
    assert "one of them" in call({"what": "improve", "build": "   "}, error=True)


# --- improve: the user's build --------------------------------------------------------------------------------


def test_a_described_build_is_passed_on_as_text():
    out = call({"what": "improve", "build": "Spark Stormweaver,\nlevel 80, with Archmage", "keep_skill": False})
    assert out["plan"] == server.improve_my_build("Spark Stormweaver, level 80, with Archmage", "no")
    assert out["call"] == {"what": "improve", "build": "Spark Stormweaver, level 80, with Archmage",
                           "keep_skill": False}
    assert out["chosen"] == "improve my build (as I described it), change anything"


def test_a_pasted_code_is_kept_here_and_passed_on_by_its_id():
    pasted = "here it is, it feels slow:\n" + SAMPLE_CODE.strip() + "\n"
    out = call({"what": "improve", "build": pasted})
    bid = out["call"]["build_id"]
    assert valid_id(bid) and server._builds().get(bid) == SAMPLE_CODE.strip()
    assert out["call"] == {"what": "improve", "build_id": bid, "notes": "here it is, it feels slow:", "keep_skill": True}
    assert SAMPLE_CODE.strip() not in out["plan"] and SAMPLE_CODE.strip()[:40] not in json.dumps(out["call"])
    assert f'pass build_id="{bid}" to start_tuning_run' in out["plan"] and f'Pass build_id="{bid}"' in out["plan"]
    # the improve line no longer says to pass a code or write the build: only the id
    assert "pass it as original_build" not in out["plan"] and "pob_code," not in out["plan"]
    assert server._KEEP_SKILL_LINES[True] in out["plan"]
    assert out["plan"].endswith("What I said about it: here it is, it feels slow:")
    assert out["chosen"] == f"improve my build (kept as {bid}), keep my main skill"
    # the card's message names the call; making it again gives the same plan, notes and all
    again = call(out["call"])
    assert again["plan"] == out["plan"] and again["call"] == out["call"]
    # both, or an id that isn't here
    assert "one of them" in call({"what": "improve", "build": pasted, "build_id": bid}, error=True)
    assert "isn't on this computer" in call({"what": "improve", "build_id": "b0123456789ab"}, error=True)
    assert "isn't on this computer" in call({"what": "improve", "build_id": "nope"}, error=True)


@pytest.mark.parametrize("after", ["it feels slow", "I think it's slow", "ok"])
def test_a_note_on_the_line_after_the_code_isnt_glued_onto_it(after):
    out = call({"what": "improve", "build": SAMPLE_CODE.strip() + "\n" + after})
    assert server._builds().get(out["call"]["build_id"]) == SAMPLE_CODE.strip()
    assert out["call"]["notes"] == after


@pytest.mark.parametrize("label", ["pob=", "PoB:"])
def test_a_label_glued_onto_the_code_is_set_apart(label):
    out = call({"what": "improve", "build": label + SAMPLE_CODE.strip()})
    assert server._builds().get(out["call"]["build_id"]) == SAMPLE_CODE.strip() and out["call"]["notes"] == label


def test_a_long_note_is_kept_whole_and_a_long_paste_is_quick():
    import time

    note = " ".join(["it feels slow on bosses"] * 40)[:990]
    out = call({"what": "improve", "build": SAMPLE_CODE.strip() + "\n" + note})
    assert out["call"]["notes"] == note and out["plan"].endswith(note)
    # a long paste (words, then a code wrapped in lines) is found quickly
    wrapped = "\n".join(re.findall(".{1,76}", SAMPLE_CODE.strip()))
    began = time.monotonic()
    bid, _ = server._wizard_keep_code("a " * 50_000 + wrapped)
    assert server._builds().get(bid) == SAMPLE_CODE.strip() and time.monotonic() - began < 2


def test_something_that_only_looks_like_a_code_is_refused():
    text = call({"what": "improve", "build": "A" * 300}, error=True)
    assert "isn't a Path of Building code" in text and "describe the build" in text


def test_a_pob_xml_export_is_kept_too():
    xml = '<?xml version="1.0"?>\n<PathOfBuilding2><Build level="90"/></PathOfBuilding2>'
    out = call({"what": "improve", "build": xml})
    assert server._builds().get(out["call"]["build_id"]).startswith("<?xml")
    text = call({"what": "improve", "build": "<PathOfBuilding2><Build level="}, error=True)
    assert "XML can't be read" in text


def test_a_skill_path_of_building_doesnt_know_is_refused():
    text = call({"what": "new", "class_name": "Sorceress", "skill": "Sprak"}, error=True)
    assert "isn't a skill Path of Building knows" in text and "Spark" in text


def test_the_id_starts_an_improve_run_from_that_build(monkeypatch):
    bid = call({"what": "improve", "build": SAMPLE_CODE})["call"]["build_id"]
    result = _client(lambda c: c.call_tool("start_tuning_run", {"mode": "improve", "build_id": bid}))
    assert not result.is_error, result.content[0].text
    out = json.loads(result.content[0].text)
    # kept only as its code (no run's build saved with it), so it's imported from the code
    assert out["request"]["original"]["source"] == "code" and out["starter"]["build"]["main_skill"]["name"] == "Spark"


# --- how apps find it -------------------------------------------------------------------------------------------


def test_the_card_is_offered_and_bound_to_the_wizard():
    async def go(client):
        tools = (await client.list_tools()).tools
        read = await client.read_resource(server.START_CARD_URI)
        old = await client.read_resource("ui://exalt-engine/start-card-0123456789ab.html")
        return tools, read, old

    tools, read, old = _client(go)
    ui = {t.name: (t.meta or {}).get("ui") or {} for t in tools}
    assert {n for n, u in ui.items() if u.get("resourceUri") == server.START_CARD_URI} == {
        "start_wizard", "start_card_data", "start_card_choose"}
    assert ui["start_card_data"].get("visibility") == ["app"] and "visibility" not in ui["start_wizard"]
    assert ui["start_card_choose"].get("visibility") == ["app"]  # the AI can't make the player's choices
    assert read.contents[0].mime_type == "text/html;profile=mcp-app"
    assert read.contents[0].text == CARD.read_text(encoding="utf-8") == old.contents[0].text
    assert re.fullmatch(r"ui://exalt-engine/start-card-[0-9a-f]{12}\.html", server.START_CARD_URI)


def test_the_card_gets_portraits_and_skill_names(monkeypatch):
    seen = []
    monkeypatch.setattr(server.portraits, "data_uri",
                        lambda c, a=None: seen.append((c, a)) or ("data:image/webp;base64,AAAA" if c == "Monk" else None))

    async def go(client):
        first = await client.call_tool("start_card_data", {})
        monk = await client.call_tool("start_card_data", {"class_name": "monk"})
        wrong = await client.call_tool("start_card_data", {"class_name": "Nope"})
        return first, monk, wrong

    first, monk, wrong = _client(go, apps=True)
    data = json.loads(first.content[0].text)
    assert data["portraits"]["Monk"] == "data:image/webp;base64,AAAA" and data["portraits"]["Witch"] is None
    assert "Spark" in data["skills"] and data["skills"] == sorted(data["skills"])
    monk = json.loads(monk.content[0].text)
    assert monk["class_name"] == "Monk" and {"Invoker", "Acolyte of Chayula"} <= set(monk["portraits"])
    assert ("Monk", "Invoker") in seen and wrong.is_error


def test_the_card_loads_nothing_from_outside():
    html = CARD.read_text(encoding="utf-8")
    assert not re.search(r"""<(script|link|img|iframe)[^>]+(src|href)\s*=""", html, re.I)
    assert not re.search(r"""@import|url\(|image-set|fetch\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|"""
                         r"""new Image|new Worker|import\(|<form|<object|<embed|<source|\.href\s*=|"""
                         r"""setAttribute\(\s*['"](src|href|srcset)|window\.open""", html)
    assert re.findall(r"\.src\s*=\s*([^;]+);", html) == ["uri"]  # only after safePortrait checked it
    assert "const uri = safePortrait(picture);" in html
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "eval(" not in html
    assert "2026-01-26" in html and "(c) Grinding Gear Games" in html
    assert f"const MESSAGE = '{server._WIZARD_MESSAGE}';" in html  # the message the AI is told to expect


def test_the_ai_is_told_when_to_open_it_and_players_have_a_prompt():
    assert "call start_wizard with no answers" in server.INSTRUCTIONS and "Never fill in an answer the user didn't give" in \
        server.INSTRUCTIONS and "said what they want, don't use it: start the run" in server.INSTRUCTIONS
    assert ("if the user says the card isn't showing, ask its questions in the chat and pass no_card=true; to show "
            "the card again, call it again" in " ".join(server.INSTRUCTIONS.split()))
    # AI apps may cut the end off long instructions, so what to do with a request that names nothing comes first
    start = " ".join(server.INSTRUCTIONS[:800].split())
    assert '"make me a strong build"' in start and "call start_wizard with no answers before anything else" in start
    assert "Skip it and start the run if they named any of these or a kind of build" in start
    assert "asked for a surprise, left the choice to you, or have been through the wizard." in start
    tools = {t.name: " ".join(t.description.split()) for t in _client(lambda c: c.list_tools()).tools}
    said = tools["start_tuning_run"]
    assert "call start_wizard first; not when they asked for a surprise, left the choice to you or have been" in said
    assert '("make me a strong build")' in tools["start_wizard"]
    prompts = {p.name: p for p in _client(lambda c: c.list_prompts()).prompts}
    assert prompts["start_here"].title == "Start here (guided)" and not prompts["start_here"].arguments
    assert "call start_wizard" in server.start_here()


def test_card_fixtures_match_the_servers_results(monkeypatch):
    monkeypatch.setattr(server.updates, "status", lambda name: {"line": "Exalt Engine 0.1.4, up to date"})  # any version
    monkeypatch.setattr(server.secrets, "token_hex", lambda n: "0123456789ab"[:2 * n])  # a fixed plan_id
    choose = _client(lambda c: c.call_tool("start_card_choose", {
        "what": "new", "class_name": "Sorceress", "ascendancy": "Stormweaver", "skill": "Spark"}), apps=True)
    results = {"steps": call({}, apps=True), "plan": json.loads(choose.content[0].text)}
    if os.environ.get("EXALT_WRITE_CARD_FIXTURES"):
        for name, data in results.items():
            (FIXTURES / f"start-{name}.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for name, data in results.items():
        fixture = json.loads((FIXTURES / f"start-{name}.json").read_text(encoding="utf-8"))
        assert fixture == data, (f"start-{name}.json no longer matches the server's result; rewrite it with "
                                 "EXALT_WRITE_CARD_FIXTURES=1 and check viewer/tests/start_card.html")


def test_the_card_links_to_the_local_start_page(monkeypatch):
    import urllib.request

    def start_url():
        return json.loads(_client(lambda c: c.call_tool("start_card_data", {}), apps=True).content[0].text)["start_url"]

    try:
        url = start_url()
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+/start\.html", url)
        with urllib.request.urlopen(url, timeout=10) as page:  # the prompt builder, on this computer
            assert page.status == 200 and b"Start a build" in page.read()
        # a hosted viewer set for build links: still this computer's copy (it has the skill icons)
        monkeypatch.setenv("EXALT_VIEWER_URL", "https://example.com/viewer/")
        assert start_url() == url
        monkeypatch.setenv("EXALT_VIEWER_URL", "off")
        assert start_url() is None
    finally:
        server._close_viewers()
