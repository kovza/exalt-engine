"""scripts/make_desktop_extension.py: the Claude Desktop extension that runs an installed copy of a checkout."""

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import make_desktop_extension as mde  # noqa: E402

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the local Claude Desktop copy is for macOS and Linux")


def test_bundle_has_a_manifest_and_a_launcher(tmp_path):
    out = mde.build_bundle(tmp_path / "x.mcpb")
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["manifest.json", "server/launch.sh"]
        m = json.loads(z.read("manifest.json"))
        launcher = z.read("server/launch.sh").decode()
    assert m["manifest_version"] == "0.3" and m["name"] == "exalt-engine-local"
    assert m["version"] == mde.version() != "0.0.0"
    cfg = m["server"]["mcp_config"]
    assert m["server"]["entry_point"] == "server/launch.sh" and cfg["command"] == "/bin/sh"
    assert cfg["args"] == ["${__dirname}/server/launch.sh"]  # nothing from the checkout, no personal paths
    assert "env" not in cfg and "user_config" not in m  # build links use the server's own viewer
    assert launcher == mde.LAUNCHER and str(Path.home()) not in json.dumps(m) + launcher


def test_copy_dir_matches_the_launcher(tmp_path):
    assert mde.copy_dir("darwin", {}, tmp_path) == tmp_path / "Library/Application Support/exalt-engine/local-copy"
    assert mde.copy_dir("linux", {}, tmp_path) == tmp_path / ".local/share/exalt-engine/local-copy"
    assert mde.copy_dir("linux", {"XDG_DATA_HOME": "/x"}, tmp_path) == Path("/x/exalt-engine/local-copy")
    assert '"$HOME/Library/Application Support/exalt-engine/local-copy"' in mde.LAUNCHER
    assert '"${XDG_DATA_HOME:-$HOME/.local/share}/exalt-engine/local-copy"' in mde.LAUNCHER


def _launch(tmp_path, home):
    script = tmp_path / "launch.sh"
    script.write_text(mde.LAUNCHER)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    return subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, timeout=30, env=env)


@posix_only
def test_launcher_runs_the_copy_or_says_what_is_wrong(tmp_path):
    assert subprocess.run(["/bin/sh", "-n", "-c", mde.LAUNCHER]).returncode == 0
    home = tmp_path / "home"
    r = _launch(tmp_path, home)
    assert r.returncode == 1 and "no installed copy" in r.stderr

    base = mde.copy_dir(sys.platform, {}, home)
    exe = base / "venv" / "bin" / "exalt-engine"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho started\n")
    exe.chmod(0o644)
    r = _launch(tmp_path, home)
    assert r.returncode == 1 and "can't be run" in r.stderr and "no installed copy" not in r.stderr
    exe.chmod(0o755)
    r = _launch(tmp_path, home)  # the venv's Python is gone (e.g. uninstalled)
    assert r.returncode == 1 and "can't be run" in r.stderr
    (exe.parent / "python").write_text("")
    (exe.parent / "python").chmod(0o755)
    r = _launch(tmp_path, home)
    assert r.returncode == 0 and r.stdout == "started\n"
    exe.write_text('#!/bin/sh\necho "check=$EXALT_UPDATE_CHECK"\n')
    r = _launch(tmp_path, home)  # the copy never says a newer version is on PyPI
    assert r.returncode == 0 and r.stdout == "check=off\n"


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read any folder")
def test_launcher_calls_a_blocked_folder_a_permission_problem(tmp_path):
    home = tmp_path / "home"
    base = mde.copy_dir(sys.platform, {}, home)
    base.mkdir(parents=True)
    base.chmod(0)
    try:
        r = _launch(tmp_path, home)
    finally:
        base.chmod(0o755)
    assert r.returncode == 1 and "permission problem" in r.stderr and "missing" in r.stderr


@posix_only
def test_hooks_are_added_once_and_foreign_hooks_are_left_alone(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    hooks = tmp_path / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "post-merge").write_text("#!/bin/sh\necho mine\n")
    notes = mde.install_hooks(tmp_path)
    assert (hooks / "post-commit").read_text() == mde.HOOK and os.access(hooks / "post-commit", os.X_OK)
    assert (hooks / "post-merge").read_text() == "#!/bin/sh\necho mine\n"
    assert any("left" in n and "post-merge" in n for n in notes)
    assert mde.install_hooks(tmp_path)[0].startswith("hook:")  # ours is replaced, not refused
    assert subprocess.run(["/bin/sh", "-n", "-c", mde.HOOK]).returncode == 0
    assert "= main ]" in mde.HOOK and "--refresh-only" in mde.HOOK and "nohup" in mde.HOOK
    assert {p.name for p in hooks.iterdir() if mde.HOOK_MARKER in p.read_text()} == set(mde.HOOKS) - {"post-merge"}


def test_the_copy_must_use_its_own_path_of_building():
    good = {"pob": "/c/_pob", "bundled_pob": "/c/_pob", "pob_present": True, "luajit": "/c/_bin/luajit",
            "bundled_luajit": "/c/_bin/luajit"}
    assert mde.bundled_ok(good)
    # the fallback to a vendor/ folder next to the package still lies inside the copy's folder: not good enough
    assert not mde.bundled_ok({**good, "pob": "/c/venv/lib/python3.12/vendor/PathOfBuilding-PoE2"})
    assert not mde.bundled_ok({**good, "pob_present": False})
    assert not mde.bundled_ok({**good, "luajit": "luajit"})


@posix_only  # the tool refuses Windows; os.kill(pid, 0) means something else there
def test_lock_is_taken_once_and_a_dead_holder_is_replaced(tmp_path):
    lock = tmp_path / ".refreshing"
    assert mde._take_lock(lock) and lock.read_text() == str(os.getpid())
    assert not mde._take_lock(lock)  # held by a live process (this one)
    lock.write_text("999999999")  # a pid that doesn't exist
    assert mde._take_lock(lock)


@posix_only  # the tool refuses Windows; os.kill(pid, 0) means something else there
def test_a_refresh_asked_for_meanwhile_runs_again(tmp_path, monkeypatch):
    project = tmp_path / "p"
    for rel in ("vendor/PathOfBuilding-PoE2/src/HeadlessWrapper.lua", "vendor/luajit/bin/luajit"):
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text("")
    dest = tmp_path / "copy"
    monkeypatch.setattr(mde, "find_uv", lambda: "uv")
    runs = []

    def fake_install(uv, project_, dest_, quiet):
        runs.append(1)
        if len(runs) == 1:  # a hook fires while the first install runs
            assert mde.refresh(project_, dest_) is None
        return {"commit": f"c{len(runs)}"}

    monkeypatch.setattr(mde, "_install", fake_install)
    assert mde.refresh(project, dest) == {"commit": "c2"} and len(runs) == 2
    assert not (dest / ".refreshing").exists() and not (dest / ".refresh-again").exists()


def test_script_refuses_a_folder_without_the_project(tmp_path, capsys):
    assert mde.main(["--project", str(tmp_path), "--out", str(tmp_path / "x.mcpb")]) == 1
    assert not (tmp_path / "x.mcpb").exists()
    assert "has no pyproject.toml" in capsys.readouterr().err


@posix_only
def test_a_refresh_never_touches_the_install_a_server_is_running(tmp_path, monkeypatch):
    # An early Worldcutter attempt failed because a commit's refresh replaced the files of the copy
    # Claude Desktop was running. Installs now go side by side and venv/ is switched in one step.
    dest = tmp_path / "copy"
    legacy = dest / "venv" / "bin"
    legacy.mkdir(parents=True)
    (legacy / "python").write_text("old")  # a copy from before versioned installs

    first = mde._new_version_dir(dest, "c1")
    (first / "venv" / "bin").mkdir(parents=True)
    moved = mde._switch(dest, first / "venv")
    assert (moved / "venv" / "bin" / "python").read_text() == "old"
    assert (dest / "venv").is_symlink() and (dest / "venv").resolve() == (first / "venv").resolve()
    assert not Path(os.readlink(dest / "venv")).is_absolute()  # the folder can move with its links intact

    second = mde._new_version_dir(dest, "c2")
    (second / "venv" / "bin").mkdir(parents=True)
    third = mde._new_version_dir(dest, "c3")
    assert second != third
    mde._switch(dest, second / "venv")
    assert (dest / "venv").resolve() == (second / "venv").resolve()

    running = f"{first}/venv/bin/python {dest}/venv/bin/exalt-engine\n"  # a server started from c1
    monkeypatch.setattr(mde, "_running_commands", lambda: running)
    assert set(mde._prune(dest, keep={second, None})) == {moved, third}
    assert first.is_dir() and second.is_dir()
    # a server from before versioned installs still runs: its moved folder stays
    old_server = f"{dest}/venv/bin/python {dest}/venv/bin/exalt-engine\n"
    keep_old = mde._new_version_dir(dest, "old")
    monkeypatch.setattr(mde, "_running_commands", lambda: old_server + running.replace(str(first), str(second)))
    assert mde._prune(dest, keep={second}) == [first] and keep_old.is_dir()
    monkeypatch.setattr(mde, "_running_commands", lambda: running.replace(str(first), str(second)))
    assert mde._prune(dest, keep={second}) == [keep_old]  # new servers also start through venv/: not "old"
    monkeypatch.setattr(mde, "_running_commands", lambda: None)  # can't tell what runs: delete nothing
    stray = mde._new_version_dir(dest, "c4")
    assert mde._prune(dest, keep={second}) == [] and stray.is_dir()
    monkeypatch.setattr(mde, "_running_commands", lambda: "")
    assert mde._prune(dest, keep={second}) == [stray]
