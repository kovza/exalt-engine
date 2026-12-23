#!/usr/bin/env python3
"""Build the Claude Desktop extension that players install: dist/exalt-engine.mcpb.

  python3 scripts/build_mcpb.py                   # dist/exalt-engine.mcpb (what the release workflow runs)
  python3 scripts/build_mcpb.py --find-links DIR  # a test copy that installs from DIR (see below)

The extension holds no engine code: three small files (manifest.json, pyproject.toml and icon.png).
It is MCPB's `uv` type. Claude Desktop finds uv on the computer or downloads its own copy, and starts
`uv tool run exalt-engine@latest`. That is the same `uvx exalt-engine@latest` that `setup` writes for
the other AI apps, so each fresh start of the server picks up the newest release from PyPI, and Path of
Building updates arrive with it. Desktop ignores the command in `mcp_config` and runs its own uv with
the arguments. A uv extension that runs a file instead (`uv run src/server.py`) wouldn't update: Desktop
adds `--frozen` to `uv run`, so the versions from install time stay. Desktop needs a pyproject.toml to
set the extension up, so the bundle has one with no dependencies.

Test copy: Exalt Engine isn't on PyPI before the first release. `--find-links DIR` makes a copy named
"Exalt Engine (.mcpb test)" that also looks for exalt-engine in DIR, a folder of wheels outside
~/Documents, ~/Desktop and ~/Downloads (macOS doesn't let Claude Desktop read those). It never
replaces the public file's name, and its folder path stays in dist/, which git ignores.

The icon is website/img/logo-512.png, the 512x512 PNG the store listings use too.
The script needs nothing but Python 3.10 or newer.
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "exalt-engine"
TEST_NAME = "exalt-engine-mcpb-test"
LOCAL_COPY_NAME = "exalt-engine-local"  # scripts/make_desktop_extension.py's extension
REPO_URL = "https://github.com/kovza/exalt-engine"
DOWNLOAD_URL = f"{REPO_URL}/releases/latest/download/{NAME}.mcpb"
LOGO = ROOT / "website" / "img" / "logo-512.png"
START_ARGS = ["tool", "run", f"{NAME}@latest"]
# Fixed timestamps, so the same inputs always give the same file.
ZIP_DATE = (2026, 1, 1, 0, 0, 0)

DESCRIPTION = "Path of Exile 2 build lab for your AI: tries ideas, tunes builds, checks them in Path of Building"
LONG_DESCRIPTION = """\
Exalt Engine gives your AI a build lab for Path of Exile 2. It tries ideas, tunes gear and passives, \
and ranks the builds, keeping only the ones that hold up in Path of Building's own calculations. Ask \
for a strong build, an off-meta one, or an upgrade to your own, and get a build card, a Path of \
Building code and a viewer link.

It runs on your computer: no API keys and no accounts. Claude Desktop downloads Exalt Engine the first \
time it starts (this takes a minute), and the newest version each time it starts it again.

**To update:** turn Exalt Engine off and on in Settings > Desktop app > Extensions, or quit Claude Desktop fully.

Unofficial fan project, not affiliated with Grinding Gear Games."""


def version() -> str:
    text = (ROOT / "src" / "exalt_engine" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__ = "([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("no __version__ in src/exalt_engine/__init__.py")
    return m.group(1)


def requires_python() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^requires-python = "([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("no requires-python in pyproject.toml")
    return m.group(1)


def manifest(find_links: str | None = None) -> dict:
    test = find_links is not None
    args = ["tool", "run", "--find-links", find_links, f"{NAME}@latest"] if test else list(START_ARGS)
    m = {
        "manifest_version": "0.4",  # the uv type came in 0.4
        "name": TEST_NAME if test else NAME,
        "display_name": "Exalt Engine (.mcpb test)" if test else "Exalt Engine",
        "version": version(),
        "description": DESCRIPTION,
        "long_description": LONG_DESCRIPTION,
        "author": {"name": "Exalt Engine", "url": REPO_URL},
        "homepage": REPO_URL,
        "documentation": f"{REPO_URL}/blob/main/docs/AI-APPS.md#claude-desktop",
        "support": f"{REPO_URL}/issues",
        "repository": {"type": "git", "url": f"{REPO_URL}.git"},
        "license": "MIT",
        "keywords": ["path-of-exile-2", "poe2", "theorycrafting", "path-of-building", "builds"],
        "icon": "icon.png",
        "server": {
            "type": "uv",
            # Desktop doesn't run the entry point of a uv extension; the file must still be in the bundle.
            "entry_point": "pyproject.toml",
            "mcp_config": {"command": "uv", "args": args},
        },
        "tools_generated": True,
        "prompts_generated": True,
        "compatibility": {
            "platforms": ["darwin", "win32"],
            "runtimes": {"python": requires_python()},
        },
    }
    return m


def bundle_pyproject(test: bool = False) -> str:
    # No dependencies: Desktop sets up an empty environment from this; uv tool run fetches the engine.
    return (
        "# Claude Desktop sets the extension up from this file. Exalt Engine itself comes from\n"
        "# `uv tool run exalt-engine@latest` (see manifest.json), so this needs no dependencies.\n"
        "[project]\n"
        f'name = "{TEST_NAME if test else NAME}-desktop"\n'
        f'version = "{version()}"\n'
        f'requires-python = "{requires_python()}"\n'
        "dependencies = []\n"
    )


def png_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a PNG, or None if `data` isn't one."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def icon(logo: Path = LOGO) -> bytes:
    """The logo's PNG bytes; it must be a 512x512 PNG."""
    if not logo.is_file():
        raise SystemExit(f"{logo} is missing: the extension's icon is the 512x512 PNG logo")
    data = logo.read_bytes()
    if png_size(data) != (512, 512):
        raise SystemExit(f"{logo} must be a 512x512 PNG (found {png_size(data) or 'not a PNG'})")
    return data


def build(out: Path, find_links: str | None = None) -> Path:
    """Write the .mcpb and return its path."""
    files = {
        "manifest.json": json.dumps(manifest(find_links), indent=2) + "\n",
        "pyproject.toml": bundle_pyproject(find_links is not None),
        "icon.png": icon(),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files.items():
                info = zipfile.ZipInfo(name, ZIP_DATE)
                info.create_system = 3  # Unix, also when built on Windows, so the file is the same everywhere
                info.external_attr = 0o100644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, data)
        tmp.replace(out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build the Claude Desktop extension (.mcpb) for players.")
    p.add_argument("--out", type=Path, help=f"default: dist/{NAME}.mcpb (dist/{TEST_NAME}.mcpb with --find-links)")
    p.add_argument("--find-links", type=Path, metavar="DIR",
                   help="make a test copy that also installs exalt-engine from the wheels in DIR")
    args = p.parse_args(argv)
    find_links = None
    if args.find_links is not None:
        folder = args.find_links.expanduser().resolve()
        if not any(folder.glob("exalt_engine-*.whl")):
            print(f"{folder} has no exalt_engine-*.whl", file=sys.stderr)
            return 1
        find_links = str(folder)
    out = args.out or ROOT / "dist" / f"{TEST_NAME if find_links else NAME}.mcpb"
    if find_links and out.name.lower() == f"{NAME}.mcpb":
        print(f"a test copy can't be called {out.name}: that's the public file's name", file=sys.stderr)
        return 1
    out = build(out, find_links)
    print(f"Extension: {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
