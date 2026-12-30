"""The exalt-engine command and how the engine finds Path of Building and LuaJIT."""

import io
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from exalt_engine import entry, pob


def test_version_text_names_pob_commit():
    text = entry.version_text()
    assert text.startswith("exalt-engine ")
    pins = (Path(__file__).parent.parent / "scripts" / "pins.env").read_text(encoding="utf-8")
    commit = re.search(r"^POB_COMMIT=([0-9a-f]{40})$", pins, re.M).group(1)
    assert f"Path of Building PoE2 {commit[:12]}" in text


def test_unknown_command_exits_2(capsys):
    with pytest.raises(SystemExit) as exc:
        entry.main(["bogus"])
    assert exc.value.code == 2
    assert "Unknown command: bogus" in capsys.readouterr().err


def test_help(capsys):
    with pytest.raises(SystemExit) as exc:
        entry.main(["--help"])
    assert exc.value.code == 0
    assert "exalt-engine setup" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--list", "--dry-run", "--remove", "--print-config", "--help"])
def test_setup_modes_that_change_nothing_skip_engine_check(monkeypatch, flag):
    from exalt_engine import setup_clients

    monkeypatch.setattr(setup_clients, "main", lambda argv: 0)
    monkeypatch.setattr(entry, "check", lambda: pytest.fail("engine check should not run"))
    with pytest.raises(SystemExit) as exc:
        entry.main(["setup", flag])
    assert exc.value.code == 0


def test_setup_runs_engine_check_after_success(monkeypatch):
    from exalt_engine import setup_clients

    calls = []
    monkeypatch.setattr(setup_clients, "main", lambda argv: calls.append(("setup", argv)) or 0)
    monkeypatch.setattr(entry, "check", lambda: calls.append(("check",)) or 0)
    with pytest.raises(SystemExit) as exc:
        entry.main(["setup", "--client", "cursor"])
    assert exc.value.code == 0
    assert calls == [("setup", ["--client", "cursor"]), ("check",)]


@pytest.mark.parametrize("argv,checked", [
    (["--client", "claude-desktop"], False),
    (["--client=claude-desktop", "--pin"], False),
    (["--client", "claude-desktop", "--client", "cursor"], True),
    (["--pin"], True),
])
def test_setup_for_claude_desktop_alone_skips_engine_check(monkeypatch, argv, checked):
    from exalt_engine import setup_clients

    calls = []
    monkeypatch.setattr(setup_clients, "main", lambda argv: 0)
    monkeypatch.setattr(entry, "check", lambda: calls.append("check") or 0)
    with pytest.raises(SystemExit):
        entry.main(["setup", *argv])
    assert calls == (["check"] if checked else [])


def test_setup_failure_skips_engine_check(monkeypatch):
    from exalt_engine import setup_clients

    monkeypatch.setattr(setup_clients, "main", lambda argv: 1)
    monkeypatch.setattr(entry, "check", lambda: pytest.fail("engine check should not run"))
    with pytest.raises(SystemExit) as exc:
        entry.main(["setup"])
    assert exc.value.code == 1


# -- where the engine looks for Path of Building and LuaJIT --------------------


def _fake_bundle(tmp_path, monkeypatch, *, luajit=True):
    bundled_pob = tmp_path / "_pob"
    (bundled_pob / "src").mkdir(parents=True)
    (bundled_pob / "src" / "HeadlessWrapper.lua").write_text("-- fake")
    bundled_luajit = tmp_path / "_bin" / "luajit"
    if luajit:
        bundled_luajit.parent.mkdir()
        bundled_luajit.write_text("#!/bin/sh\n")
        bundled_luajit.chmod(0o644)  # as if an installer dropped the executable bit
    monkeypatch.setattr(pob, "BUNDLED_POB", bundled_pob)
    monkeypatch.setattr(pob, "BUNDLED_LUAJIT", bundled_luajit)
    monkeypatch.delenv("EXALT_POB_DIR", raising=False)
    monkeypatch.delenv("EXALT_LUAJIT", raising=False)
    return bundled_pob, bundled_luajit


def test_bundled_pob_and_luajit_are_preferred(tmp_path, monkeypatch):
    bundled_pob, bundled_luajit = _fake_bundle(tmp_path, monkeypatch)
    engine = pob.PobEngine()
    assert engine.pob_dir == bundled_pob.resolve()
    assert engine.luajit == str(bundled_luajit)


@pytest.mark.skipif(pob.sys.platform == "win32", reason="POSIX permissions")
def test_bundled_luajit_gets_executable_bit(tmp_path, monkeypatch):
    _, bundled_luajit = _fake_bundle(tmp_path, monkeypatch)
    pob.PobEngine()
    assert bundled_luajit.stat().st_mode & 0o111


def test_env_overrides_bundle(tmp_path, monkeypatch):
    _fake_bundle(tmp_path, monkeypatch)
    monkeypatch.setenv("EXALT_POB_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("EXALT_LUAJIT", "/opt/luajit")
    engine = pob.PobEngine()
    assert engine.pob_dir == (tmp_path / "elsewhere").resolve()
    assert engine.luajit == "/opt/luajit"


def test_without_bundle_falls_back_to_vendor_and_path(tmp_path, monkeypatch):
    monkeypatch.setattr(pob, "BUNDLED_POB", tmp_path / "missing")
    monkeypatch.setattr(pob, "BUNDLED_LUAJIT", tmp_path / "missing" / "luajit")
    monkeypatch.setattr(pob, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.delenv("EXALT_POB_DIR", raising=False)
    monkeypatch.delenv("EXALT_LUAJIT", raising=False)
    engine = pob.PobEngine()
    assert engine.pob_dir == (tmp_path / "repo" / "vendor" / "PathOfBuilding-PoE2").resolve()
    assert engine.luajit == "luajit"

    built = tmp_path / "repo" / "vendor" / "luajit" / "bin" / "luajit"
    built.parent.mkdir(parents=True)
    built.write_text("")
    assert pob.PobEngine().luajit == str(built)


def test_symlinked_pob_dir_points_lua_path_at_this_package(tmp_path):
    """LUA_PATH is relative to <PoB>/src, which the OS reaches through the symlink's target:
    the relative path must be computed from there, not from the link's own location."""
    real = tmp_path / "real" / "pob"
    (real / "src").mkdir(parents=True)
    link = tmp_path / "some" / "deeper" / "link"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")
    engine = pob.PobEngine(pob_dir=link)
    assert engine.pob_dir == real.resolve()
    first = engine.lua_env()["LUA_PATH"].split(";")[0]
    assert first.endswith(os.sep + "?.lua")
    seen_from_src = Path(os.path.realpath(real / "src")) / first[: -len(os.sep + "?.lua")]
    assert Path(os.path.realpath(seen_from_src)) == pob.LUA_DIR


INTEL, APPLE = b"\xcf\xfa\xed\xfe\x07\x00\x00\x01", b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01"


@pytest.mark.parametrize("platform,program,chip,slow", [
    ("darwin", INTEL, "1\n", True),  # an Intel LuaJIT on an Apple chip
    ("darwin", APPLE, "1\n", False),
    ("darwin", b"\xca\xfe\xba\xbe\x00\x00\x00\x02", "1\n", False),  # for both
    ("darwin", INTEL, "", False),  # an Intel Mac doesn't know hw.optional.arm64
    ("darwin", b"", "1\n", False),
    ("linux", INTEL, "1\n", False),
])
def test_an_intel_engine_on_an_apple_chip(monkeypatch, tmp_path, platform, program, chip, slow):
    luajit = tmp_path / "luajit"
    luajit.write_bytes(program + b"...")
    monkeypatch.setattr(pob.sys, "platform", platform)
    monkeypatch.setattr(pob.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=chip))
    # not the wheel's: installing another Python wouldn't help
    note = pob.translated_note(str(luajit))
    assert bool(note) is slow and (not slow or (str(luajit) in note and "uv python" not in note))
    assert pob.translated_note(str(tmp_path / "none")) is None
    # the wheel's: the same Python for this chip (uv takes the newest it has, so an older one wouldn't be picked)
    monkeypatch.setattr(pob, "BUNDLED_LUAJIT", luajit)
    monkeypatch.setattr(pob.sys, "version_info", (3, 14, 2))
    note = pob.translated_note(str(luajit))
    assert bool(note) is slow and (not slow or "uv python install cpython-3.14-macos-aarch64\n" in note)


def test_no_sysctl_is_no_warning(monkeypatch):
    def missing(*a, **k):
        raise FileNotFoundError

    monkeypatch.setattr(pob.subprocess, "run", missing)
    assert pob._apple_chip() is False


@pytest.mark.parametrize("slow", [True, False])
def test_check_and_the_servers_log_say_the_engine_is_slow(monkeypatch, caplog, slow):
    from exalt_engine import server

    class Engine:
        luajit = "the engine's own"
        request = staticmethod(lambda op: {"classes": [1, 2]})
        close = staticmethod(lambda: None)

    monkeypatch.setattr(pob, "PobEngine", Engine)

    def note(path):
        assert path == where_it_is
        return "made for Intel Macs" if slow else None

    where_it_is = Engine.luajit
    monkeypatch.setattr(pob, "translated_note", note)
    out = io.StringIO()
    assert entry.check(out) == 0  # it works, so setup and check still succeed
    assert ("made for Intel Macs" in out.getvalue()) is slow

    where_it_is = server._engine.luajit
    monkeypatch.setattr(server, "translated_note", note)
    for where, name in ((server.portraits, "ensure_in_background"), (server.icons, "ensure_in_background"),
                        (server.updates, "ensure_in_background"), (server, "_start_viewer"), (server.mcp, "run")):
        monkeypatch.setattr(where, name, lambda *a, **k: None)
    monkeypatch.setattr(server.logging, "basicConfig", lambda **k: None)
    with caplog.at_level("WARNING", logger="exalt_engine"):
        server.serve()
    assert any("made for Intel Macs" in r.message for r in caplog.records) is slow
