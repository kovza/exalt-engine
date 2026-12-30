"""Bridge to a long-lived headless Path of Building process (lua/driver.lua).

One LuaJIT process is started lazily and reused; requests are serialised with a
lock. If PoB crashes or hangs past the timeout, the process is killed and a new
one is started on the next request.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

PACKAGE_DIR = Path(__file__).resolve().parent
LUA_DIR = PACKAGE_DIR / "lua"
REPO_ROOT = PACKAGE_DIR.parent.parent
# Release wheels ship Path of Building and a LuaJIT build inside the package.
BUNDLED_POB = PACKAGE_DIR / "_pob"
# The optimizer's search size in evaluations (lua/optimizer.lua's default): the same on every computer
MAX_EVALUATIONS = 12000
# When the most damaging build can't pay its main skill's mana cost, the extra evaluations the optimizer
# may spend buying sustain back (lua/optimizer.lua's default: half of max_evaluations)
SUSTAIN_EVALUATIONS = 6000
# Mana a second: a shortfall this small is float noise (lua/mana_sustain.lua's TOLERANCE)
SUSTAIN_TOLERANCE = 0.05
# Seconds: when no time_budget_s is given, the optimizer stops at this time even before its evaluations are
# done. Only a safety net for a very slow computer; the tests raise it (tests/conftest.py).
TIME_NET_S = 90.0
BUNDLED_LUAJIT = PACKAGE_DIR / "_bin" / ("luajit.exe" if sys.platform == "win32" else "luajit")


class PobError(RuntimeError):
    pass


class PobCrash(PobError):
    """The engine itself failed (crash, timeout, broken pipe, failed start), not the build it was given."""


# PoB failing to load one of its own files: the installation is incomplete or changed under the running
# engine (an update or reinstall), not anything about the build. An engine fault: tried again, not charged.
_MISSING_FILE = re.compile(r"LoadModule\(\) error loading '[^']*': [^\n]*No such file or directory|"
                           r"error loading module '[^']*' from file")


def _missing_pob_file(error: str) -> bool:
    return bool(_MISSING_FILE.search(error))


def _rel(path: Path, start: Path) -> str:
    """`path` relative to `start` when possible.

    LuaJIT on Windows opens files with the ANSI API, so an absolute path under a
    user name outside the system code page can't be opened. Relative paths from
    PoB's src folder avoid that; fall back to absolute (e.g. across drives).
    """
    try:
        return os.path.relpath(path, start)
    except ValueError:
        return str(path)


def _default_pob_dir() -> Path:
    """EXALT_POB_DIR, else the copy bundled in the wheel, else a dev checkout in vendor/."""
    env = os.environ.get("EXALT_POB_DIR")
    if env:
        return Path(env).expanduser()
    if (BUNDLED_POB / "src" / "HeadlessWrapper.lua").is_file():
        return BUNDLED_POB
    return REPO_ROOT / "vendor" / "PathOfBuilding-PoE2"


def _default_luajit() -> str:
    """EXALT_LUAJIT, else the LuaJIT bundled in the wheel, else one built into vendor/
    by scripts/build_luajit.sh, else `luajit` on PATH."""
    env = os.environ.get("EXALT_LUAJIT")
    if env:
        return env
    if BUNDLED_LUAJIT.is_file():
        if sys.platform != "win32" and not os.access(BUNDLED_LUAJIT, os.X_OK):
            try:  # some installers drop the executable bit
                BUNDLED_LUAJIT.chmod(0o755)
            except OSError:
                pass  # can't be changed: starting it reports the problem
        return str(BUNDLED_LUAJIT)
    built = REPO_ROOT / "vendor" / "luajit" / "bin" / BUNDLED_LUAJIT.name
    if built.is_file():
        return str(built)
    return "luajit"


def _intel_program(path: str) -> bool:
    """Whether a Mac program is for Intel only (a universal one has another header, and runs as it should)."""
    found = shutil.which(path)
    try:
        with open(found or path, "rb") as f:
            head = f.read(8)
    except OSError:
        return False
    return head == b"\xcf\xfa\xed\xfe\x07\x00\x00\x01"  # 64-bit Mach-O, x86_64


def _apple_chip() -> bool:
    """Whether this Mac has an Apple chip, also when asked from a translated Python (platform.machine() says Intel there)."""
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.stdout.strip() == "1"  # (an Intel Mac doesn't have it)


def translated_note(luajit: str) -> str | None:
    """What to tell someone whose engine is an Intel program on an Apple chip, which macOS translates (Rosetta); None when it
    isn't. The wheel uv installs, and the LuaJIT in it, follow the Python it picked, which can be an Intel one left from earlier:
    uv takes the newest it has, and of two equally new ones the Apple chip's."""
    if sys.platform != "darwin" or not _intel_program(luajit) or not _apple_chip():
        return None
    slow = "but this Mac has an Apple chip. It works, but scoring is several times slower (about 8 times in our test)."
    if luajit != str(BUNDLED_LUAJIT):
        return f"The LuaJIT that Exalt Engine uses ({luajit}) is made for Intel Macs, {slow} Use one made for Apple chips."
    python = f"cpython-{sys.version_info[0]}.{sys.version_info[1]}-macos"
    return (f"Exalt Engine runs on a Python made for Intel Macs, {slow} To fix it, run this in Terminal, then restart your AI app:\n"
            f"    uv python install {python}-aarch64\n"
            "(If Terminal doesn't know uv, install it first from https://docs.astral.sh/uv/)\n"
            f"If this message stays, remove the Intel Python too (other programs may use it):\n"
            f"    uv python uninstall {python}-x86_64\n"
            "If that doesn't help either, uv itself may be the Intel one: in Finder, select Terminal, File > Get Info, and "
            "untick Open using Rosetta if it's ticked. Then install uv again from the page above and run `uvx exalt-engine setup` again.")


class PobEngine:
    def __init__(
        self,
        pob_dir: Path | None = None,
        luajit: str | None = None,
        timeout: float = 90.0,
        boot_timeout: float = 120.0,
    ) -> None:
        # Resolved, like LUA_DIR: the relative paths in lua_env() are computed lexically
        # but followed by the OS from the real directory, so a symlinked PoB folder
        # would otherwise point them at the wrong place (or another checkout's glue).
        self.pob_dir = Path(pob_dir or _default_pob_dir()).expanduser().resolve()
        self.luajit = luajit or _default_luajit()
        self.timeout = timeout
        self.boot_timeout = boot_timeout
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=60)
        self._lock = threading.Lock()
        self._next_id = 1
        self._tree_nodes: frozenset[int] | None = None

    # -- process management -------------------------------------------------

    def _check_install(self) -> None:
        if not (self.pob_dir / "src" / "HeadlessWrapper.lua").is_file():
            raise PobCrash(
                f"Path of Building not found at {self.pob_dir}. Reinstall exalt-engine, or in a "
                "source checkout run scripts/setup_pob.sh (or set EXALT_POB_DIR)."
            )
        if not shutil.which(self.luajit):
            raise PobCrash(
                f"LuaJIT executable '{self.luajit}' not found. Reinstall exalt-engine, or in a "
                "source checkout install luajit or set EXALT_LUAJIT."
            )

    def lua_env(self) -> dict[str, str]:
        """Environment for running a Lua script in headless PoB. Its paths are relative,
        so the working directory must be <PoB>/src."""
        env = dict(os.environ)
        cwd = self.pob_dir / "src"
        env["LUA_PATH"] = ";".join(
            [
                _rel(LUA_DIR, cwd) + os.sep + "?.lua",
                _rel(self.pob_dir / "runtime" / "lua", cwd) + os.sep + "?.lua",
                _rel(self.pob_dir / "runtime" / "lua", cwd) + os.sep + "?" + os.sep + "init.lua",
                ";",
            ]
        )
        # No native modules: lua/lua-utf8.lua stands in for the luautf8 rock.
        env["LUA_CPATH"] = ""
        return env

    def _start(self) -> None:
        self._check_install()
        env = self.lua_env()
        self._lines = queue.Queue()
        self._proc = subprocess.Popen(
            [self.luajit, _rel(LUA_DIR / "driver.lua", self.pob_dir / "src")],
            cwd=str(self.pob_dir / "src"),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        proc = self._proc
        threading.Thread(target=self._pump_stdout, args=(proc, self._lines), daemon=True).start()
        threading.Thread(target=self._pump_stderr, args=(proc,), daemon=True).start()
        ready = self._read_response(0, self.boot_timeout)
        if not ready.get("ok"):
            self._kill()
            raise PobCrash(f"PoB failed to start: {ready.get('error')}")

    @staticmethod
    def _pump_stdout(proc: subprocess.Popen, lines: queue.Queue) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)  # EOF

    def _pump_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            if "minionTypes" not in line:
                self._stderr_tail.append(line.rstrip())

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass  # already killed: don't hang waiting for it

    def close(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    assert self._proc.stdin is not None
                    self._proc.stdin.write(json.dumps({"id": -1, "op": "shutdown"}) + "\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass  # it didn't stop by itself: killed below
            self._kill()

    # -- protocol -----------------------------------------------------------

    def _read_response(
        self, req_id: int, timeout: float, on_progress: Callable[[int, int, str], None] | None = None
    ) -> dict:
        """Wait for the response to `req_id`. Progress lines for it go to `on_progress` and
        restart the timeout, which is per line."""
        while True:
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty:
                self._kill()
                raise PobCrash(f"PoB timed out after {timeout:.0f}s") from None
            if line is None:
                tail = "\n".join(list(self._stderr_tail)[-15:])
                self._kill()
                raise PobCrash(f"PoB process exited unexpectedly.\n{tail}")
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") != req_id:
                continue
            if "progress" in msg and "ok" not in msg:
                if on_progress is not None:
                    _report_progress(on_progress, msg.get("progress"))
                continue
            return msg

    def request(
        self,
        op: str,
        *,
        on_progress: Callable[[int, int, str], None] | None = None,
        timeout: float | None = None,
        **payload,
    ) -> dict:
        """Send one request and wait for its result. `timeout` (default: the engine's) is how
        long to wait for each line; progress lines reset it and go to `on_progress(done,
        total, message)`, called on this thread. Errors raised by the callback are logged."""
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            req_id = self._next_id
            self._next_id += 1
            assert self._proc is not None and self._proc.stdin is not None
            try:
                self._proc.stdin.write(json.dumps({"id": req_id, "op": op, **payload}) + "\n")
                self._proc.stdin.flush()
            except OSError as exc:
                self._kill()
                raise PobCrash(f"could not talk to PoB: {exc}") from exc
            msg = self._read_response(req_id, self.timeout if timeout is None else timeout, on_progress)
            if not msg.get("ok"):
                # A failed request can leave PoB's build half-loaded; start fresh next time.
                self._kill()
                error = str(msg.get("error", "unknown PoB error"))
                if _missing_pob_file(error):
                    raise PobCrash(
                        "Path of Building's own files are missing from, or changed in, the installation (was it "
                        f"updated or reinstalled while running?): {' '.join(error.split())}"
                    )
                raise PobError(error)
        return msg["result"]

    # -- convenience ----------------------------------------------------------

    def score(self, driver_build: dict) -> dict:
        return self.request("score", build=driver_build)

    def tree_node_ids(self) -> frozenset[int]:
        """Every passive node id in the latest passive tree, the one builds are put together on. Asked once: the
        tree doesn't change while this runs. If Path of Building answers with an error, that is kept too (an
        empty set, which means "no list"), so each import doesn't ask again; a crash or a timeout is tried again
        next time."""
        if self._tree_nodes is None:
            try:
                result = self.request("tree_nodes")
            except PobCrash:
                raise
            except PobError:
                self._tree_nodes = frozenset()
                raise
            self._tree_nodes = frozenset(int(i) for i in result.get("ids") or [])
        return self._tree_nodes

    def score_xml(self, xml: str, config: dict | None = None, reset_config: list[str] | None = None,
                  conditions: bool = False) -> dict:
        """Score a PoB XML build. `config` is set over the build's own Configuration tab after the
        keys in `reset_config` are cleared to PoB's defaults (e.g. a goal fixing the enemy).
        `conditions` also lists what the build's own Configuration tab assumes, as `score` does."""
        payload: dict = {"xml": xml}
        if conditions:
            payload["conditions"] = True
        if config:
            payload["config"] = config
        if reset_config:
            payload["reset_config"] = sorted(reset_config)
        return self.request("score_xml", **payload)

    def optimize_xml(
        self,
        xml: str,
        options: dict | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        config: dict | None = None,
        reset_config: list[str] | None = None,
    ) -> dict:
        """The optimizer (see optimize) on an imported PoB XML build.

        Its rares in weapon, armour and jewellery slots become bare bases that the optimizer fills
        like an AI build's; uniques are kept at mid rolls; the tree, jewels, flasks, charms and
        swap gear stay as they are; the main skill's supports are tuned. `config`/`reset_config`
        as in score_xml. Each variant's `xml` re-scores the same through score_xml (same config).
        """
        options = _with_time_net(options)
        budget = options["time_budget_s"]
        payload: dict = {"xml": xml, "options": options}
        if config:
            payload["config"] = config
        if reset_config:
            payload["reset_config"] = sorted(reset_config)
        return self.request(
            "optimize_xml", on_progress=on_progress, timeout=max(120.0, budget + 60.0), **payload
        )

    def own_supports(
        self,
        xml: str,
        options: dict | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        config: dict | None = None,
        reset_config: list[str] | None = None,
    ) -> dict:
        """Try other supports for the main skill of a PoB XML build; everything else stays as it is.

        `options` as in optimize (max_evaluations is for each of its two searches, time_budget_s for both).
        Returns {sets: [{role ("most damage" | "lasts"), swaps: [{from, to, no_damage?}], objective, deficit, xml}], own,
        evaluations, elapsed_s, stopped_early, timed_out}: no set when no swap is worth making.
        """
        options = _with_time_net(options)
        payload: dict = {"xml": xml, "options": options}
        if config:
            payload["config"] = config
        if reset_config:
            payload["reset_config"] = sorted(reset_config)
        return self.request("own_supports", on_progress=on_progress,
                            timeout=max(120.0, options["time_budget_s"] + 60.0), **payload)

    def optimize(
        self,
        driver_build: dict,
        options: dict | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> dict:
        """Validate and fill the build's rares and tune its main skill's supports (lua/optimizer.lua).

        `options`: item_level (82), roll ("mid" | "max"), fill_empty_slots (True), objective
        ("CombinedDPS"), top_n (3), max_evaluations (12000: the search's size, so results don't depend
        on the computer's speed), time_budget_s (TIME_NET_S: only a safety net for a very slow computer),
        constraints ({cap_elemental_res, min_life, min_es}). Returns {input, invalid_mods, variants, conditions, evaluations,
        elapsed_s, stopped_early (the search hit its limit), timed_out (the time safety net was hit,
        so the result may differ on a faster computer), options}; see optimize.apply_variant to turn a variant back
        into a CandidateBuild.
        """
        options = _with_time_net(options)
        budget = options["time_budget_s"]
        return self.request(
            "optimize",
            build=driver_build,
            options=options,
            on_progress=on_progress,
            timeout=max(120.0, budget + 60.0),
        )


def _with_time_net(options: dict | None) -> dict:
    """A copy of the optimizer's options with time_budget_s set (TIME_NET_S when not given)."""
    options = dict(options or {})
    options["time_budget_s"] = float(options.get("time_budget_s") or TIME_NET_S)
    return options


def _report_progress(callback: Callable[[int, int, str], None], progress: object) -> None:
    if not isinstance(progress, dict):
        return
    try:
        callback(int(progress.get("done") or 0), int(progress.get("total") or 0), str(progress.get("message") or ""))
    except Exception:  # noqa: BLE001 - a broken callback must not break the protocol
        log.exception("optimize progress callback failed")
