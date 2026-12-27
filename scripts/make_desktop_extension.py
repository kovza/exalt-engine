#!/usr/bin/env python3
"""Try your local copy of Exalt Engine in Claude Desktop.

Claude Desktop takes local servers as desktop extensions (.mcpb files). macOS doesn't let them read
~/Documents, ~/Desktop or ~/Downloads, where a checkout often lives, so the extension runs an installed
copy of this checkout kept outside them, the way players will run a release:

  python3 scripts/make_desktop_extension.py                 # install the copy, build the .mcpb, add the git hook
  python3 scripts/make_desktop_extension.py --refresh-only  # reinstall the copy from the folder as it is now

The first run writes dist/exalt-engine-local.mcpb: open it in Finder (or drag it onto Claude Desktop) and
install it once. The git hook (post-commit and post-merge, on main only) reinstalls the copy in the
background after each commit, so after a change you only switch the extension off and on (or restart
Claude Desktop). Each install goes into its own folder under versions/, and venv/ is switched to it
once it works, so a server that is running keeps its files until it is restarted. The copy is a release-style wheel with Path of Building and LuaJIT bundled, so a file
missing from the package shows up here before a release.

Nothing personal goes into the repository: the copy's location is worked out from $HOME when the
extension starts.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK_MARKER = "exalt-engine: refresh the local copy for Claude Desktop"
HOOKS = ("post-commit", "post-merge", "post-rewrite", "post-checkout")
UV_PLACES = ("~/.local/bin/uv", "~/.cargo/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv")

# Runs when Claude Desktop starts the extension. It reads only the installed copy, never the checkout.
LAUNCHER = r"""#!/bin/sh
# Exalt Engine (local copy) for Claude Desktop: runs the copy that scripts/make_desktop_extension.py installs.
case "$(uname -s)" in
  Darwin) base="$HOME/Library/Application Support/exalt-engine/local-copy" ;;
  *) base="${XDG_DATA_HOME:-$HOME/.local/share}/exalt-engine/local-copy" ;;
esac
exe="$base/venv/bin/exalt-engine"
# A copy of your checkout updates with your commits, not from PyPI: no "newer version" notices.
export EXALT_UPDATE_CHECK=off
if [ -x "$exe" ] && [ -x "$base/venv/bin/python" ]; then exec "$exe"; fi
if [ -e "$base" ] && ! ls "$base" >/dev/null 2>&1; then
  echo "Exalt Engine: macOS did not let Claude Desktop read $base (a permission problem, not a missing" \
       "copy). Check System Settings > Privacy & Security > Files and Folders for Claude." >&2
  exit 1
fi
if [ -e "$exe" ]; then
  echo "Exalt Engine: the copy at $base can't be run (its Python is gone or not allowed to run)." \
       "Reinstall it with python3 scripts/make_desktop_extension.py --refresh-only in the project folder." >&2
  exit 1
fi
echo "Exalt Engine: no installed copy at $base. In the exalt-engine folder run:" \
     "python3 scripts/make_desktop_extension.py" >&2
exit 1
"""

HOOK = f"""#!/bin/sh
# {HOOK_MARKER} (scripts/make_desktop_extension.py --install-hook).
# Runs in the background so git isn't held up; the log says how it went.
case "$(basename "$0")" in post-checkout) [ "$3" = 1 ] || exit 0 ;; esac  # branch switches only
[ "$(git rev-parse --abbrev-ref HEAD 2>/dev/null)" = main ] || exit 0
top=$(git rev-parse --show-toplevel) || exit 0
log="${{TMPDIR:-/tmp}}/exalt-engine-local-copy.log"
nohup python3 "$top/scripts/make_desktop_extension.py" --refresh-only --quiet >>"$log" 2>&1 &
exit 0
"""


def copy_dir(platform: str = sys.platform, env: dict | None = None, home: Path | None = None) -> Path:
    """Where the installed copy lives (must match LAUNCHER)."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    if platform == "darwin":
        return home / "Library" / "Application Support" / "exalt-engine" / "local-copy"
    xdg = env.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else home / ".local" / "share") / "exalt-engine" / "local-copy"


def version() -> str:
    for line in (ROOT / "src" / "exalt_engine" / "__init__.py").read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return "0.0.0"


def manifest() -> dict:
    return {
        "manifest_version": "0.3",
        "name": "exalt-engine-local",
        "display_name": "Exalt Engine (local copy)",
        "version": version(),
        "description": "Path of Exile 2 theorycrafting checked with Path of Building, run from the copy of "
                       "Exalt Engine installed from your project folder.",
        "long_description": "For testing changes before a release. scripts/make_desktop_extension.py installs "
                            "the copy and keeps it up to date. Unofficial; not affiliated with Grinding Gear Games.",
        "author": {"name": "Exalt Engine"},
        "license": "MIT",
        "server": {
            "type": "binary",
            "entry_point": "server/launch.sh",
            "mcp_config": {
                "command": "/bin/sh",
                "args": ["${__dirname}/server/launch.sh"],
            },
        },
        "tools_generated": True,
        "prompts_generated": True,
        "compatibility": {"platforms": ["darwin", "linux"]},
        # No settings: build links go to the viewer the server itself serves on 127.0.0.1.
    }


def build_bundle(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest(), indent=2) + "\n")
        info = zipfile.ZipInfo("server/launch.sh")
        info.external_attr = 0o100755 << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, LAUNCHER)
    return out


def find_uv() -> str:
    for place in UV_PLACES:
        path = Path(place).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    found = shutil.which("uv")
    if not found:
        raise SystemExit("uv not found (install it from https://docs.astral.sh/uv/)")
    return found


def _run(cmd: list, quiet: bool, **kw) -> str:
    if not quiet:
        print("  $ " + " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise SystemExit(f"failed ({r.returncode}): {' '.join(str(c) for c in cmd)}\n{r.stdout}{r.stderr}")
    return r.stdout


CHECK = (
    "import json, exalt_engine.pob as p\n"
    "print(json.dumps({'pob': str(p._default_pob_dir()), 'bundled_pob': str(p.BUNDLED_POB),\n"
    "  'pob_present': (p.BUNDLED_POB / 'src' / 'HeadlessWrapper.lua').is_file(),\n"
    "  'luajit': p._default_luajit(), 'bundled_luajit': str(p.BUNDLED_LUAJIT)}))\n"
)


def bundled_ok(where: dict) -> bool:
    """The installed copy must use the Path of Building and LuaJIT inside it, never a fallback."""
    return (bool(where.get("pob_present")) and where.get("pob") == where.get("bundled_pob")
            and where.get("luajit") == where.get("bundled_luajit"))


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists, owned by someone else
    return True


def _take_lock(lock: Path) -> bool:
    """True if this process now holds the lock; False if a live refresh holds it."""
    for _ in range(3):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            try:
                pid = int(lock.read_text().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and _pid_alive(pid):
                return False
            try:
                lock.unlink()  # left by a refresh that died
            except FileNotFoundError:
                pass  # another refresh removed it first
            continue
        with os.fdopen(fd, "w") as fh:
            fh.write(str(os.getpid()))
        return True
    return False


def refresh(project: Path, dest: Path, quiet: bool = False) -> dict | None:
    """Install the copy from `project`; None if another refresh is running (it will run again for us)."""
    missing = [p for p in ("vendor/PathOfBuilding-PoE2/src/HeadlessWrapper.lua", "vendor/luajit/bin/luajit")
               if not (project / p).is_file()]
    if missing:
        raise SystemExit("missing " + ", ".join(missing) + ": run scripts/setup_pob.sh and scripts/build_luajit.sh")
    uv = find_uv()
    dest.mkdir(parents=True, exist_ok=True)
    lock, again = dest / ".refreshing", dest / ".refresh-again"
    if not _take_lock(lock):
        again.touch()  # the running refresh installs once more when it's done
        return None
    try:
        while True:
            again.unlink(missing_ok=True)
            info = _install(uv, project, dest, quiet)
            if not again.exists():
                return info
    finally:
        lock.unlink(missing_ok=True)


def _install(uv: str, project: Path, dest: Path, quiet: bool) -> dict:
    info = {"version": version(), "commit": _git(project, "rev-parse", "--short", "HEAD"),
            "uncommitted_changes": bool(_git(project, "status", "--porcelain")),
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        _run([uv, "build", "--wheel", "--out-dir", tmp_path, project], quiet,
             env={**os.environ, "EXALT_BUNDLE": "1"})
        wheel = next(tmp_path.glob("exalt_engine-*.whl"))
        pins = _run([uv, "export", "--locked", "--no-dev", "--no-emit-project", "--no-hashes",
                     "--project", project], quiet)
        reqs = tmp_path / "requirements.txt"
        reqs.write_text(pins + f"\n{wheel}\n", encoding="utf-8")
        # Each install gets its own folder, and dest/venv is switched to it only once it works: a server
        # that Claude Desktop is running keeps its own files (Path of Building loads some of them for
        # every build, so replacing them under it breaks builds mid-run).
        version_dir = _new_version_dir(dest, info["commit"])
        try:
            venv = version_dir / "venv"
            _run([uv, "venv", "--quiet", "--python", "3.12", venv], quiet)
            python = venv / "bin" / "python"
            _run([uv, "pip", "sync", "--quiet", "--python", python, reqs], quiet)
            env = {k: v for k, v in os.environ.items() if k not in ("EXALT_POB_DIR", "EXALT_LUAJIT")}
            where = json.loads(_run([python, "-I", "-c", CHECK], quiet, cwd=version_dir, env=env))
            if not bundled_ok(where):
                raise SystemExit(f"the installed copy doesn't use its own Path of Building and LuaJIT: {where}")
        except BaseException:
            shutil.rmtree(version_dir, ignore_errors=True)
            raise
    moved = _switch(dest, venv)
    (dest / "installed.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    _prune(dest, keep={version_dir, moved})
    return info


def _new_version_dir(dest: Path, commit: str) -> Path:
    versions = dest / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in range(100):
        path = versions / f"{stamp}-{commit or 'local'}{f'-{n}' if n else ''}"
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise SystemExit(f"could not make a new folder in {versions}")


def _switch(dest: Path, venv: Path) -> Path | None:
    """Point dest/venv (what the extension's launcher runs) at `venv`, in one step. A copy from before
    versioned installs has a real venv folder there: it moves into versions/ first, and is kept until
    the next refresh (a server still running from it needs a restart). Returns where it went."""
    link = dest / "venv"
    moved = None
    if link.is_dir() and not link.is_symlink():
        moved = _new_version_dir(dest, "old")
        link.rename(moved / "venv")
    tmp = dest / f".venv-{os.getpid()}"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(venv.relative_to(dest), target_is_directory=True)
    os.replace(tmp, link)
    return moved


def _running_commands() -> str | None:
    """Every running process's command line, or None if they can't be listed."""
    try:
        r = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _prune(dest: Path, keep: set[Path | None]) -> list[Path]:
    """Delete installs that are neither the current one nor used by a running process (a server, or
    its Path of Building workers, has its folder in its command line). Returns what was deleted."""
    versions = dest / "versions"
    commands = _running_commands()
    if commands is None:
        return []
    # A server started before versioned installs runs through dest/venv itself (now a link elsewhere), so
    # its moved folder can't be told from its command line: keep it while any such server runs. (Newer
    # servers are started through the link too, but their Python is under versions/.)
    legacy_running = any(str(dest / "venv") + "/" in line and str(versions) + "/" not in line
                         for line in commands.splitlines())
    removed = []
    for path in sorted(versions.iterdir()):
        if path in keep or not path.is_dir() or path.is_symlink() or str(path) in commands:
            continue
        if legacy_running and path.name.endswith("-old"):
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path)
    return removed


def _git(project: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else ""
    except OSError:
        return ""


def install_hooks(project: Path) -> list[str]:
    """Add the refresh hook to .git/hooks; leaves any hook that isn't ours alone."""
    if _git(project, "config", "core.hooksPath"):
        return [f"core.hooksPath is set, so no hooks were added; run "
                f'python3 "{project}/scripts/make_desktop_extension.py" --refresh-only after a change']
    hooks_dir = Path(_git(project, "rev-parse", "--git-path", "hooks") or ".git/hooks")
    if not hooks_dir.is_absolute():
        hooks_dir = project / hooks_dir
    notes = []
    for name in HOOKS:
        path = hooks_dir / name
        if path.exists() and HOOK_MARKER not in path.read_text(encoding="utf-8", errors="replace"):
            notes.append(f"left {path} alone (it isn't ours); add this line to it to refresh the copy: "
                         f'python3 "{project}/scripts/make_desktop_extension.py" --refresh-only --quiet &')
            continue
        hooks_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(HOOK, encoding="utf-8")
        path.chmod(0o755)
        notes.append(f"hook: {path}")
    return notes


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Install a local copy of Exalt Engine for Claude Desktop "
                                            "and build the extension that runs it.")
    p.add_argument("--project", type=Path, default=ROOT, help="the exalt-engine folder (default: this checkout)")
    p.add_argument("--out", type=Path, default=ROOT / "dist" / "exalt-engine-local.mcpb")
    p.add_argument("--refresh-only", action="store_true", help="only reinstall the copy (what the git hook runs)")
    p.add_argument("--no-hook", action="store_true", help="don't add the git hook")
    p.add_argument("--quiet", action="store_true")
    args = p.parse_args(argv)
    project = args.project.resolve()
    if not (project / "pyproject.toml").is_file():
        print(f"{project} has no pyproject.toml; pass --project with the exalt-engine folder", file=sys.stderr)
        return 1
    if sys.platform == "win32":
        print("The local Claude Desktop extension is for macOS and Linux.", file=sys.stderr)
        return 1
    dest = copy_dir()
    info = refresh(project, dest, quiet=args.quiet)
    if info is None:
        print("Another refresh is running; it will install once more with these changes when it's done.")
        return 0
    print(f"Installed copy: {dest} (commit {info['commit'] or '?'}"
          f"{', with uncommitted changes' if info['uncommitted_changes'] else ''})")
    if args.refresh_only:
        print("Switch the extension off and on in Claude Desktop (or restart it) to use it.")
        return 0
    out = build_bundle(args.out)
    print(f"Extension: {out}")
    if not args.no_hook:
        for note in install_hooks(project):
            print(note)
    print("Install the extension once: open it in Finder (or drag it onto Claude Desktop), then Install.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
