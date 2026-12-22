"""Shared test setup.

- Every test that hands out viewer links gets its own free port, and its viewer is stopped after it.
- Portraits and skill icons are off, so no test downloads art.
- Each test process (each worker) gets its own empty data folder: no test reads or writes the real one,
  or another worker's.
- The optimizer's time safety net is raised: four workers make this computer slower than a player's,
  and a search cut short by the clock would fail a test for no real reason.
- Tests that share one long module setup (SHARED_SETUPS) are slow, and run on one worker, so the setup runs once.
- A full run (one that includes the slow tests, as scripts/test-all.sh does) takes a lock that every worktree
  of this checkout shares, so two full runs never compete for the computer. The fast set takes no lock.
"""

import atexit
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from exalt_engine import pob

ROOT = Path(__file__).resolve().parent.parent

# tests/test_optimizer.py's default_runs and unlocked_runs: about 75 s each
SHARED_SETUPS = ("default_runs", "unlocked_runs")

pob.TIME_NET_S = 300.0

_DATA = tempfile.mkdtemp(prefix="exalt-test-data-")
os.environ["EXALT_DATA_DIR"] = _DATA
atexit.register(shutil.rmtree, _DATA, ignore_errors=True)

_LOCK = pytest.StashKey()


@pytest.fixture(autouse=True)
def _own_viewer_port(monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("EXALT_VIEWER_PORT", str(port))
    # no test downloads the portrait or icon art (tests/test_portraits.py and tests/test_icons.py switch them on
    # with a fake download)
    monkeypatch.setenv("EXALT_PORTRAITS", "off")
    monkeypatch.setenv("EXALT_ICONS", "off")
    yield
    server = sys.modules.get("exalt_engine.server")  # only tests that loaded the server can have a viewer running
    if server is not None:
        server._close_viewers()


@pytest.hookimpl(tryfirst=True)  # before -m picks the tests, so the slow mark counts
def pytest_collection_modifyitems(config, items):
    for item in items:
        shared = [name for name in SHARED_SETUPS if name in getattr(item, "fixturenames", ())]
        if shared:
            item.add_marker(pytest.mark.slow)
            item.add_marker(pytest.mark.xdist_group(f"{item.module.__name__}.{shared[0]}"))


def pytest_configure(config):
    if hasattr(config, "workerinput"):  # a worker: the run that started it holds the lock
        return
    if (config.option.markexpr or "").strip() == "not slow":  # the fast set
        return
    lock = _full_run_lock()
    if lock is not None:
        config.stash[_LOCK] = lock


def pytest_unconfigure(config):
    lock = config.stash.get(_LOCK, None)
    if lock is not None:
        lock.close()  # closing the file lets go of the lock


def _full_run_lock():
    """Wait until no other full run of this checkout (in any of its worktrees) is going, then hold the lock
    until this run ends. None (no lock) outside a git checkout and on Windows."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"], cwd=ROOT, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    lock = open(ROOT / out.stdout.strip() / "exalt-full-test-run.lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.seek(0)
        holder = lock.read().strip() or "another full run"
        print(f"Waiting for the other full test run to finish ({holder})...", file=sys.__stderr__, flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
    lock.seek(0)
    lock.truncate()
    lock.write(f"pid {os.getpid()} in {ROOT.name}, started {time.strftime('%H:%M:%S')}\n")
    lock.flush()
    return lock
