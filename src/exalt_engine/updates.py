"""Tell the player when a newer Exalt Engine is out, and how to get it.

At most once a day, in the background a few seconds after the server starts, PyPI is asked for the newest
version (the same place `uvx exalt-engine@latest` installs from). When it is newer than this one, the newer
release's data/meta.json is read once from GitHub, to say whether it brings a Path of Building update and
which version. Both answers are kept in update-check.json in the data folder; results only read that file,
so nothing ever waits for the network. Offline, or on any failure, nothing is said and it tries again the
next day.

Only the version requests go out: no ids, builds, paths or app names. EXALT_UPDATE_CHECK=off turns it off;
EXALT_UPDATE_CHECK=pinned (or `exalt-engine serve --pinned`, which `setup --pin` writes) says the install
is pinned to a version, so a restart doesn't update it; EXALT_UPDATE_CHECK=plugin (or `serve --plugin`, which
the Claude Code plugin's .mcp.json runs) says it is pinned by the plugin, which updates it. Running from a
source checkout, it never checks.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import __version__

PYPI_URL = "https://pypi.org/pypi/exalt-engine/json"
META_URL = "https://raw.githubusercontent.com/kovza/exalt-engine/v{version}/src/exalt_engine/data/meta.json"
SETTING = "EXALT_UPDATE_CHECK"
CHECK_EVERY_S = 24 * 3600
RETRY_MISSING_S = 7 * 24 * 3600  # a version whose meta.json wasn't there (the repository private)
TIMEOUT_S = 5
START_DELAY_S = 5
KNOWN_FOR_S = 2 * CHECK_EVERY_S  # how long PyPI's last answer can say that this is the newest version
MAX_BYTES = 2_000_000  # PyPI's answer lists every release; a little meta.json is far smaller

_VERSION_RE = re.compile(r"\d{1,6}(?:\.\d{1,6}){0,3}")  # plain releases only (no pre-releases)
_POB_VERSION_RE = re.compile(r"\d{1,4}(?:\.\d{1,4}){1,3}")
_SHA_RE = re.compile(r"[0-9a-f]{40}")

_pinned_flag = False  # `serve --pinned`
_plugin_flag = False  # `serve --plugin`
_started = False
_lock = threading.Lock()


def mark_pinned(plugin: bool = False) -> None:
    global _pinned_flag, _plugin_flag
    _pinned_flag = True
    _plugin_flag = _plugin_flag or plugin


def setting() -> str:
    """off, plugin (pinned by the Claude Code plugin), pinned or on."""
    value = os.environ.get(SETTING, "").strip().lower()
    if value in ("off", "0", "false", "no"):
        return "off"
    if value == "plugin" or _plugin_flag:
        return "plugin"
    if value == "pinned" or _pinned_flag:
        return "pinned"
    return "on"


def from_source() -> bool:
    """Running from a checkout (an editable install, or not installed at all): never check."""
    from importlib import metadata

    try:
        dist = metadata.distribution("exalt-engine")
    except metadata.PackageNotFoundError:
        return True
    try:
        info = json.loads(dist.read_text("direct_url.json") or "{}")
    except ValueError:
        return False
    return bool(isinstance(info, dict) and isinstance(info.get("dir_info"), dict) and info["dir_info"].get("editable"))


def parse(version: Any) -> tuple[int, ...] | None:
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        return None
    return tuple(int(p) for p in version.split("."))


def newer(a: str, b: str) -> bool:
    """Whether version a is newer than version b (both plain releases)."""
    pa, pb = parse(a), parse(b)
    if pa is None or pb is None:
        return False
    width = max(len(pa), len(pb))
    return pa + (0,) * (width - len(pa)) > pb + (0,) * (width - len(pb))


def latest_release(pypi: Any) -> str | None:
    """The newest plain release in PyPI's answer that has files and isn't yanked."""
    releases = pypi.get("releases") if isinstance(pypi, dict) else None
    best: str | None = None
    for version, files in (releases.items() if isinstance(releases, dict) else ()):
        if parse(version) is None or not isinstance(files, list) or not files:
            continue
        if all(isinstance(f, dict) and f.get("yanked") for f in files):
            continue
        if best is None or newer(version, best):
            best = version
    return best


def own_meta() -> dict[str, Any]:
    try:
        data = json.loads((Path(__file__).parent / "data" / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _cache_path() -> Path:
    from .saved_builds import data_dir

    return data_dir() / "update-check.json"


def read_cache() -> dict[str, Any]:
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(data: dict[str, Any]) -> None:
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)  # (another server may be writing it too: the last one wins, whole)
    finally:
        tmp.unlink(missing_ok=True)


def _get_json(url: str) -> Any:
    """GET a JSON document; None when it isn't there (404). Raises on other failures."""
    import httpx

    from .patch_notes import USER_AGENT

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    with httpx.Client(timeout=TIMEOUT_S, headers=headers, follow_redirects=True) as client, \
            client.stream("GET", url) as r:
        if r.status_code == 404:
            return None
        r.raise_for_status()
        body = b""
        for chunk in r.iter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise ValueError("the answer is too big")
    return json.loads(body)


def _news(meta: Any) -> dict[str, str]:
    """What a release's meta.json says about its Path of Building (checked: shown to the player)."""
    if not isinstance(meta, dict):
        return {}
    out = {}
    if isinstance(meta.get("pobCommit"), str) and _SHA_RE.fullmatch(meta["pobCommit"]):
        out["pob_commit"] = meta["pobCommit"]
    if isinstance(meta.get("pobVersion"), str) and _POB_VERSION_RE.fullmatch(meta["pobVersion"]):
        out["pob_version"] = meta["pobVersion"]
    return out


def refresh(now: float | None = None, fetch=None) -> bool:
    """Ask PyPI (and GitHub, for a newer version not yet known) if the last check is a day old. Returns
    whether it asked. Failures are logged quietly and leave the last answer in place."""
    if setting() == "off":
        return False
    fetch = fetch or _get_json
    now = time.time() if now is None else now
    cache = read_cache()
    checked = cache.get("checked")
    if isinstance(checked, (int, float)) and 0 <= now - checked < CHECK_EVERY_S:
        return False
    log = logging.getLogger(__name__)
    try:
        latest = latest_release(fetch(PYPI_URL))
    except Exception as exc:  # noqa: BLE001 - offline, a timeout, a bad answer: say nothing
        log.info("update check: couldn't ask PyPI (%s)", exc)
        _save(cache, checked=now)
        return True
    news = cache.get("news") if isinstance(cache.get("news"), dict) else {}
    entry = news.get(latest) if isinstance(news.get(latest), dict) else None
    if latest and latest == __version__:
        news = {latest: _news(own_meta())}  # the newest is this one: what it brings is known here
    elif latest and newer(latest, __version__) and (
            entry is None or (not entry.get("pob_commit") and not 0 <= now - entry.get("asked", 0) < RETRY_MISSING_S)):
        try:
            meta = fetch(META_URL.format(version=latest))
            # a missing file (the repository private, 404) says nothing: asked again after a week
            news = {latest: _news(meta) or {"asked": now}}
        except Exception as exc:  # noqa: BLE001
            log.info("update check: couldn't read what %s brings (%s)", latest, exc)
    # another server (another app) may have learnt it meanwhile
    again = read_cache().get("news")
    if latest and latest not in news and isinstance(again, dict) and isinstance(again.get(latest), dict):
        news = {latest: again[latest]}
    _save({"latest": latest, "news": {k: v for k, v in news.items() if k == latest}, "answered": now}, checked=now)
    return True


def _save(data: dict[str, Any], *, checked: float) -> None:
    try:
        _write_cache({**data, "checked": checked})
    except OSError as exc:
        logging.getLogger(__name__).info("update check: couldn't keep the answer (%s)", exc)


def ensure_in_background() -> bool:
    """Start the check in the background (once per process). Never waits for it."""
    global _started
    if setting() == "off" or from_source():
        return False
    with _lock:
        if _started:
            return False
        _started = True

    def run() -> None:
        time.sleep(START_DELAY_S)
        try:
            refresh()
        except Exception as exc:  # noqa: BLE001 - never let it reach the server
            logging.getLogger(__name__).info("update check failed: %s", exc)

    threading.Thread(target=run, name="exalt-update-check", daemon=True).start()
    return True


# --- what the player is told -------------------------------------------------------------------------------

RESTART_STEPS = {
    "claude-desktop": "turn Exalt Engine off and on in Claude's Settings > Desktop app > Extensions, or quit Claude "
                      "fully and open it again",
    "claude-code": "run /mcp and reconnect exalt-engine, or start a new Claude Code session",
    "vscode": "run \"MCP: List Servers\" from the Command Palette, pick exalt-engine and Restart",
    "cursor": "turn exalt-engine off and on in Cursor's MCP settings",
}
GENERIC_STEP = "restart your AI app, or the Exalt Engine server in its settings"
# Where a plugin copy gets its update: the same plugin runs in Claude Code and in Codex (and the ChatGPT desktop app,
# which shares Codex's settings). Plain text: the card shows it as it is
PLUGIN_UPDATE_STEPS = {
    "claude-code": "run /plugin in Claude Code and update Exalt Engine there",
    "codex": "run codex plugin marketplace upgrade in a terminal, then start a new thread",
}
GENERIC_PLUGIN_STEP = ("update the plugin where you installed it: /plugin in Claude Code, or codex plugin marketplace "
                       "upgrade in a terminal for Codex and the ChatGPT desktop app, then start a new thread")


def app_kind(client_name: str | None) -> str | None:
    """Which app this is, from the name it gave when it connected (MCP clientInfo.name)."""
    name = (client_name or "").strip().lower()
    if name in ("claude-ai", "claude desktop", "claude-desktop"):
        return "claude-desktop"
    if name.startswith("claude-code") or name == "claude code":
        return "claude-code"
    if "visual studio code" in name or name.startswith("vscode"):
        return "vscode"
    if name.startswith("cursor"):
        return "cursor"
    if "codex" in name or "chatgpt" in name:  # Codex and the ChatGPT desktop app (which runs Codex)
        return "codex"
    return None


def notice(client_name: str | None = None) -> dict[str, str] | None:
    """{"version", "text"} when a newer version is out, else None. Reads only the kept answer."""
    mode = setting()
    if mode == "off" or from_source():
        return None
    cache = read_cache()
    latest = cache.get("latest")
    if not isinstance(latest, str) or not newer(latest, __version__):
        return None
    news = cache.get("news") if isinstance(cache.get("news"), dict) else {}
    known = news.get(latest) if isinstance(news.get(latest), dict) else None
    if known and known.get("pob_commit") and known["pob_commit"] != own_meta().get("pobCommit"):
        pob = known.get("pob_version")
        head = (f"Exalt Engine {latest} is out: it brings Path of Building {pob}."
                if pob else f"Exalt Engine {latest} is out: it brings a Path of Building update.")
    elif known and known.get("pob_commit"):
        head = f"Exalt Engine {latest} is out."
    else:
        head = f"A newer Exalt Engine ({latest}) is out."
    if mode == "plugin":
        # The plugin directory publishes a new version some time after PyPI has it, so not "update now"
        step = PLUGIN_UPDATE_STEPS.get(app_kind(client_name) or "", GENERIC_PLUGIN_STEP)
        tail = (f" This copy came with the Exalt Engine plugin, pinned to {__version__}: the plugin brings {latest} "
                f"once its update is out. To check, {step}.")
    elif mode == "pinned":
        tail = (f" This copy is pinned to {__version__}: to move to {latest}, run uvx exalt-engine setup again "
                "without --pin, or update it where you pinned it.")
    else:
        tail = f" Restart Exalt Engine to get it: {RESTART_STEPS.get(app_kind(client_name) or '', GENERIC_STEP)}."
    return {"version": latest, "text": head + tail}


def status(client_name: str | None = None, now: float | None = None) -> dict[str, str]:
    """The version running, for the Start wizard and for a player who asks: {"version", "state", "line"}, with "latest"
    and "how" (how to get it) when a newer one is out. Reads only the kept answer: "newest" is said only when PyPI
    named this very version lately, so with the check off, offline or not done yet the state is "unknown" and the line has only
    the version."""
    out = {"version": __version__, "state": "unknown", "line": f"Exalt Engine {__version__}"}
    if setting() == "off" or from_source():
        return out
    found = notice(client_name)
    if found:
        latest = found["version"]
        get_it = {"plugin": "the plugin's next update brings it", "pinned": f"this copy is pinned to {__version__}"}.get(
            setting(), "restart Exalt Engine to get it")
        return {**out, "state": "newer_out", "latest": latest, "how": found["text"],
                "line": f"Exalt Engine {__version__}. {latest} is out: {get_it}"}
    cache = read_cache()
    answered = cache.get("answered")
    now = time.time() if now is None else now
    # (the newest there is older than this one: this one was pulled back, or isn't out yet)
    same = parse(__version__) is not None and parse(cache.get("latest")) == parse(__version__)
    if same and isinstance(answered, (int, float)) and 0 <= now - answered < KNOWN_FOR_S:
        return {**out, "state": "newest", "line": f"Exalt Engine {__version__}, up to date"}
    return out
