"""The pure-Lua stand-in for luautf8 (src/exalt_engine/lua/lua-utf8.lua).

Expected values were cross-checked against the real luautf8 0.3.0 rock.
Skipped when no LuaJIT is available.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from exalt_engine.pob import LUA_DIR, PobEngine

LUAJIT = PobEngine().luajit
pytestmark = pytest.mark.skipif(shutil.which(LUAJIT) is None, reason="LuaJIT not available")

NNBSP = "\\226\\128\\175"  # U+202F narrow no-break space, a common thousands separator

CASES = [
    # (Lua expression, expected printed result)
    ('u.len("héllo")', "5"),
    ('u.reverse("a😀b")', "b😀a"),
    (f'u.reverse("1{NNBSP}234")', "432 1"),
    ('u.sub("日本語テキスト", 2, 3)', "本語"),
    ('u.sub("日本語", -2)', "本語"),
    ('u.sub("abc", 3, 2)', ""),
    (f'select(2, u.find("12{NNBSP}345", "{NNBSP}", 1, 2))', "3"),
    ('u.find("héllo", "l", 1, true)', "3"),
    ('u.find("héllo", "l", 10)', "nil"),
    ('select(2, u.find("ab", "x*", 2))', "1"),  # empty match: end = start - 1
    ('u.match("ab  ,. cd", "[%s%p]*$", 1)', ""),
    ('(u.gsub(u.reverse("1234567"), "(%d%d%d)", "%1,"))', "765,432,1"),
    ('u.next("héllo", 2, 1)', "4"),  # byte 2 starts é (2 bytes); next char starts at byte 4
    ('u.next("héllo", 4, -1)', "2"),
    ('u.next("héllo", 3, -1)', "2"),  # mid-character: back to that character's start
    ('select("#", u.next("a", 1, 1))', "0"),  # off the end: returns nothing
    ('u.char(72, 233, 8239)', "Hé "),
    ('table.concat({u.codepoint("é€", 1, 2)}, ",")', "233,8364"),
]


def run_lua(code: str) -> str:
    script = f'local u = dofile([[{LUA_DIR / "lua-utf8.lua"}]])\n{code}'
    # from a UTF-8 file, not `-e`: Windows passes command-line text through the ANSI code page
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "case.lua"
        path.write_bytes(script.encode("utf-8"))
        out = subprocess.run([LUAJIT, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return out.stdout


@pytest.mark.parametrize(("expr", "expected"), CASES)
def test_lua_utf8(expr, expected):
    assert run_lua(f"io.write(tostring({expr}))") == expected
