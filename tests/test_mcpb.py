"""scripts/build_mcpb.py: the Claude Desktop extension players install (dist/exalt-engine.mcpb)."""

import json
import re
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_mcpb as bm  # noqa: E402
import make_desktop_extension as mde  # noqa: E402


def _read(path):
    with zipfile.ZipFile(path) as z:
        return {name: z.read(name) for name in z.namelist()}


@pytest.fixture
def built(tmp_path):
    return _read(bm.build(tmp_path / "exalt-engine.mcpb"))


def test_the_bundle_holds_only_the_manifest_the_pyproject_and_the_icon(built):
    assert sorted(built) == ["icon.png", "manifest.json", "pyproject.toml"]
    m = json.loads(built["manifest.json"])
    assert m["server"]["entry_point"] in built and m["icon"] in built


def test_the_manifest_runs_the_newest_release_with_uv(built):
    m = json.loads(built["manifest.json"])
    assert m["manifest_version"] == "0.4"  # the uv type needs 0.4
    assert m["name"] == "exalt-engine" and m["display_name"] == "Exalt Engine"
    server = m["server"]
    assert server["type"] == "uv"
    # `tool run`, not `run`: Desktop adds --frozen to `uv run`, which would keep the install-time
    # versions forever. @latest makes uv ask PyPI at each start.
    assert server["mcp_config"] == {"command": "uv", "args": ["tool", "run", "exalt-engine@latest"]}
    assert m["compatibility"]["platforms"] == ["darwin", "win32"]
    for field in ("description", "author", "version"):
        assert m[field]
    assert len(m["description"]) <= 100
    assert m["tools_generated"] and m["prompts_generated"]
    assert "user_config" not in m and "env" not in server["mcp_config"]


def test_versions_match_the_package(built):
    m = json.loads(built["manifest.json"])
    init = (ROOT / "src/exalt_engine/__init__.py").read_text(encoding="utf-8")
    assert m["version"] == re.search(r'__version__ = "([^"]+)"', init).group(1)
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    requires = re.search(r'^requires-python = "([^"]+)"', pyproject, re.M).group(1)
    assert m["compatibility"]["runtimes"]["python"] == requires


def test_the_bundled_pyproject_has_no_dependencies(built):
    project = tomllib.loads(built["pyproject.toml"].decode())["project"]
    assert project["dependencies"] == []
    assert project["requires-python"] == json.loads(built["manifest.json"])["compatibility"]["runtimes"]["python"]
    assert project["name"] != "exalt-engine"  # never mistaken for the engine itself


def test_nothing_personal_or_from_the_checkout_goes_in(built):
    text = built["manifest.json"].decode() + built["pyproject.toml"].decode()
    assert str(Path.home()) not in text and str(ROOT) not in text
    assert "find-links" not in text


def test_the_icon_is_the_512_pixel_logo(built):
    assert bm.png_size(built["icon.png"]) == (512, 512)
    assert built["icon.png"] == bm.LOGO.read_bytes() and bm.LOGO == ROOT / "website/img/logo-512.png"


def test_a_failed_build_leaves_nothing_behind(tmp_path, monkeypatch):
    real_writestr = zipfile.ZipFile.writestr

    def fail_on_the_icon(self, info, data, *args, **kwargs):
        if info.filename == "icon.png":
            raise OSError("disk full")
        return real_writestr(self, info, data, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail_on_the_icon)
    with pytest.raises(OSError, match="disk full"):
        bm.build(tmp_path / "x.mcpb")
    assert not list(tmp_path.iterdir())  # neither x.mcpb nor x.mcpb.tmp


def test_the_build_is_the_same_every_time(tmp_path):
    a = bm.build(tmp_path / "a.mcpb")
    b = bm.build(tmp_path / "b.mcpb")
    assert a.read_bytes() == b.read_bytes()
    assert not list(tmp_path.glob("*.tmp"))
    with zipfile.ZipFile(a) as z:
        assert {i.create_system for i in z.infolist()} == {3}  # Unix entries, wherever it's built


def test_three_different_names(tmp_path):
    # The public extension, the test copy and the local copy can be installed side by side.
    test = json.loads(_read(bm.build(tmp_path / "t.mcpb", find_links="/wheels"))["manifest.json"])
    names = {bm.manifest()["name"], test["name"], mde.manifest()["name"]}
    assert len(names) == 3 and bm.LOCAL_COPY_NAME == mde.manifest()["name"]
    assert test["server"]["mcp_config"]["args"] == ["tool", "run", "--find-links", "/wheels", "exalt-engine@latest"]
    assert "test" in test["display_name"]


def test_a_test_copy_needs_wheels_and_never_takes_the_public_name(tmp_path, capsys):
    assert bm.main(["--find-links", str(tmp_path), "--out", str(tmp_path / "x.mcpb")]) == 1
    assert "no exalt_engine-*.whl" in capsys.readouterr().err
    (tmp_path / "exalt_engine-0.1.0-py3-none-any.whl").write_bytes(b"")
    assert bm.main(["--find-links", str(tmp_path), "--out", str(tmp_path / "exalt-engine.mcpb")]) == 1
    assert "public file's name" in capsys.readouterr().err
    assert bm.main(["--find-links", str(tmp_path), "--out", str(tmp_path / "Exalt-Engine.mcpb")]) == 1
    assert not list(tmp_path.glob("*.mcpb"))
    assert bm.main(["--find-links", str(tmp_path), "--out", str(tmp_path / "t.mcpb")]) == 0
    assert json.loads(_read(tmp_path / "t.mcpb")["manifest.json"])["name"] == bm.TEST_NAME


def test_the_logo_must_be_a_512_pixel_png(tmp_path):
    logo = tmp_path / "logo-512.png"
    with pytest.raises(SystemExit, match="is missing"):
        bm.icon(logo)
    logo.write_bytes(b"not a png")
    with pytest.raises(SystemExit, match="512x512 PNG"):
        bm.icon(logo)
    small = bytearray(bm.LOGO.read_bytes())
    small[16:24] = (96).to_bytes(4, "big") * 2  # the header says 96x96
    logo.write_bytes(bytes(small))
    with pytest.raises(SystemExit, match=r"found \(96, 96\)"):
        bm.icon(logo)


def test_the_release_builds_it_before_anything_is_published():
    wf = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    job = wf.split("\n  desktop-extension:\n", 1)[1].split("\n  publish-pypi:\n", 1)[0]
    assert "python3 scripts/build_mcpb.py\n" in job and "dist/exalt-engine.mcpb" in job
    publish = wf.split("\n  publish-pypi:\n", 1)[1].split("\n  github-release:\n", 1)[0]
    assert re.search(r"needs: \[build, desktop-extension\]", publish)
    release = wf.split("\n  github-release:\n", 1)[1]
    assert re.search(r"needs: \[publish-pypi, desktop-extension\]", release)
    assert "name: desktop-extension" in release and "dist/*.whl dist/exalt-engine.mcpb" in release


def test_player_pages_link_the_release_file():
    for page in ("README.md", "website/setup.html", "docs/AI-APPS.md"):
        text = (ROOT / page).read_text(encoding="utf-8")
        assert bm.DOWNLOAD_URL in text, page
        text = " ".join(text.replace("&gt;", ">").replace("→", ">").split())
        assert "Settings > Desktop app > Extensions" in text and "Settings > Extensions" not in text, page
    # the extension's own description, shown in Claude Desktop, says the same
    assert "Settings > Desktop app > Extensions" in bm.LONG_DESCRIPTION and "Settings > Extensions" not in bm.LONG_DESCRIPTION
