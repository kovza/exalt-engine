"""The viewer's "Start a build" page copies the server's workflow text; they must not drift apart."""

import re
from pathlib import Path

from exalt_engine.server import (_CODE_PIECE, _KEEP_SKILL_LINES, _LOOP, _MODE_LINES, _OWN_CODE, _OWN_DESCRIBED,
                                 _OWN_NOTES, _SURPRISE, _XML_STARTS,
                                 surprise_me)

START_JS = Path(__file__).resolve().parent.parent / "viewer" / "js" / "start.js"


def _js_constant(source: str, name: str) -> str:
    block = re.search(rf"const {name} =\s*((?:'(?:[^'\\]|\\.)*'\s*\+?\s*)+);", source)
    assert block, f"{name} not found in start.js"
    parts = re.findall(r"'((?:[^'\\]|\\.)*)'", block.group(1))
    escapes = {"n": "\n", "t": "\t", "'": "'", '"': '"', "\\": "\\"}
    return "".join(re.sub(r"\\(.)", lambda m: escapes.get(m.group(1), m.group(1)), p) for p in parts)


def test_start_page_uses_the_servers_workflow_text():
    assert _js_constant(START_JS.read_text(encoding="utf-8"), "LOOP") == _LOOP


def test_start_page_uses_the_servers_mode_lines():
    source = START_JS.read_text(encoding="utf-8")
    js = {"off-meta": "MODE_OFF_META", "open": "MODE_OPEN", "refine-meta": "MODE_REFINE_META",
          "improve": "MODE_IMPROVE"}
    assert set(js) == set(_MODE_LINES)
    for mode, name in js.items():
        assert _js_constant(source, name) == _MODE_LINES[mode], mode


def test_start_page_improves_a_build_in_the_servers_words():
    # "Improve a specific build": what may change, and how the user's build is handed over
    source = START_JS.read_text(encoding="utf-8")
    assert _js_constant(source, "KEEP_SKILL_YES") == _KEEP_SKILL_LINES[True]
    assert _js_constant(source, "KEEP_SKILL_NO") == _KEEP_SKILL_LINES[False]
    assert _js_constant(source, "OWN_CODE") == _OWN_CODE
    assert _js_constant(source, "OWN_DESCRIBED") == _OWN_DESCRIBED
    assert _js_constant(source, "OWN_NOTES") == _OWN_NOTES
    # the same rule tells a pasted code from a description
    assert re.search(rf"const CODE_PIECE = {_CODE_PIECE};", source)
    xml = re.search(r"const XML_STARTS = \[([^\]]*)\];", source)
    assert xml and tuple(re.findall(r"'([^']*)'", xml.group(1))) == _XML_STARTS


def test_start_page_surprises_in_the_servers_words():
    assert _js_constant(START_JS.read_text(encoding="utf-8"), "SURPRISE") == _SURPRISE
    assert _SURPRISE in surprise_me()
