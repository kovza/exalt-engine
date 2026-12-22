"""The Claude Code plugin (plugins/exalt-engine) and its marketplace (.claude-plugin/marketplace.json)."""

import json
import re
import shutil
import struct
import subprocess
import textwrap
import tomllib
from pathlib import Path
from urllib.parse import urlparse

import pytest

from exalt_engine import __version__, icons, patch_notes, portraits, updates

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "exalt-engine"
MANIFEST = PLUGIN / ".claude-plugin" / "plugin.json"
# Codex and the ChatGPT desktop app read this one before .claude-plugin/plugin.json; Claude Code ignores it
CODEX = PLUGIN / ".codex-plugin" / "plugin.json"
MCP = PLUGIN / ".mcp.json"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_plugin_holds_only_its_own_files():
    files = sorted(p.relative_to(PLUGIN).as_posix() for p in PLUGIN.rglob("*") if p.is_file())
    assert files == [".claude-plugin/plugin.json", ".codex-plugin/plugin.json", ".mcp.json", "README.md", "logo.png"]


def test_manifest_fields():
    m = load(MANIFEST)
    name = m["name"]
    assert name == "exalt-engine"
    assert re.fullmatch(r"[a-z0-9-]{1,64}", name) and not name.startswith(("claude-", "anthropic-"))
    assert m["version"] == __version__
    # the name apps show; without it, Claude Desktop made "Exalt engine" from the name
    assert m["displayName"] == "Exalt Engine"
    assert 120 <= len(m["description"]) <= 160 and "Path of Exile 2" in m["description"]
    assert m["license"] == "MIT" and m["icon"] == "./logo.png"
    for key in ("homepage", "repository", "documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl"):
        assert m[key].startswith("https://"), key
    assert m["privacyPolicyUrl"] == "https://exaltengine.com/privacy.html"
    assert m["termsOfServiceUrl"] == "https://exaltengine.com/terms.html"
    # (the site's pages; their addresses exist once the site is live)
    assert (ROOT / "website").is_dir()


def test_versions_match_the_package():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert load(MANIFEST)["version"] == version and load(CODEX)["version"] == version
    assert load(MCP)["mcpServers"]["exalt-engine"]["args"][0] == f"exalt-engine=={version}"


def test_it_starts_one_exact_version_as_a_plugin():
    server = load(MCP)["mcpServers"]
    assert list(server) == ["exalt-engine"]
    # the directory holds a launcher that runs a range or @latest; --plugin tells the server who pinned it.
    # startup_timeout_sec: Codex reads it from a plugin's .mcp.json, and the first start downloads Exalt Engine
    assert server["exalt-engine"] == {"command": "uvx", "startup_timeout_sec": 60,
                                      "args": [f"exalt-engine=={__version__}", "serve", "--plugin"]}


def test_the_version_line_stays_last_so_the_weekly_update_can_bump_it():
    # scripts/pob_update_check.py bumps the args line as a whole, with no comma after it
    lines = MCP.read_text(encoding="utf-8").splitlines()
    assert lines[lines.index(f'      "args": ["exalt-engine=={__version__}", "serve", "--plugin"]') + 1] == "    }"


OPENAI_CATEGORIES = {"Business & Operations", "Communication", "Creativity", "Data & Analytics", "Developer Tools",
                     "Education & Research", "Entertainment", "Finance", "Healthcare", "Other", "Productivity",
                     "Scientific Research", "Security", "Travel"}


def test_codex_manifest_is_the_same_plugin_with_our_logo():
    claude, codex = load(MANIFEST), load(CODEX)
    # Codex reads only this file when it's there, so it repeats the plugin's identity
    for key in ("name", "version", "description", "author", "homepage", "repository", "license", "keywords"):
        assert codex[key] == claude[key], key
    assert codex["mcpServers"] == "./.mcp.json"  # the one server, from the shared file
    ui = codex["interface"]
    # exact keys: a misspelt one (composericon) is ignored without a word, and the folder icon comes back
    assert sorted(ui) == sorted(["displayName", "shortDescription", "longDescription", "developerName", "category",
                                 "websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL", "logo",
                                 "composerIcon"])
    assert ui["developerName"] == claude["author"]["name"]
    assert ui["displayName"] == claude["displayName"] and len(ui["shortDescription"]) <= 30
    assert ui["longDescription"] == claude["description"] and ui["category"] in OPENAI_CATEGORIES
    assert ui["websiteURL"] == claude["homepage"] and ui["supportURL"] == claude["supportUrl"]
    assert ui["privacyPolicyURL"] == claude["privacyPolicyUrl"]
    assert ui["termsOfServiceURL"] == claude["termsOfServiceUrl"]
    # the logo ChatGPT shows in its plugin list (without it, a plain folder)
    assert ui["logo"] == ui["composerIcon"] == claude["icon"] == "./logo.png"
    assert (PLUGIN / ui["logo"]).is_file()


def test_codex_version_line_can_be_bumped_by_the_weekly_update():
    # scripts/pob_update_check.py replaces this exact line
    assert CODEX.read_text(encoding="utf-8").splitlines().count(f'  "version": "{__version__}",') == 1


def test_declared_hosts_cover_what_the_server_reaches():
    declared = set(load(MANIFEST)["network"]["hosts"])
    reached = {urlparse(u).hostname for u in (updates.PYPI_URL, updates.META_URL, patch_notes.BASE_URL,
                                              portraits.SOURCE, icons.SOURCE)}
    reached.add("files.pythonhosted.org")  # where uvx downloads the package from
    assert reached <= declared, reached - declared


def test_marketplace_lists_the_plugin():
    mk = load(MARKETPLACE)
    assert mk["name"] == "exalt-engine" and mk["owner"]["name"]
    assert [p["name"] for p in mk["plugins"]] == ["exalt-engine"]
    source = mk["plugins"][0]["source"]
    assert source == "./plugins/exalt-engine" and (ROOT / source).resolve() == PLUGIN.resolve()
    assert mk["plugins"][0]["description"] == load(MANIFEST)["description"]
    # a marketplace entry's displayName wins over the plugin's own, so the two say the same
    assert mk["plugins"][0]["displayName"] == load(MANIFEST)["displayName"]


def test_readme():
    text = (PLUGIN / "README.md").read_text(encoding="utf-8")
    assert len(text.split()) >= 40
    first = text.split("\n\n")[1]
    assert first.startswith("**Install uv first.**")  # no uv: Claude Code can't start it
    assert "https://astral.sh/uv/install.sh" in text and "https://astral.sh/uv/install.ps1" in text
    # installs from the release branch, which only moves once PyPI has the version. #ref is the spelling
    # Claude Code's docs give for a branch (@ also works, but it's the plugin@marketplace separator)
    assert "/plugin install exalt-engine --marketplace kovza/exalt-engine#release" in text
    assert "@release" not in text
    assert "uvx exalt-engine setup --remove --client claude-code" in text


def test_logo_is_the_sites_512_png():
    data = (PLUGIN / "logo.png").read_bytes()
    assert data == (ROOT / "website" / "img" / "logo-512.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    assert struct.unpack(">II", data[16:24]) == (512, 512)


@pytest.mark.skipif(shutil.which("claude") is None, reason="needs the claude command")
@pytest.mark.parametrize("path,args", [(PLUGIN, ["--profile", "directory"]), (ROOT, [])])
def test_claude_plugin_validate_strict(path, args):
    r = subprocess.run(["claude", "plugin", "validate", "--strict", *args, str(path)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


# --- the release workflow ----------------------------------------------------------------------------------


def _check_version_script() -> str:
    wf = RELEASE.read_text(encoding="utf-8")
    m = re.search(r"python3 - <<'EOF'\n(.*?)\n\s*EOF\n", wf, re.S)
    assert m and "tomllib" in m.group(1)  # the check-version step, the first heredoc
    return textwrap.dedent(m.group(1))


@pytest.mark.parametrize("break_it,error", [
    (None, None),
    (lambda m, c, s: m.update(version="9.9.9"), ".claude-plugin/plugin.json has '9.9.9'"),
    (lambda m, c, s: c.update(version="9.9.9"), ".codex-plugin/plugin.json has '9.9.9'"),
    (lambda m, c, s: s["mcpServers"]["exalt-engine"].update(args=["exalt-engine@latest"]), ".mcp.json starts"),
])
def test_release_refuses_a_plugin_out_of_step(tmp_path, break_it, error):
    import os
    import sys

    for rel in ("pyproject.toml", "src/exalt_engine/__init__.py", "plugins/exalt-engine/.claude-plugin/plugin.json",
                "plugins/exalt-engine/.codex-plugin/plugin.json", "plugins/exalt-engine/.mcp.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    if break_it:
        files = [tmp_path / f.relative_to(ROOT) for f in (MANIFEST, CODEX, MCP)]
        loaded = [load(f) for f in files]
        break_it(*loaded)
        for f, data in zip(files, loaded):
            f.write_text(json.dumps(data), encoding="utf-8")
    env = dict(os.environ, REF_TYPE="tag", REF_NAME=f"v{__version__}", PUBLISH="true",
               GITHUB_OUTPUT=str(tmp_path / "out"))
    r = subprocess.run([sys.executable, "-c", _check_version_script()], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    if error is None:
        assert r.returncode == 0, r.stdout + r.stderr
    else:
        assert r.returncode == 1 and error in r.stdout


def test_release_moves_the_plugin_branch_only_after_pypi():
    wf = RELEASE.read_text(encoding="utf-8")
    job = wf[wf.index("  plugin-branch:"):]
    assert "needs: [publish-pypi, check-version]" in job
    assert "refs/heads/release" in job and "force=false" in job and "compare/release...$SHA" in job
    assert "contents: write" in job
    # GITHUB_TOKEN may not move a branch past changed workflow files; a token in this secret can
    assert "secrets.RELEASE_BRANCH_TOKEN || github.token" in job and "::error::couldn't move release" in job
