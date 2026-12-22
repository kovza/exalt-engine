"""Hatchling build hook: bundle Path of Building and LuaJIT into release wheels.

Set EXALT_BUNDLE=1 to build a self-contained, platform-specific wheel. It needs
vendor/PathOfBuilding-PoE2 (scripts/setup_pob.sh) and vendor/luajit
(scripts/build_luajit.sh, or LuaJIT's msvcbuild.bat on Windows). Without
EXALT_BUNDLE the wheel is pure Python and expects a source checkout's vendor/
folder or EXALT_POB_DIR / EXALT_LUAJIT, as before.

EXALT_WHEEL_PLAT overrides the platform tag (CI sets e.g. macosx_11_0_arm64 or
manylinux_2_17_x86_64); otherwise it comes from the build machine.

Every wheel (not editable installs, which read the checkout) also carries the
viewer, as exalt_engine/_viewer: the server serves it on 127.0.0.1 for build
links (build_links.py). Its tests stay out.
"""

from __future__ import annotations

import os
import sysconfig
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

# Not needed at runtime: PoB's GGPK data exporter.
POB_SRC_SKIP = {"Export"}
# Only these file types are bundled from PoB. PoB's repository also holds game
# artwork (© Grinding Gear Games), which must never end up in a wheel, even if
# the checkout isn't the sparse one from scripts/setup_pob.sh.
POB_SUFFIXES = {".lua", ".json", ".txt"}
# The viewer's file types (the ones build_links.py serves).
VIEWER_SUFFIXES = {".html", ".js", ".css", ".json", ".txt", ".svg", ".png", ".jpg", ".woff2"}


def _pob_files(base: Path, skip_top: set[str] = frozenset(), suffixes: set[str] = POB_SUFFIXES):
    """Regular files under `base` to bundle. Symlinks are skipped (a link named *.lua could
    otherwise pull any file on the build machine into the wheel), as is anything whose real
    path leaves `base`."""
    real_base = base.resolve()
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base)
        if path.is_symlink() or not path.is_file() or rel.parts[0] in skip_top:
            continue
        if not path.resolve().is_relative_to(real_base):  # e.g. under a symlinked directory
            continue
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        if path.suffix.lower() in suffixes:
            yield path, rel.as_posix()


class BundleHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        if self.target_name != "wheel" or version == "editable":
            return
        root = Path(self.root)
        include = build_data["force_include"]
        viewer = root / "viewer"
        if not (viewer / "index.html").is_file():
            raise RuntimeError("viewer/index.html is missing: wheels carry the viewer for build links")
        for path, rel in _pob_files(viewer, {"tests"}, VIEWER_SUFFIXES):
            include[str(path)] = f"exalt_engine/_viewer/{rel}"

        if os.environ.get("EXALT_BUNDLE") != "1":
            return

        pob = root / "vendor" / "PathOfBuilding-PoE2"
        luajit_dir = root / "vendor" / "luajit"
        exe = "luajit.exe" if (luajit_dir / "bin" / "luajit.exe").is_file() else "luajit"
        missing = [
            str(p.relative_to(root))
            for p in (pob / "src" / "HeadlessWrapper.lua", pob / "runtime" / "lua", pob / "LICENSE.md",
                      luajit_dir / "bin" / exe, luajit_dir / "COPYRIGHT")
            if not p.exists()
        ]
        if missing:
            raise RuntimeError(
                "EXALT_BUNDLE=1 but these are missing: " + ", ".join(missing)
                + ". Run scripts/setup_pob.sh and scripts/build_luajit.sh first."
            )

        dest = "exalt_engine/_pob"
        for path, rel in _pob_files(pob / "src", POB_SRC_SKIP):
            include[str(path)] = f"{dest}/src/{rel}"
        for path, rel in _pob_files(pob / "runtime" / "lua"):
            include[str(path)] = f"{dest}/runtime/lua/{rel}"
        include[str(pob / "LICENSE.md")] = f"{dest}/LICENSE.md"
        include[str(luajit_dir / "bin" / exe)] = f"exalt_engine/_bin/{exe}"
        include[str(luajit_dir / "COPYRIGHT")] = "exalt_engine/_bin/LUAJIT-COPYRIGHT"

        plat = os.environ.get("EXALT_WHEEL_PLAT") or sysconfig.get_platform().replace("-", "_").replace(".", "_")
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{plat}"
