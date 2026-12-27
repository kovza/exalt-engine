"""Builds by id, and the viewer served on this computer.

The AI never needs a Path of Building code in its own text: pasting one (often thousands of
characters, sometimes twice) only makes replies slow. So every build the tools return is stored
under a short id (`b` + the first 12 hex digits of its code's SHA-256), as a plain text file the
user can open, and the tools hand the AI that id and a short link instead:

    http://127.0.0.1:47615/b/<id>

That link is served by a small web server this process starts on first use, bound to 127.0.0.1
only. It serves the viewer's files and turns /b/<id> into the viewer with that build loaded, and
/n/<id> gives the notes stored with a build (why its number may be off, what Boss DPS is made of),
which the viewer shows next to it. If
another Exalt Engine process already serves the port with the same builds folder (two AI apps open
at once), its server is used; otherwise the next port is tried.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import icons, portraits

DEFAULT_PORT = 47615
PORTS_TO_TRY = 10
BUILD_TTL_S = 30 * 24 * 3600
_ID = re.compile(r"b[0-9a-f]{12}")
_PING = "/exalt-engine/ping"
_MAX_CODE = 3_000_000
_MAX_NOTES = 64_000
_MAX_BUILD = 200_000  # a build as the engine wrote it (JSON): a few KB
_MAX_REDIRECT = 200_000  # browsers refuse much longer response headers (Chrome: about 256 KB)
_RECHECK_S = 5.0  # how often a viewer served by another process is checked again

log = logging.getLogger(__name__)
_last_cleanup: dict[Path, float] = {}


def build_id(code: str) -> str:
    return "b" + hashlib.sha256(code.encode("utf-8")).hexdigest()[:12]


def valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value))


class BuildStore:
    """PoB codes by build id, as <id>.txt files (the code alone, ready to paste into Path of Building)."""

    def __init__(self, base: Path) -> None:
        self.dir = base / "codes"

    def path(self, bid: str) -> Path:
        if not valid_id(bid):
            raise KeyError(bid)
        return self.dir / f"{bid}.txt"

    def put(self, code: str) -> str:
        bid = build_id(code)
        path = self.path(bid)
        if path.is_file():
            try:
                os.utime(path)  # keep a build in use from expiring
            except OSError:
                pass  # only its age is wrong: the build is still there
            return bid
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".saving-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(code)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass  # the first error is the one to report
            raise
        self._cleanup_now_and_then()
        return bid

    def notes_path(self, bid: str) -> Path:
        if not valid_id(bid):
            raise KeyError(bid)
        return self.dir / f"{bid}.notes.json"

    def put_notes(self, bid: str, notes: dict, replace: bool = True) -> None:
        """Notes about a stored build (tags, the damage split...), shown by the viewer. A build's notes can
        change (the same build is unverified in one report and fully counted after a game patch): the
        latest wins, unless replace is False (a plain scoring knows less than the run that made the build,
        so it only writes notes where there are none). Empty or unusable notes remove earlier ones."""
        path = self.notes_path(bid)
        if not replace and path.is_file():
            return
        try:
            text = json.dumps(notes, ensure_ascii=False, allow_nan=False) if notes else ""
        except ValueError:  # NaN or infinity: the browser couldn't read it
            text = ""
        if not text or len(text) > _MAX_NOTES:
            try:
                path.unlink()
            except OSError:
                pass  # there were no notes, or they can't be removed: the build works without
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".saving-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass  # the first error is the one to report
            raise

    def build_path(self, bid: str) -> Path:
        if not valid_id(bid):
            raise KeyError(bid)
        return self.dir / f"{bid}.build.json"

    def put_build(self, bid: str, build: dict) -> None:
        """The build a stored code was made from, as the engine wrote it (a run's build), so a new run can
        start from exactly that build ("Tune this one") instead of an import of its code. Kept as long as
        the code is."""
        try:
            text = json.dumps(build, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return
        if len(text) > _MAX_BUILD:
            return
        path = self.build_path(bid)
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".saving-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass  # the first error is the one to report
            raise

    def get_build(self, bid: str) -> dict | None:
        try:
            path = self.build_path(bid)
            if path.stat().st_size > _MAX_BUILD * 4:
                return None
            build = json.loads(path.read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError, RecursionError):
            return None
        return build if isinstance(build, dict) else None

    def get_notes(self, bid: str) -> dict | None:
        try:
            path = self.notes_path(bid)
            if path.stat().st_size > _MAX_NOTES * 4:
                return None
            notes = json.loads(path.read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError, RecursionError):
            return None
        return notes if isinstance(notes, dict) else None

    def _cleanup_now_and_then(self) -> None:
        now = time.time()
        if now - _last_cleanup.get(self.dir, 0.0) > 3600:  # at most hourly per folder
            _last_cleanup[self.dir] = now
            self.cleanup(now)

    def get(self, bid: str) -> str | None:
        try:
            path = self.path(bid)
            if path.stat().st_size > _MAX_CODE:
                return None
            code = path.read_text(encoding="utf-8").strip()
        except (KeyError, OSError, UnicodeDecodeError):
            return None
        try:
            os.utime(path)  # a build that is still opened doesn't expire
        except OSError:
            pass  # only its age is wrong: the code was read
        return code

    def cleanup(self, now: float | None = None) -> int:
        """Remove builds not used for 30 days (saved builds keep their own copy of the code)."""
        cutoff = (now if now is not None else time.time()) - BUILD_TTL_S
        removed = 0
        for path in self.dir.glob("b*.txt"):
            try:
                if valid_id(path.stem) and path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        for suffix in (".notes.json", ".build.json"):  # notes and the build go with their code
            for path in self.dir.glob(f"b*{suffix}"):
                bid = path.name.removesuffix(suffix)
                if valid_id(bid) and not (self.dir / f"{bid}.txt").exists():
                    try:
                        path.unlink()
                    except OSError:
                        continue
        return removed


def viewer_dir() -> Path | None:
    """The viewer's files: bundled in the package, or the source checkout's viewer/ folder."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "_viewer", here.parent.parent / "viewer"):
        if (candidate / "index.html").is_file():
            return candidate
    return None


_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".json": "application/json", ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml",
          ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".ico": "image/x-icon",
          ".woff2": "font/woff2"}


def _handler(root: Path, store: BuildStore, port_ref: list[int]):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "ExaltEngineViewer"

        def log_message(self, *args) -> None:  # quiet: stdout belongs to the MCP connection
            pass

        def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")  # no other page can frame the viewer
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _host_ok(self) -> bool:
            # only this computer's own names: a web page can't reach the builds through DNS rebinding
            host = (self.headers.get("Host") or "").lower()
            return host in {f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}"}

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            path = urllib.parse.urlsplit(self.path).path
            if path == _PING:
                body = {"app": "exalt-engine", "store": _store_tag(store)}
                return self._send(200, json.dumps(body).encode(), "application/json")
            m = re.fullmatch(r"/b/([^/]+)", path)
            if m:
                code = store.get(m.group(1))
                if not code:
                    return self._send(404, b"This build isn't on this computer any more (builds are kept for "
                                           b"30 days after they were last used). Ask the AI to export it again.",
                                      "text/plain; charset=utf-8")
                # when the build has notes, its id rides along (in the query) so the viewer fetches them from /n/<id>
                query = f"?notes={m.group(1)}" if store.notes_path(m.group(1)).is_file() else ""
                location = f"/{query}#build=" + urllib.parse.quote(code, safe="")
                if len(location) > _MAX_REDIRECT:
                    return self._send(413, b"This build's code is too long for a link. Open its code file (the AI "
                                           b"gives the path) and paste the code into the viewer.",
                                      "text/plain; charset=utf-8")
                # the code goes in the fragment, which the browser keeps to itself
                return self._send(302, b"", "text/plain", {"Location": location})
            m = re.fullmatch(r"/c/([^/]+)/([^/]+)", path)
            if m:
                # two builds side by side (the viewer's compare view): an improved build and its original
                codes = [store.get(m.group(1)), store.get(m.group(2))]
                if not all(codes):
                    return self._send(404, b"One of these builds isn't on this computer any more (builds are kept "
                                           b"for 30 days after they were last used). Ask the AI to export it again.",
                                      "text/plain; charset=utf-8")
                location = "/#compare=" + ",".join(urllib.parse.quote(c, safe="") for c in codes)
                if len(location) > _MAX_REDIRECT:
                    return self._send(413, b"These builds' codes are too long for a link. Open each one from the "
                                           b"build card instead.", "text/plain; charset=utf-8")
                return self._send(302, b"", "text/plain", {"Location": location})
            if path == "/data/portraits.json" and portraits.enabled():
                # the portraits this computer has (portraits.py), instead of the public site's empty list
                body = portraits.viewer_manifest(store.dir.parent)
                return self._send(200, json.dumps(body, ensure_ascii=False).encode(), "application/json")
            m = re.fullmatch(r"/portraits/([^/]+)", path)
            if m:
                picture = portraits.file_for(m.group(1), store.dir.parent)
                if picture is None:
                    return self._send(404, b"not found", "text/plain")
                return self._send(200, picture.read_bytes(), "image/webp")
            if path == "/data/icons.json":
                # the skill icons this computer has (icons.py) and the support colours
                body = icons.viewer_manifest(store.dir.parent)
                return self._send(200, json.dumps(body, ensure_ascii=False).encode(), "application/json")
            m = re.fullmatch(r"/icons/([^/]+)", path)
            if m:
                picture = icons.file_for(m.group(1), store.dir.parent)
                if picture is None:
                    return self._send(404, b"not found", "text/plain")
                return self._send(200, picture.read_bytes(), "image/webp")
            m = re.fullmatch(r"/n/([^/]+)", path)
            if m:
                notes = store.get_notes(m.group(1))
                if notes is None:
                    return self._send(404, b"{}", "application/json")
                return self._send(200, json.dumps(notes).encode(), "application/json")
            rel = urllib.parse.unquote(path).lstrip("/") or "index.html"
            if rel.endswith("/"):
                rel += "index.html"
            try:
                target = (root / rel).resolve()
                parts = target.relative_to(root).parts if target.is_relative_to(root) else None
            except (OSError, ValueError):  # e.g. a NUL byte in the path
                parts = None
            # casefold: macOS and Windows file names ignore case, so /TESTS/ is the tests folder too
            if (parts is None or not target.is_file() or "tests" in (p.casefold() for p in parts)
                    or any(p.startswith(".") for p in parts)):
                return self._send(404, b"not found", "text/plain")
            self._send(200, target.read_bytes(), _TYPES.get(target.suffix.lower(), "application/octet-stream"))

    return Handler


class _Server(http.server.ThreadingHTTPServer):
    # SO_REUSEADDR on Windows lets a second socket take a port that is already listening, so there
    # ask for the port exclusively instead; elsewhere it only skips the wait after a restart.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def first_port() -> int:
    """EXALT_VIEWER_PORT if it is a usable port (with room for the ports tried after it), else the default."""
    try:
        port = int(os.environ.get("EXALT_VIEWER_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT
    return port if 1024 <= port <= 65535 - PORTS_TO_TRY else DEFAULT_PORT


class LocalViewer:
    """The viewer on 127.0.0.1, started on first use (in a daemon thread)."""

    def __init__(self, store: BuildStore) -> None:
        self.store = store
        self._lock = threading.Lock()
        self._base: str | None = None
        self._failed = False
        self._server: _Server | None = None
        self._checked = 0.0

    def base(self) -> str | None:
        """http://127.0.0.1:PORT, or None if no viewer can be served."""
        with self._lock:
            if self._base and self._server is None and time.monotonic() - self._checked > _RECHECK_S:
                # served by another Exalt Engine process: it may have quit since (then serve it here)
                self._checked = time.monotonic()
                if not _is_ours(int(self._base.rsplit(":", 1)[1]), self.store):
                    self._base = None
            if self._base or self._failed:
                return self._base
            self._base = self._start()
            self._failed = self._base is None
            self._checked = time.monotonic()
            return self._base

    def link(self, bid: str) -> str | None:
        base = self.base()
        return f"{base}/b/{bid}" if base else None

    def start_link(self) -> str | None:
        """The viewer's Start a build page (the prompt builder), with the skill icons this computer has."""
        base = self.base()
        return f"{base}/start.html" if base else None

    def compare_link(self, first: str, second: str) -> str | None:
        """Two builds side by side in the viewer's compare view."""
        base = self.base()
        return f"{base}/c/{first}/{second}" if base else None

    def _start(self) -> str | None:
        root = viewer_dir()
        if root is None:
            log.warning("the viewer's files are missing; no viewer links")
            return None
        portraits.ensure_in_background(self.store.dir.parent)  # never waits; initials until they're here
        icons.ensure_in_background(self.store.dir.parent)  # never waits; dots until they're here
        first = first_port()
        for port in range(first, first + PORTS_TO_TRY):
            port_ref = [port]
            try:
                server = _Server(("127.0.0.1", port), _handler(root.resolve(), self.store, port_ref))
            except (OSError, OverflowError):
                if _is_ours(port, self.store):
                    return f"http://127.0.0.1:{port}"
                continue
            threading.Thread(target=server.serve_forever, name="exalt-viewer", daemon=True).start()
            self._server = server
            return f"http://127.0.0.1:{port}"
        log.warning("no free port for the viewer (%s-%s)", first, first + PORTS_TO_TRY - 1)
        return None

    def close(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self._base, self._failed = None, False


def _store_tag(store: BuildStore) -> str:
    return hashlib.sha256(str(store.dir.resolve()).encode("utf-8")).hexdigest()[:16]


def _is_ours(port: int, store: BuildStore) -> bool:
    """Another Exalt Engine process serving the same builds folder (its links work for ours)."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
        with opener.open(f"http://127.0.0.1:{port}{_PING}", timeout=0.5) as r:
            data = json.loads(r.read(300))
            return data.get("app") == "exalt-engine" and data.get("store") == _store_tag(store)
    except Exception:  # noqa: BLE001 - anything else on that port isn't ours
        return False
