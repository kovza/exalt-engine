"""Connect Exalt Engine to the AI apps installed on this computer.

    exalt-engine setup                    # set up every app we find
    exalt-engine setup --client cursor    # only Cursor (even if we can't find it)
    exalt-engine setup --list             # show what we found; change nothing
    exalt-engine setup --dry-run          # show what would change; change nothing
    exalt-engine setup --remove           # take Exalt Engine out again
    exalt-engine setup --print-config     # JSON to paste into other apps (Zed, ...)

Each app gets an ``exalt-engine`` MCP server entry that launches ``uvx exalt-engine@latest``,
except Claude Desktop, where the Exalt Engine desktop extension (.mcpb) is the easy route: setup
checks that it is installed and says where to get it if not. Claude Desktop also runs the servers in
its settings file, so when the extension is on, setup takes out an "exalt-engine" entry there (one
that earlier versions of setup wrote, or one added by hand), which would otherwise run a second copy.
Config files are users' real app settings, so we only touch them when they are plain JSON
objects, keep everything else in them, back them up once, and write atomically.
Everything here is injectable (home dir, platform, environment, ``which``, ``run``) so tests
never touch the real machine.
"""

from __future__ import annotations

import argparse
import json
import math
import ntpath
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO

SERVER_NAME = "exalt-engine"
PACKAGE = "exalt-engine"
BACKUP_SUFFIX = ".exalt-engine.bak"
EXAMPLE_ASK = "use exalt-engine to invent a Path of Exile 2 build"

# Claude Desktop's extension (built by scripts/build_mcpb.py, attached to each GitHub release)
DESKTOP_EXTENSION_URL = "https://github.com/kovza/exalt-engine/releases/latest/download/exalt-engine.mcpb"
# The name in its manifest.json: the release's, and a copy built from a checkout
DESKTOP_EXTENSION_NAMES = ("exalt-engine", "exalt-engine-local")
DESKTOP_GET_EXTENSION = (f"download exalt-engine.mcpb from {DESKTOP_EXTENSION_URL} "
                         "and open it with Claude Desktop (no uv needed)")
# setup doesn't do ChatGPT or Codex (their plugin does): it says so, so they don't look missed
CHATGPT_STEPS_URL = "https://exaltengine.com/setup.html#chatgpt-title"
CHATGPT_NOTE = f"ChatGPT and Codex: setup can't add these. They have their own steps: {CHATGPT_STEPS_URL}"
CHATGPT_REMOVE_NOTE = "ChatGPT and Codex: setup doesn't change these. If you added Exalt Engine there, remove it there."
DESKTOP_PIN_NOTE = ("--pin doesn't apply to Claude Desktop: its extension always runs the newest version, "
                    "and setup leaves an entry in its settings file as it is.")
# The Claude Code plugin (plugins/exalt-engine): `claude plugin list --json` gives its id as exalt-engine@<marketplace>
PLUGIN_NAME = "exalt-engine"
PLUGIN_REMOVE_SETUP = f"uvx {PACKAGE} setup --remove --client claude-code"

UV_INSTALL = {
    "unix": "curl -LsSf https://astral.sh/uv/install.sh | sh",
    "win32": 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"',
}

CLIENT_NAMES = ("claude-desktop", "claude-code", "cursor", "vscode", "devin", "antigravity")
# old names --client still takes (Windsurf is now Devin Desktop)
CLIENT_ALIASES = {"windsurf": "devin"}


# --------------------------------------------------------------------------- context


@dataclass
class RunResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def output(self) -> str:
        return f"{self.stdout}\n{self.stderr}".strip()


def _system_run(cmd: Sequence[str]) -> RunResult:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return RunResult(127, "", str(exc))
    return RunResult(p.returncode, p.stdout or "", p.stderr or "")


def _installed_version() -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(PACKAGE)
    except PackageNotFoundError:
        return None


def _about_portraits() -> str:
    from . import portraits

    return portraits.setup_message()  # a big download: the engine does it in the background, setup never waits


def _fetch_icons() -> str:
    from . import icons

    return icons.setup_message(icons.update())


def _normalize_platform(p: str) -> str:
    if p.startswith("win") or p == "cygwin":
        return "win32"
    if p == "darwin":
        return "darwin"
    return "linux"


@dataclass
class Context:
    """Everything that touches the outside world, so tests can swap it out."""

    home: Path
    platform: str  # "darwin" | "win32" | "linux"
    env: Mapping[str, str] = field(default_factory=dict)
    which: Callable[[str], str | None] = shutil.which
    run: Callable[[Sequence[str]], RunResult] = _system_run
    version: Callable[[], str | None] = _installed_version
    # Says when the class and ascendancy portraits will be there; None leaves the line out (tests).
    portraits: Callable[[], str] | None = None
    # Downloads the skill icons (small) and says how it went; None skips them (tests).
    icons: Callable[[], str] | None = None

    def __post_init__(self) -> None:
        self.home = Path(self.home)
        self.platform = _normalize_platform(self.platform)

    @classmethod
    def from_system(cls) -> "Context":
        return cls(home=Path.home(), platform=sys.platform, env=dict(os.environ), portraits=_about_portraits,
                   icons=_fetch_icons)

    # Per-OS base folders that Electron apps (Claude Desktop, VS Code) use for settings.
    def local_app_data(self) -> Path:
        """Windows only: %LOCALAPPDATA%."""
        local = self.env.get("LOCALAPPDATA")
        return Path(local) if local else self.home / "AppData" / "Local"

    def app_data(self) -> Path:
        if self.platform == "darwin":
            return self.home / "Library" / "Application Support"
        if self.platform == "win32":
            appdata = self.env.get("APPDATA")
            return Path(appdata) if appdata else self.home / "AppData" / "Roaming"
        xdg = self.env.get("XDG_CONFIG_HOME")
        return Path(xdg) if xdg else self.home / ".config"


def find_uvx(ctx: Context) -> str | None:
    """Absolute path to uvx; desktop apps don't inherit the shell PATH, so we store it."""
    found = ctx.which("uvx")
    if found:
        isabs = ntpath.isabs if ctx.platform == "win32" else posixpath.isabs
        return found if isabs(found) else os.path.abspath(found)
    exe = "uvx.exe" if ctx.platform == "win32" else "uvx"
    for folder in (ctx.home / ".local" / "bin", ctx.home / ".cargo" / "bin"):
        if (folder / exe).is_file():
            return str(folder / exe)
    return None


def uv_install_hint(ctx: Context) -> str:
    cmd = UV_INSTALL["win32" if ctx.platform == "win32" else "unix"]
    return (
        "Exalt Engine needs uv, and we couldn't find it (no 'uvx' command).\n"
        f"Install it with:\n    {cmd}\n"
        "then open a new terminal and run 'uvx exalt-engine setup' again.\n"
        "More help: https://docs.astral.sh/uv/getting-started/installation/"
    )


# --------------------------------------------------------------------------- results


@dataclass
class Result:
    label: str
    status: str  # "ok" | "none" | "skip" | "fail"
    text: str
    changed: bool = False
    hint: str = ""  # e.g. "restart Claude Desktop to load it"
    restart: str = ""  # app name to mention in the "Next:" line
    snippet: str = ""  # JSON to paste by hand when we couldn't edit the file
    notes: tuple[str, ...] = ()  # more lines, after the snippet (e.g. about an app's older settings file)


# --------------------------------------------------------------------------- JSON config files


class NotPlainJSON(ValueError):
    pass


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise NotPlainJSON(f"duplicate key {k!r}")
        out[k] = v
    return out


def _no_constants(name: str) -> Any:
    raise NotPlainJSON(f"non-standard number {name}")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):  # e.g. 1e400; writing it back would give invalid JSON
        raise NotPlainJSON(f"number out of range: {text}")
    return value


def _parse_json(text: str) -> Any:
    """Parse strictly: duplicate keys, NaN/Infinity and out-of-range numbers are refused."""
    if not text.strip():
        return {}
    try:
        return json.loads(
            text, object_pairs_hook=_no_duplicate_keys,
            parse_constant=_no_constants, parse_float=_finite_float,
        )
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, NotPlainJSON):
            raise
        raise NotPlainJSON(str(exc)) from exc


def _read_json(path: Path) -> Any:
    """Parse a config file strictly; empty file counts as {}. Raises NotPlainJSON."""
    data, _ = _read_json_with_bytes(path)
    return data


def _read_json_with_bytes(path: Path) -> tuple[Any, bytes]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise NotPlainJSON(str(exc)) from exc
    return _parse_json(text), raw


def _dump(data: Any) -> str:
    """Raises ValueError for anything that can't be written back as UTF-8 JSON, e.g. a lone
    surrogate ("\\ud800" parses, but can't be encoded)."""
    text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    text.encode("utf-8")  # UnicodeEncodeError is a ValueError
    return text


class ChangedMeanwhile(OSError):
    pass


def _atomic_write(path: Path, text: str, expect: bytes | None = None) -> None:
    """Write via a temp file and os.replace. If `expect` is given, refuse when the
    file no longer has those bytes (the app saved its settings while we worked);
    expect=b"" with a missing file means "must still be missing"."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if expect is not None:
            current = path.read_bytes() if path.exists() else b""
            if current != expect:
                raise ChangedMeanwhile("the file changed while we were editing it")
        if path.exists():
            try:
                shutil.copymode(path, tmp)
            except OSError:
                pass  # keeps the new file's own permissions
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # the first error is the one to report
        raise


def _backup_once(path: Path) -> None:
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(path, backup)


@dataclass
class FileClient:
    name: str
    label: str
    servers_key: str
    restart_hint: str
    _config: Callable[[Context], Path]
    _detect_dir: Callable[[Context], Path | tuple[Path, ...]]
    vscode_style: bool = False
    # The app's older settings file, which older versions of it still read: kept in step (updated or
    # removed) where it already has our entry, never added to (the new version may read both).
    legacy: "FileClient | None" = None
    # Said when only the older version's folder is there (it may not read the new file yet); {path} is
    # the older file
    legacy_only_note: str = ""

    def config_path(self, ctx: Context) -> Path:
        return self._config(ctx)

    def _own_dir_found(self, ctx: Context) -> bool:
        found = self._detect_dir(ctx)
        dirs = found if isinstance(found, tuple) else (found,)
        return any(d.is_dir() for d in dirs)

    def detected(self, ctx: Context) -> bool:
        return self._own_dir_found(ctx) or (self.legacy is not None and self.legacy.detected(ctx))

    def entry(self, command: str, args: list[str]) -> dict[str, Any]:
        if self.vscode_style:
            return {"type": "stdio", "command": command, "args": list(args)}
        return {"command": command, "args": list(args)}

    def snippet(self, entry: dict[str, Any] | None) -> str:
        if entry is None:
            return ""
        return _dump({self.servers_key: {SERVER_NAME: entry}}).rstrip("\n")

    # -- reading

    def _load(self, path: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
        """Return (whole config, servers object, problem). Missing file -> ({}, {}, "")."""
        data, servers, problem, _ = self._load_raw(path)
        return data, servers, problem

    def _load_raw(self, path: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str, bytes]:
        if path.is_symlink() and not path.exists():
            return None, None, "its config file is a broken link (it doesn't lead to a file)", b""
        if not path.exists():
            return {}, {}, "", b""
        try:
            data, raw = _read_json_with_bytes(path)
        except NotPlainJSON:
            return None, None, "its config file isn't plain JSON (it may have comments)", b""
        except OSError as exc:
            return None, None, f"couldn't read its config file ({exc.strerror or exc})", b""
        if not isinstance(data, dict):
            return None, None, "its config file doesn't contain a JSON object", b""
        servers = data.get(self.servers_key, {})
        if not isinstance(servers, dict):
            return None, None, f'"{self.servers_key}" in its config file isn\'t a JSON object', b""
        return data, servers, "", raw

    def status(self, ctx: Context, entry: dict[str, Any] | None) -> tuple[str, str]:
        """For --list: ("ok"|"none"|"skip", text)."""
        if not self.detected(ctx) and not self.config_path(ctx).exists():
            return "none", "not installed"
        _, servers, problem = self._load(self.config_path(ctx))
        if servers is None:
            return "skip", f"installed; {problem}"
        state, old_value = self._legacy_state(ctx)
        if SERVER_NAME not in servers:
            if state == "entry":
                return "ok", "set up in its old settings file only; run setup to update"
            if state == "unreadable":
                return "skip", "set up in its old settings file only, which isn't plain JSON; run setup"
            return "none", "installed, not set up yet"
        if state == "unreadable":
            return "skip", "set up; its old settings file also has Exalt Engine and isn't plain JSON (update it by hand)"
        if state == "entry" and entry is not None and self.legacy is not None and (
                old_value != self.legacy.entry(entry["command"], entry["args"])):
            return "ok", "set up (its old settings file has older settings; run setup to update)"
        if entry is not None and servers[SERVER_NAME] != entry:
            return "ok", "set up (older settings; run setup to update)"
        return "ok", "set up"

    def _legacy_state(self, ctx: Context) -> tuple[str, Any]:
        """Whether the older settings file has our entry: ("entry", it), ("unreadable", None) when it isn't
        plain JSON but mentions us, else ("none", None). Never raises: a file we can't look at has none."""
        old = self.legacy
        if old is None:
            return "none", None
        path = old.config_path(ctx)
        try:
            if not path.exists():  # (a broken link too)
                return "none", None
            _, servers, _ = old._load(path)
            if servers is not None:
                return ("entry", servers[SERVER_NAME]) if SERVER_NAME in servers else ("none", None)
            raw = path.read_bytes()
        except (OSError, RuntimeError):  # no permission, a symlink loop...
            return "none", None
        return ("unreadable", None) if f'"{SERVER_NAME}"'.encode() in raw else ("none", None)

    # -- changing

    def apply(self, ctx: Context, entry: dict[str, Any] | None, *, remove: bool, dry_run: bool) -> Result:
        try:
            only_old_app = (not remove and bool(self.legacy_only_note) and self.legacy is not None
                            and not self._own_dir_found(ctx) and self.legacy.detected(ctx))
        except OSError:
            only_old_app = False
        r = self._apply(ctx, entry, remove=remove, dry_run=dry_run)
        old = self.legacy
        if old is None:
            return r
        path = old.config_path(ctx)
        state, _ = self._legacy_state(ctx)
        if state == "unreadable":
            note = (f"Its old settings file ({path}) also has Exalt Engine, but isn't plain JSON (it may have "
                    f"comments): {'remove' if remove else 'update or remove'} it there by hand.")
            return replace(r, status=r.status if r.status in ("skip", "fail") else "skip", notes=(*r.notes, note))
        if state == "none":
            if only_old_app and r.status == "ok":
                return replace(r, notes=(*r.notes, self.legacy_only_note.format(path=path)))
            return r
        old_entry = None if entry is None else old.entry(entry["command"], entry["args"])
        try:
            o = old.apply(ctx, old_entry, remove=remove, dry_run=dry_run)
        except (OSError, RuntimeError) as exc:
            o = Result(old.label, "fail", f"couldn't use it: {exc}")
        if o.status == "ok" and not o.changed and not o.text.startswith("would"):
            return r  # already in step
        done = o.text.split(" (")[0]  # "updated", "removed", "would update"...
        if o.status in ("skip", "fail"):
            note = f"Its old settings file ({path}) still has Exalt Engine and was left as it is: {o.text}"
            status = "fail" if "fail" in (r.status, o.status) else r.status
            return replace(r, status=status, notes=(*r.notes, note))
        changed = r.changed or o.changed
        extra = {"changed": changed, "hint": r.hint or (self.restart_hint if changed else ""),
                 "restart": r.restart or (self.label if changed else "")}
        if r.status == "none":  # removing, and only the old file had it
            return replace(r, status="ok", text=f"{done} from its old settings file ({path})", **extra)
        where = "from" if remove else "in"
        return replace(r, notes=(*r.notes, f"{done[:1].upper()}{done[1:]} {where} its old settings file ({path}) too."),
                       **extra)

    def _apply(self, ctx: Context, entry: dict[str, Any] | None, *, remove: bool, dry_run: bool) -> Result:
        path = self.config_path(ctx)
        data, servers, problem, raw = self._load_raw(path)
        # Write through symlinks (dotfile managers) instead of replacing the link.
        if data is not None and path.is_symlink():
            path = path.resolve(strict=True)
        if data is None or servers is None:
            if remove:
                return Result(self.label, "skip", f"skipped: {problem}; remove \"{SERVER_NAME}\" by hand in {path}")
            return Result(
                self.label, "skip", f"skipped: {problem}; add this by hand to {path}:",
                snippet=self.snippet(entry),
            )

        existing = servers.get(SERVER_NAME)
        if remove:
            if SERVER_NAME not in servers:
                return Result(self.label, "none", "not set up, nothing to remove")
            new_servers = {k: v for k, v in servers.items() if k != SERVER_NAME}
            verb, past = "remove", "removed"
        else:
            assert entry is not None
            if existing == entry:
                return Result(self.label, "ok", "already set up", restart=self.label)
            new_servers = dict(servers)
            new_servers[SERVER_NAME] = entry  # replaces in place, or appends at the end
            verb, past = ("update", "updated") if SERVER_NAME in servers else ("add", "added")

        new_data = dict(data)
        new_data[self.servers_key] = new_servers  # keeps its position if the key existed

        if dry_run:
            return Result(self.label, "ok", f"would {verb} ({path})")
        try:
            text = _dump(new_data)
        except ValueError as exc:  # e.g. a lone surrogate; checked before any backup is made
            return Result(self.label, "skip", f"skipped: {exc}; add this by hand to {path}:", snippet=self.snippet(entry))
        try:
            if path.exists():
                _backup_once(path)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, text, expect=raw)
        except ChangedMeanwhile:
            return Result(
                self.label, "fail",
                f"{self.label} changed its settings while we were editing them; nothing was written. "
                "Run setup again.",
            )
        except OSError as exc:
            return Result(self.label, "fail", f"couldn't write {path}: {exc.strerror or exc}")
        return Result(self.label, "ok", past, changed=True, hint=self.restart_hint, restart=self.label)


def _is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except (OSError, RuntimeError):  # no permission, a symlink loop...
        return False


def _claude_named(folder: Path) -> list[Path]:
    """The folders in `folder` named after Claude's Windows package (Claude_<publisher id>), by name."""
    try:
        found = sorted(p for p in folder.iterdir() if p.name.lower().startswith("claude_"))
    except (OSError, RuntimeError):
        return []
    return [p for p in found if _is_dir(p)]


def _claude_desktop_dirs(ctx: Context) -> tuple[Path, ...]:
    """The folders Claude Desktop may keep its settings and extensions in, the usual one first. On Windows it
    depends on how the app was installed: %APPDATA%\\Claude, or a folder named after its package in
    %LOCALAPPDATA%\\Claude-Data (seen on a player's computer, December 2026), or that package's own copy of
    %APPDATA% (reported by users). A computer can have more than one, so all that exist count."""
    usual = ctx.app_data() / "Claude"
    if ctx.platform != "win32":
        return (usual,)
    local = ctx.local_app_data()
    packaged = [p / "LocalCache" / "Roaming" / "Claude" for p in _claude_named(local / "Packages")]
    out = [usual]
    for p in (*_claude_named(local / "Claude-Data"), *packaged):
        try:
            if _is_dir(p) and not any(_is_dir(q) and p.samefile(q) for q in out):  # (one may be a link to another)
                out.append(p)
        except (OSError, RuntimeError):
            continue
    return tuple(out)


def _vscode_user_dir(ctx: Context) -> Path:
    return ctx.app_data() / "Code" / "User"


def _copilot_home(ctx: Context) -> Path:
    """VS Code's Copilot settings folder (shared with the Copilot CLI): $COPILOT_HOME, else ~/.copilot."""
    moved = ctx.env.get("COPILOT_HOME")
    return Path(moved).expanduser() if moved else ctx.home / ".copilot"


def _devin_dir(ctx: Context) -> Path:
    """Devin Desktop's (formerly Windsurf) settings: ~/.config/devin, or %APPDATA%\\devin on Windows."""
    return ctx.app_data() / "devin" if ctx.platform == "win32" else ctx.home / ".config" / "devin"


# Older settings files that older versions of an app still read (see FileClient.legacy)
_VSCODE_PROFILE = FileClient(
    "vscode", "VS Code", "servers", "restart VS Code to load it",
    lambda ctx: _vscode_user_dir(ctx) / "mcp.json", _vscode_user_dir, vscode_style=True,
)
_WINDSURF = FileClient(
    "devin", "Devin Desktop", "mcpServers", "restart Devin Desktop to load it",
    lambda ctx: ctx.home / ".codeium" / "windsurf" / "mcp_config.json",
    lambda ctx: ctx.home / ".codeium" / "windsurf",
)


FILE_CLIENTS: dict[str, FileClient] = {
    c.name: c
    for c in (
        FileClient(
            "cursor", "Cursor", "mcpServers", "restart Cursor to load it",
            lambda ctx: ctx.home / ".cursor" / "mcp.json", lambda ctx: ctx.home / ".cursor",
        ),
        # (Copilot's own file, "Global > Copilot Global" in VS Code; the Copilot CLI reads it too)
        FileClient(
            "vscode", "VS Code", "mcpServers", "restart VS Code to load it",
            lambda ctx: _copilot_home(ctx) / "mcp-config.json", _vscode_user_dir, vscode_style=True,
            legacy=_VSCODE_PROFILE,
        ),
        FileClient(
            "devin", "Devin Desktop", "mcpServers", "restart Devin Desktop to load it",
            lambda ctx: _devin_dir(ctx) / "mcp_config.json", _devin_dir, legacy=_WINDSURF,
            legacy_only_note="If this is still Windsurf (not yet Devin Desktop), it reads only {path}: "
                             "add the same entry there by hand.",
        ),
        # (its app, IDE and agy CLI share this file)
        FileClient(
            "antigravity", "Antigravity", "mcpServers", "restart Antigravity to load it",
            lambda ctx: ctx.home / ".gemini" / "config" / "mcp_config.json",
            lambda ctx: (ctx.home / ".gemini" / "config", ctx.home / ".gemini" / "antigravity"),
        ),
    )
}


# --------------------------------------------------------------------------- Claude Code (via its CLI)


class ClaudeCodeClient:
    name = "claude-code"
    label = "Claude Code"
    restart_hint = "start a new Claude Code session to load it"

    def _claude(self, ctx: Context) -> str | None:
        return ctx.which("claude")

    @staticmethod
    def _plugin_on(ctx: Context, claude: str) -> bool:
        """Whether the Exalt Engine plugin is installed for the user (in every project, as setup's entry is)
        and turned on. Claude Code runs a plugin's server beside a `claude mcp add` one (their commands
        differ), so with the plugin setup adds nothing. One installed for a project only doesn't count. An
        older Claude Code without `plugin list`, or any answer we can't read, counts as no plugin."""
        try:
            r = ctx.run([claude, "plugin", "list", "--json"])
            plugins = json.loads(r.stdout) if r.returncode == 0 else []
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        if not isinstance(plugins, list):
            return False
        return any(isinstance(p, dict) and isinstance(p.get("id"), str)
                   and p["id"].partition("@")[0] == PLUGIN_NAME and p.get("enabled") is True
                   and p.get("scope") == "user" for p in plugins)

    def detected(self, ctx: Context) -> bool:
        return self._claude(ctx) is not None

    def _get(self, ctx: Context, claude: str) -> tuple[bool, str | None, str | None]:
        """(exists, command, args-as-one-string) from `claude mcp get`."""
        r = ctx.run([claude, "mcp", "get", SERVER_NAME])
        if r.returncode != 0:
            return False, None, None
        command = args = None
        for line in r.stdout.splitlines():
            key, sep, value = line.strip().partition(":")
            if not sep:
                continue
            if key == "Command":
                command = value.strip()
            elif key == "Args":
                args = value.strip()
        return True, command, args

    @staticmethod
    def _matches(command: str | None, args: str | None, entry: dict[str, Any]) -> bool:
        if command is None:  # couldn't read the details; trust that it's there
            return True
        return command == entry["command"] and (args or "") == " ".join(entry["args"])

    def status(self, ctx: Context, entry: dict[str, Any] | None) -> tuple[str, str]:
        claude = self._claude(ctx)
        if claude is None:
            return "none", "not installed"
        exists, command, args = self._get(ctx, claude)
        if self._plugin_on(ctx, claude):
            if exists:
                return "skip", f"has the Exalt Engine plugin and setup's entry too (two copies: {PLUGIN_REMOVE_SETUP})"
            return "ok", "has the Exalt Engine plugin"
        if not exists:
            return "none", "installed, not set up yet"
        if entry is not None and not self._matches(command, args, entry):
            return "ok", "set up (older settings; run setup to update)"
        return "ok", "set up"

    def snippet(self, entry: dict[str, Any] | None) -> str:
        if entry is None:
            return ""
        return f"claude mcp add --scope user {SERVER_NAME} -- " + " ".join(
            _shell_quote(x) for x in [entry["command"], *entry["args"]]
        )

    def apply(self, ctx: Context, entry: dict[str, Any] | None, *, remove: bool, dry_run: bool) -> Result:
        claude = self._claude(ctx)
        if claude is None:
            if remove:
                return Result(self.label, "none", "not installed")
            return Result(
                self.label, "fail",
                "couldn't find the 'claude' command; install Claude Code first, or run this yourself:",
                snippet=self.snippet(entry),
            )
        exists, command, args = self._get(ctx, claude)
        plugin = self._plugin_on(ctx, claude)

        if remove:
            # setup's own entry only; the plugin is Claude Code's to remove
            notes = ("The Exalt Engine plugin stays: remove it with /plugin in Claude Code.",) if plugin else ()
            if not exists:
                return Result(self.label, "none", "not set up, nothing to remove", notes=notes)
            if dry_run:
                return Result(self.label, "ok", "would remove", notes=notes)
            r = ctx.run([claude, "mcp", "remove", "--scope", "user", SERVER_NAME])
            if r.returncode != 0:
                return Result(self.label, "fail", f"couldn't remove it: {_first_line(r.output)}", notes=notes)
            return Result(self.label, "ok", "removed", changed=True, hint=self.restart_hint, restart=self.label,
                          notes=notes)

        if plugin:
            if exists:
                return Result(self.label, "skip", "has the Exalt Engine plugin, and setup's own entry too",
                              notes=("That's two copies, so every tool shows twice. Keep the plugin and take "
                                     f"setup's out with: {PLUGIN_REMOVE_SETUP}",))
            return Result(self.label, "ok", "has the Exalt Engine plugin, so setup leaves it alone")

        assert entry is not None
        if exists and self._matches(command, args, entry):
            return Result(self.label, "ok", "already set up", restart=self.label)
        if dry_run:
            return Result(self.label, "ok", "would update" if exists else "would add")
        if exists:
            # Ours by name but different (e.g. old command): replace it. If it lives in another
            # scope this fails harmlessly and the add below reports what's going on.
            ctx.run([claude, "mcp", "remove", "--scope", "user", SERVER_NAME])
        r = ctx.run([claude, "mcp", "add", "--scope", "user", SERVER_NAME, "--", entry["command"], *entry["args"]])
        if r.returncode == 0:
            return Result(
                self.label, "ok", "updated" if exists else "added",
                changed=True, hint=self.restart_hint, restart=self.label,
            )
        if "already exists" in r.output.lower():
            return Result(self.label, "ok", "already set up", restart=self.label)
        return Result(
            self.label, "fail", f"'claude mcp add' failed: {_first_line(r.output)}; run this yourself:",
            snippet=self.snippet(entry),
        )


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:200]
    return "no details"


def _shell_quote(s: str) -> str:
    if s and all(c.isalnum() or c in "@%+=:,./-_\\" for c in s):
        return s
    return '"' + s.replace('"', '\\"') + '"'


CLAUDE_CODE = ClaudeCodeClient()


def _small_json(path: Path) -> Any:
    """A small JSON file Claude Desktop keeps, or None: missing, not a plain file (a FIFO would block),
    over 1 MB, unreadable or not JSON."""
    try:
        if not path.is_file() or path.stat().st_size > 1_000_000:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, ValueError):  # ValueError covers bad UTF-8 too
        return None


class ClaudeDesktopClient:
    """The Exalt Engine desktop extension (.mcpb) is Claude Desktop's easy route: no uv to install, and
    turning it off and on updates it. setup looks for it and says where to get it if it's missing; it never
    touches the extension itself, and writes claude_desktop_config.json only to take our entry out (below).

    Claude Desktop also runs the mcpServers in that file, in Chat too (tried in Claude Desktop 19.39161 on
    macOS, 21 December 2026), so an "exalt-engine" entry there (from an earlier setup, or added by hand)
    works on its own. setup leaves such an entry alone unless the extension is installed and on: then
    both would run and every tool would show up twice, so it takes the entry out, keeping everything else
    in the file. --remove always takes it out."""

    name = "claude-desktop"
    label = "Claude Desktop"
    restart_hint = "restart Claude Desktop"

    def configs(self, ctx: Context) -> list[FileClient]:
        """Its settings file in each folder it may use (_claude_desktop_dirs): only read, and written only to
        take our entry out (see the class docstring)."""
        return [FileClient("claude-desktop", self.label, "mcpServers", self.restart_hint,
                           lambda _, d=d: d / "claude_desktop_config.json", lambda _, d=d: d)
                for d in _claude_desktop_dirs(ctx)]

    def detected(self, ctx: Context) -> bool:
        return bool(self._folders(ctx))

    @staticmethod
    def _folders(ctx: Context) -> list[Path]:
        """Those of its folders that are there. More than one: some may be left over from an older install, which
        Claude no longer reads, and nothing says which."""
        return [d for d in _claude_desktop_dirs(ctx) if _is_dir(d)]

    def extension(self, ctx: Context) -> tuple[str, bool] | None:
        """(folder name, turned on) of the installed Exalt Engine extension, else None.

        Desktop unpacks each extension into its own folder in "Claude Extensions" (on a Mac,
        local.mcpb.<author>.<name>), so we go by the name in each one's manifest.json, not by the folder name.
        Its on/off switch is "isEnabled" in "Claude Extensions Settings/<folder>.json"; when that can't be
        read we take it as on. With more than one copy (the release and a dev copy) one that is on wins.
        Where Claude has more than one folder, the switch may be in another one than the extension's."""
        copies = [(name, on) for _, name, on in self._extensions(ctx)]
        return next((c for c in copies if c[1]), copies[0] if copies else None)

    @staticmethod
    def _extensions(ctx: Context) -> list[tuple[Path, str, bool]]:
        """Every copy of our extension: (Claude's folder, the extension's folder name, turned on)."""
        roots = _claude_desktop_dirs(ctx)
        folders: list[tuple[Path, Path]] = []
        for root in roots:
            try:
                folders += [(root, p) for p in sorted((root / "Claude Extensions").iterdir()) if _is_dir(p)]
            except (OSError, RuntimeError):
                continue
        found = []
        for root, folder in folders:
            data = _small_json(folder / "manifest.json")
            if not isinstance(data, dict) or data.get("name") not in DESKTOP_EXTENSION_NAMES:
                continue
            switches = (_small_json(r / "Claude Extensions Settings" / f"{folder.name}.json")
                        for r in (root, *(r for r in roots if r != root)))
            settings = next((s for s in switches if s is not None), None)
            found.append((root, folder.name, not (isinstance(settings, dict) and settings.get("isEnabled") is False)))
        return found

    def _beside_extension(self, ctx: Context) -> list[FileClient]:
        """The settings files in a folder that has the extension, turned on: an entry there runs a second copy. One
        in another folder may be all that Claude reads, so it stays."""
        on = [root for root, _, is_on in self._extensions(ctx) if is_on]
        return [c for c in self.configs(ctx) if c.config_path(ctx).parent in on]

    def _folders_note(self, ctx: Context) -> str:
        """Which folder has the extension (turned on, if one is), when Claude has more than one folder and not all
        of them do."""
        copies, folders = self._extensions(ctx), self._folders(ctx)
        have = {root for root, _, on in copies if on} or {root for root, _, _ in copies}
        if not have or all(f in have for f in folders):
            return ""
        beside = [c.config_path(ctx) for c in self._beside_extension(ctx)]
        entries = [str(p) for c in self.configs(ctx) if self._entry_in(ctx, c)[0] != "none"
                   and (p := c.config_path(ctx)) not in beside]
        left = (f' The "{SERVER_NAME}" entry in {" and ".join(entries)} is left alone: if Claude then lists every tool '
                "twice, remove it there by hand." if entries else "")
        return (f"Claude has {len(folders)} folders on this computer, and the extension is in "
                f"{' and '.join(str(f) for f in folders if f in have)}. If Claude doesn't show Exalt Engine, "
                f"{DESKTOP_GET_EXTENSION}.{left}")

    def _old_entry(self, ctx: Context, configs: list[FileClient] | None = None) -> str:
        """What its settings files (or only `configs`) have of ours: "entry", "unreadable" or "none" (see _entry_in)."""
        states = [self._entry_in(ctx, c)[0] for c in (self.configs(ctx) if configs is None else configs)]
        return next((s for s in ("entry", "unreadable") if s in states), "none")

    @staticmethod
    def _entry_in(ctx: Context, config: FileClient) -> tuple[str, str]:
        """Whether a settings file has our entry: ("entry", ""), ("unreadable", why) when we can't edit
        the file but it mentions us, or ("none", ""). Never raises: a file we can't look at has none."""
        path = config.config_path(ctx)
        try:
            if not path.exists():  # (a broken link too)
                return "none", ""
            _, servers, problem = config._load(path)
            if servers is not None:
                return ("entry", "") if SERVER_NAME in servers else ("none", "")
            raw = path.read_bytes()
        except (OSError, RuntimeError):
            return "none", ""
        return ("unreadable", problem) if f'"{SERVER_NAME}"'.encode() in raw else ("none", "")

    def _take_out_old_entry(self, ctx: Context, dry_run: bool, remove: bool) -> tuple[str, tuple[str, ...], bool]:
        """Remove our entry from its settings files (only beside the extension, unless `remove`): (state, notes,
        changed), state being the worst of theirs:
        "none" (there was none), "done", "manual" (the user has to do it by hand) or "fail"."""
        done = [self._take_out_of(ctx, c, dry_run, remove)
                for c in (self.configs(ctx) if remove else self._beside_extension(ctx))]
        state = max((s for s, _, _ in done), key=("none", "done", "manual", "fail").index)
        return state, tuple(note for _, note, _ in done if note), any(changed for _, _, changed in done)

    def _take_out_of(self, ctx: Context, config: FileClient, dry_run: bool, remove: bool) -> tuple[str, str, bool]:
        path = config.config_path(ctx)
        state, problem = self._entry_in(ctx, config)
        if state == "none":
            return "none", "", False
        if state == "unreadable":
            why = "" if remove else ", which runs a second copy beside the extension"
            return "manual", (f'Its settings file ({path}) has an "{SERVER_NAME}" entry{why}, but '
                              f"{problem.removeprefix('its config file ')}: remove it there by hand."), False
        r = config.apply(ctx, None, remove=True, dry_run=dry_run)
        if r.status == "ok":
            verb = "Would remove" if dry_run else "Removed"
            why = "" if remove else ": the extension runs Exalt Engine, so the entry would run a second copy"
            return "done", (f'{verb} the "{SERVER_NAME}" entry from {path}{why} '
                            "(the file's other settings are kept)."), r.changed
        return ("fail" if r.status == "fail" else "manual"), \
            f'The "{SERVER_NAME}" entry in {path} is still there: {r.text}', False

    def status(self, ctx: Context, entry: dict[str, Any] | None) -> tuple[str, str]:
        """For --list: ("ok"|"none"|"skip", text)."""
        if not self.detected(ctx):
            return "none", "not installed"
        ext = self.extension(ctx)
        state = self._old_entry(ctx, self._beside_extension(ctx) if ext is not None and ext[1] else None)
        if ext is not None and ext[1]:
            twice = {"entry": "; its settings file also has an entry, which runs a second copy (run setup to remove it)",
                     "unreadable": "; its settings file also has an entry, which runs a second copy (remove it by hand)"}
            return "ok", f"extension installed{twice.get(state, '')}"
        if state == "entry":
            off = "; the extension is installed but turned off" if ext is not None else ""
            return "ok", f"set up in its settings file{off}"
        if ext is None:
            return "skip", f"extension not installed: {DESKTOP_GET_EXTENSION}"
        return "skip", "extension installed but turned off (turn it on in Claude's Settings > Desktop app > Extensions)"

    def apply(self, ctx: Context, entry: dict[str, Any] | None, *, remove: bool, dry_run: bool) -> Result:
        ext = self.extension(ctx)
        if not remove and not (ext is not None and ext[1]) and self._old_entry(ctx) == "entry":
            # The entry is how Claude Desktop runs Exalt Engine here: leave it, and point at the extension
            if ext is None:
                hint = (f"The Exalt Engine extension is easier to keep up to date: {DESKTOP_GET_EXTENSION}. "
                        "Run setup again once it's on, and it takes this entry out so Exalt Engine doesn't run twice.")
            else:
                hint = ("The Exalt Engine extension is installed but turned off. If you turn it on in Claude's "
                        "Settings > Desktop app > Extensions, run setup again: it takes this entry out so Exalt "
                        "Engine doesn't run twice.")
            notes = (hint,)
            folders = self._folders(ctx)
            if len(folders) > 1:
                where = " and ".join(str(c.config_path(ctx)) for c in self.configs(ctx)
                                     if self._entry_in(ctx, c)[0] == "entry")
                notes = (f"Claude has {len(folders)} folders on this computer; Exalt Engine is set up in {where}. If Claude "
                         "doesn't show it, use the extension.", hint)
            return Result(self.label, "ok", "set up in its settings file", notes=notes)
        if remove or (ext is not None and ext[1]):
            state, notes, changed = self._take_out_old_entry(ctx, dry_run, remove)
        else:  # nothing to take out, or a file we can't read: leave it be
            state, notes, changed = "none", (), False
        if remove:
            if ext is not None:
                text = "the extension stays: uninstall Exalt Engine in Claude's Settings > Desktop app > Extensions"
                status = "fail" if state == "fail" else "skip"
            elif state == "none":
                return Result(self.label, "none", "not set up, nothing to remove")
            else:
                text = {"done": "would remove its settings-file entry" if dry_run else "removed its settings-file entry",
                        "manual": "its settings-file entry needs removing by hand",
                        "fail": "couldn't remove its settings-file entry"}[state]
                status = {"done": "ok", "manual": "skip", "fail": "fail"}[state]
            return Result(self.label, status, text, changed=changed, restart=self.label if changed else "", notes=notes)

        if ext is None:
            status, text = "skip", f"install the extension: {DESKTOP_GET_EXTENSION}"
        elif not ext[1]:
            status, text = ("skip", "extension installed but turned off: turn it on in Claude's "
                            "Settings > Desktop app > Extensions")
        else:
            status, text = "ok", "extension installed"
        if state in ("manual", "fail") and status == "ok":
            status = "skip" if state == "manual" else "fail"
        elif state == "fail":
            status = "fail"
        if note := self._folders_note(ctx):
            notes = (*notes, note)
        # "Next: restart ..." only when the extension is there to load
        restart = self.label if changed and ext is not None and ext[1] else ""
        return Result(self.label, status, text, changed=changed, restart=restart, notes=notes)


CLAUDE_DESKTOP = ClaudeDesktopClient()

Client = FileClient | ClaudeCodeClient | ClaudeDesktopClient


def all_clients() -> dict[str, Client]:
    """Every supported client, in display order."""
    return {
        "claude-desktop": CLAUDE_DESKTOP,
        "claude-code": CLAUDE_CODE,
        "cursor": FILE_CLIENTS["cursor"],
        "vscode": FILE_CLIENTS["vscode"],
        "devin": FILE_CLIENTS["devin"],
        "antigravity": FILE_CLIENTS["antigravity"],
    }


# --------------------------------------------------------------------------- output


class Printer:
    def __init__(self, out: TextIO) -> None:
        self.out = out
        enc = getattr(out, "encoding", None) or "ascii"
        try:
            "✓–✗".encode(enc)
            fancy = True
        except (UnicodeEncodeError, LookupError):
            fancy = False
        self.markers = (
            {"ok": "✓", "none": "–", "skip": "!", "fail": "✗"}
            if fancy
            else {"ok": "+", "none": "-", "skip": "!", "fail": "x"}
        )

    def line(self, text: str = "") -> None:
        try:
            print(text, file=self.out)
        except UnicodeEncodeError:  # e.g. an accented user name on an old console
            enc = getattr(self.out, "encoding", None) or "ascii"
            print(text.encode(enc, "replace").decode(enc), file=self.out)

    def result(self, r: Result) -> None:
        text = r.text + (f"   ({r.hint})" if r.hint else "")
        self.line(f"  {self.markers[r.status]} {r.label:<16} {text}")
        if r.snippet:
            for s in r.snippet.splitlines():
                self.line(f"      {s}")
        for note in r.notes:
            self.line(f"      {note}")


def _join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="exalt-engine setup",
        allow_abbrev=False,  # entry.py decides on exact flags whether to run the engine check
        description="Connect Exalt Engine to the AI apps on this computer (Claude Code, Cursor, VS Code, "
        "Devin Desktop (formerly Windsurf), Antigravity), and check Claude Desktop's Exalt Engine extension.",
    )
    p.add_argument(
        "--client", action="append", choices=CLIENT_NAMES + tuple(CLIENT_ALIASES), metavar="NAME",
        help="only set up this app, even if we can't find it (repeatable): " + ", ".join(CLIENT_NAMES)
        + " (windsurf means devin)",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="show which apps we found and whether they're set up")
    mode.add_argument("--remove", action="store_true", help="remove Exalt Engine from the apps")
    mode.add_argument("--print-config", action="store_true", help="print JSON to add Exalt Engine to other apps by hand")
    p.add_argument("--dry-run", action="store_true", help="show what would change without changing anything")
    p.add_argument(
        "--pin", action="store_true",
        help="use the exact installed version instead of always the latest one",
    )
    return p


def server_args(ctx: Context, pin: bool, printer: Printer) -> list[str]:
    if pin:
        v = ctx.version()
        if v:
            # serve --pinned: the server says to run setup again to update, not to restart
            return [f"{PACKAGE}=={v}", "serve", "--pinned"]
        printer.line("Note: couldn't tell which version is installed, so using the latest instead of pinning.")
    return [f"{PACKAGE}@latest"]


def main(argv: list[str] | None = None, *, ctx: Context | None = None, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # --help or a usage error; argparse already printed why
        return exc.code if isinstance(exc.code, int) else 2
    ctx = ctx or Context.from_system()
    printer = Printer(out)
    clients = all_clients()
    chosen = list(dict.fromkeys(CLIENT_ALIASES.get(n, n) for n in args.client)) if args.client else None
    targets = [clients[n] for n in chosen] if chosen else list(clients.values())

    # Claude Desktop's extension brings its own uv, so checking on it alone doesn't need uvx here
    needs_uvx = args.print_config or not (args.list or args.remove or all(c is CLAUDE_DESKTOP for c in targets))
    uvx = find_uvx(ctx)
    if needs_uvx and uvx is None:
        printer.line(uv_install_hint(ctx))
        return 1
    srv_args = server_args(ctx, args.pin, printer) if uvx else []

    def entry_for(c: Client) -> dict[str, Any] | None:
        if uvx is None or c is CLAUDE_DESKTOP:
            return None
        if isinstance(c, FileClient):
            return c.entry(uvx, srv_args)
        return {"command": uvx, "args": srv_args}

    if args.print_config:
        assert uvx is not None
        printer.line("Add this to your AI app's MCP settings. Most apps use \"mcpServers\" like below;")
        printer.line("VS Code also wants \"type\": \"stdio\" in the entry (and its older profile mcp.json")
        printer.line("uses \"servers\" instead of \"mcpServers\").")
        printer.line(_dump({"mcpServers": {SERVER_NAME: {"command": uvx, "args": srv_args}}}).rstrip("\n"))
        printer.line(f"(For Claude Desktop, the Exalt Engine extension is easier: {DESKTOP_EXTENSION_URL})")
        return 0

    if args.list:
        printer.line("Exalt Engine: AI apps on this computer")
        for c in targets:
            try:
                status, text = c.status(ctx, entry_for(c))
            except (OSError, RuntimeError) as exc:
                status, text = "fail", f"couldn't read its config file: {exc}"
            printer.result(Result(c.label, status, text))
        if chosen is None:
            printer.line(CHATGPT_NOTE)
        return 0

    title = "Exalt Engine " + ("removal" if args.remove else "setup") + (" (dry run, nothing changed)" if args.dry_run else "")
    printer.line(title)

    results: list[Result] = []
    for c in targets:
        try:
            if chosen is None and not c.detected(ctx):
                r = Result(c.label, "none", "not installed")
            else:
                r = c.apply(ctx, entry_for(c), remove=args.remove, dry_run=args.dry_run)
        except (OSError, RuntimeError) as exc:  # e.g. a symlink loop or no permission
            r = Result(c.label, "fail", f"couldn't use its config file: {exc}")
        if args.pin and c is CLAUDE_DESKTOP and r.status != "none" and not args.remove:
            r = replace(r, notes=(*r.notes, DESKTOP_PIN_NOTE))
        results.append(r)
        printer.result(r)
    if chosen is None:
        printer.line(CHATGPT_REMOVE_NOTE if args.remove else CHATGPT_NOTE)

    # An app we skipped (e.g. a config file with comments) needs one manual step,
    # shown above; it doesn't make the whole setup a failure.
    failed = any(r.status == "fail" for r in results)
    if any(r.status == "skip" for r in results) and not args.dry_run:
        printer.line("Some apps need one manual step: see the lines marked above.")
    if ctx.portraits is not None and not (args.dry_run or args.remove):
        printer.line(ctx.portraits())
    if ctx.icons is not None and not (args.dry_run or args.remove):
        printer.line(ctx.icons())
    if args.dry_run:
        printer.line("Run again without --dry-run to make these changes.")
    elif args.remove:
        changed = [r.label for r in results if r.changed]
        if changed:
            printer.line(f"Done. Restart {_join_names(changed)} to finish.")
    elif not any(r.status != "none" for r in results):
        printer.line("No supported AI apps found. Set one up anyway with --client NAME,")
        printer.line("or run with --print-config and paste the result into your app's MCP settings.")
    else:
        apps = [r.restart for r in results if r.restart and r.changed]
        if apps:
            printer.line(f'Next: restart {_join_names(apps)}, then ask your AI to "{EXAMPLE_ASK}".')
        elif any(r.status == "ok" for r in results):
            printer.line(f'Next: open your AI app and ask it to "{EXAMPLE_ASK}".')
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
