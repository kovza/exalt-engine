"""hatch_build.py bundles only PoB's own regular files into release wheels."""

import importlib.util
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture
def hatch_build(monkeypatch):
    # The hook imports hatchling, which only the build environment has.
    for name in ("hatchling", "hatchling.builders", "hatchling.builders.hooks", "hatchling.builders.hooks.plugin"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    interface = types.ModuleType("hatchling.builders.hooks.plugin.interface")
    interface.BuildHookInterface = object
    monkeypatch.setitem(sys.modules, interface.__name__, interface)
    path = Path(__file__).resolve().parent.parent / "hatch_build.py"
    spec = importlib.util.spec_from_file_location("hatch_build_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_constraints_pin_the_build_backend():
    # release.yml builds with --build-constraints scripts/build-constraints.txt --require-hashes,
    # so the backend pyproject.toml asks for must be in there, at the same version.
    tomllib = pytest.importorskip("tomllib")
    root = Path(__file__).resolve().parent.parent
    requires = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["build-system"]["requires"]
    pins = {line.split(" ")[0] for line in (root / "scripts" / "build-constraints.txt").read_text().splitlines()
            if line and not line.startswith(("#", " "))}
    assert requires and set(requires) <= pins


def test_wheels_never_carry_path_of_buildings_art(tmp_path, hatch_build):
    # the portraits' and skill icons' sheets are Grinding Gear Games' art: users' computers download them
    assert not {".zst", ".dds", ".webp", ".png", ".jpg"} & set(hatch_build.POB_SUFFIXES)
    assert ".webp" not in hatch_build.VIEWER_SUFFIXES
    (tmp_path / "src" / "Data" / "Skills").mkdir(parents=True)
    for name in ("gem-icons_64_64_BC1.dds.zst", "act_int.lua", "SkillAssets.lua"):
        (tmp_path / "src" / "Data" / "Skills" / name).write_bytes(b"x")
    files = {rel for _, rel in hatch_build._pob_files(tmp_path)}
    assert files == {"src/Data/Skills/act_int.lua", "src/Data/Skills/SkillAssets.lua"}


def test_pob_files_skip_symlinks_and_paths_outside(tmp_path, hatch_build):
    secret = tmp_path / "secret.txt"
    secret.write_text("runner credentials")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "more.lua").write_text("x")
    src = tmp_path / "pob" / "src"
    (src / "Modules").mkdir(parents=True)
    (src / "Modules" / "Calcs.lua").write_text("return 1")
    (src / "Data.json").write_text("{}")
    (src / "art.png").write_bytes(b"\x89PNG")
    (src / "Export").mkdir()
    (src / "Export" / "x.lua").write_text("x")
    (src / ".git").mkdir()
    (src / ".git" / "config.txt").write_text("x")
    try:
        (src / "stolen.lua").symlink_to(secret)
        (src / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")

    rels = [rel for _, rel in hatch_build._pob_files(src, {"Export"})]
    assert rels == ["Data.json", "Modules/Calcs.lua"]


def test_every_wheel_carries_the_viewer_without_its_tests(tmp_path, hatch_build, monkeypatch):
    monkeypatch.delenv("EXALT_BUNDLE", raising=False)
    root = Path(__file__).resolve().parent.parent
    hook = hatch_build.BundleHook()
    hook.root, hook.target_name = str(root), "wheel"
    data = {"force_include": {}}
    hook.initialize("standard", data)
    dests = set(data["force_include"].values())
    assert {"exalt_engine/_viewer/index.html", "exalt_engine/_viewer/start.html", "exalt_engine/_viewer/js/app.js",
            "exalt_engine/_viewer/data/tree.json", "exalt_engine/_viewer/NOTICE.txt"} <= dests
    assert not any("/tests/" in d for d in dests)
    assert "pure_python" not in data  # still a pure-Python wheel without EXALT_BUNDLE

    editable = {"force_include": {}}
    hook.initialize("editable", editable)
    assert editable["force_include"] == {}  # editable installs read the checkout's viewer/


def test_wheels_carry_every_viewer_file_and_the_server_knows_its_type(tmp_path, hatch_build, monkeypatch):
    # fonts, icons and the logo too: a file type missing here would leave the local viewer without it
    from exalt_engine import build_links

    monkeypatch.delenv("EXALT_BUNDLE", raising=False)
    root = Path(__file__).resolve().parent.parent
    hook = hatch_build.BundleHook()
    hook.root, hook.target_name = str(root), "wheel"
    data = {"force_include": {}}
    hook.initialize("standard", data)
    dests = set(data["force_include"].values())
    viewer = root / "viewer"
    files = [p.relative_to(viewer).as_posix() for p in viewer.rglob("*")
             if p.is_file() and "tests" not in p.relative_to(viewer).parts and not p.name.startswith(".")]
    assert {"fonts/exo2.woff2", "img/logo-96.jpg", "img/icons/builds.svg"} <= set(files)
    for name in files:
        assert f"exalt_engine/_viewer/{name}" in dests, name
    assert hatch_build.VIEWER_SUFFIXES <= set(build_links._TYPES)


def _fake_checkout(root: Path, with_license: bool = True) -> None:
    (root / "viewer").mkdir(parents=True)
    (root / "viewer" / "index.html").write_text("<!doctype html>")
    pob = root / "vendor" / "PathOfBuilding-PoE2"
    (pob / "src").mkdir(parents=True)
    (pob / "src" / "HeadlessWrapper.lua").write_text("x")
    (pob / "runtime" / "lua").mkdir(parents=True)
    (pob / "runtime" / "lua" / "base64.lua").write_text("x")
    if with_license:
        (pob / "LICENSE.md").write_text("MIT")
    luajit = root / "vendor" / "luajit"
    (luajit / "bin").mkdir(parents=True)
    (luajit / "bin" / "luajit").write_text("x")
    (luajit / "COPYRIGHT").write_text("MIT")


def test_bundled_wheels_carry_the_licenses_of_path_of_building_and_luajit(tmp_path, hatch_build, monkeypatch):
    # MIT and the LGPL (base64.lua) both ask for the license text to travel with the copy
    monkeypatch.setenv("EXALT_BUNDLE", "1")
    monkeypatch.setenv("EXALT_WHEEL_PLAT", "test_plat")
    _fake_checkout(tmp_path)
    hook = hatch_build.BundleHook()
    hook.root, hook.target_name = str(tmp_path), "wheel"
    data = {"force_include": {}}
    hook.initialize("standard", data)
    include = data["force_include"]
    assert include[str(tmp_path / "vendor" / "PathOfBuilding-PoE2" / "LICENSE.md")] == "exalt_engine/_pob/LICENSE.md"
    assert include[str(tmp_path / "vendor" / "luajit" / "COPYRIGHT")] == "exalt_engine/_bin/LUAJIT-COPYRIGHT"
    assert "exalt_engine/_pob/runtime/lua/base64.lua" in include.values()

    missing = tmp_path / "no-license"
    _fake_checkout(missing, with_license=False)
    hook.root = str(missing)
    with pytest.raises(RuntimeError, match="LICENSE.md"):
        hook.initialize("standard", {"force_include": {}})


def test_each_bundled_lua_library_is_in_the_notices():
    # A Path of Building update that adds a library to runtime/lua/ must add it to NOTICE.md too,
    # and PoB's LICENSE.md (which wheels carry) must hold its license.
    from exalt_engine.pob import _default_pob_dir

    runtime = Path(_default_pob_dir()) / "runtime" / "lua"
    if not runtime.is_dir():
        pytest.skip("no Path of Building copy here (scripts/setup_pob.sh)")
    root = Path(__file__).resolve().parent.parent
    notice = (root / "NOTICE.md").read_text(encoding="utf-8")
    pob_license = (runtime.parent.parent / "LICENSE.md").read_text(encoding="utf-8")
    names = sorted(p.stem if p.is_file() else p.name for p in runtime.iterdir()
                   if not p.name.startswith(".") and (p.is_dir() or p.suffix == ".lua"))
    assert names
    for name in names:
        assert name in notice, f"{name} (runtime/lua) is not named in NOTICE.md"
        assert name in pob_license, f"{name} (runtime/lua) has no section in PoB's LICENSE.md"
