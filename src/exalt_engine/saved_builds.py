"""Favourite builds saved on the user's own computer.

Each saved build is one JSON file in the data folder:
  macOS    ~/Library/Application Support/exalt-engine/builds/
  Windows  %APPDATA%\\exalt-engine\\builds\\
  Linux    $XDG_DATA_HOME/exalt-engine/builds/ (default ~/.local/share/...)
EXALT_DATA_DIR overrides the base folder (it must be an absolute path). Nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .goal import SCORE_VERSION

MAX_SAVED = 500
MAX_FILE_BYTES = 2_000_000
_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,80}-\d{8}t\d{6}z(?:-\d{1,3})?")  # always used with fullmatch


class SavedBuildError(ValueError):
    """A problem the user should see (unknown id, folder full, ...)."""


def data_dir(env: dict[str, str] | None = None, platform: str | None = None, home: Path | None = None) -> Path:
    env = os.environ if env is None else env
    platform = platform or sys.platform
    home = home or Path.home()
    custom = Path(env["EXALT_DATA_DIR"]).expanduser() if env.get("EXALT_DATA_DIR") else None
    if custom is not None and custom.is_absolute():
        return custom
    # a relative EXALT_DATA_DIR would depend on the app's working directory (often "/"): ignore it
    if platform == "darwin":
        return home / "Library" / "Application Support" / "exalt-engine"
    if platform.startswith("win"):
        base = env.get("APPDATA")
        return (Path(base) if base else home / "AppData" / "Roaming") / "exalt-engine"
    base = env.get("XDG_DATA_HOME")
    return (Path(base) if base else home / ".local" / "share") / "exalt-engine"


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:60].strip("-") or "build"


class SavedBuilds:
    def __init__(self, base: Path | None = None) -> None:
        self.dir = (base or data_dir()) / "builds"

    def _path(self, build_id: str) -> Path:
        if not isinstance(build_id, str) or not _ID_RE.fullmatch(build_id):
            raise SavedBuildError(f"unknown saved build id {build_id!r}; use list_saved_builds to see ids")
        return self.dir / f"{build_id}.json"

    def _files(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        return sorted(p for p in self.dir.glob("*.json") if _ID_RE.fullmatch(p.stem))

    def save(self, record: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
        """Store a record ({"build": ..., "summary": ..., "pob_code": ..., "note": ...}); return its listing entry."""
        files = self._files()
        if len(files) >= MAX_SAVED:
            raise SavedBuildError(
                f"you already have {MAX_SAVED} saved builds; delete some with delete_saved_build first"
            )
        now = now or datetime.now(timezone.utc)
        stamp = now.strftime("%Y%m%dt%H%M%Sz")
        base_id = f"{_slug(str((record.get('build') or {}).get('name') or 'build'))}-{stamp}"
        self.dir.mkdir(parents=True, exist_ok=True)
        build_id, final = self._claim(base_id)
        record = dict(record, id=build_id, saved_at=now.isoformat(timespec="seconds"))
        try:
            text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
            if len(text.encode("utf-8")) > MAX_FILE_BYTES:
                raise SavedBuildError("this build is too large to save")
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".saving-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                _replace(tmp, final)
            except BaseException:
                _unlink(tmp)
                raise
        except BaseException:
            _unlink(final)  # give back the claimed (still empty) name
            raise
        return _entry(record)

    def _claim(self, base_id: str) -> tuple[str, Path]:
        """Reserve a free file name by creating it exclusively, so two saves can't pick the same one."""
        for n in range(1, 1000):
            build_id = base_id if n == 1 else f"{base_id}-{n}"
            final = self.dir / f"{build_id}.json"
            try:
                os.close(os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
                return build_id, final
            except FileExistsError:
                continue
        raise SavedBuildError("too many builds saved in the same second")

    def get(self, build_id: str) -> dict[str, Any]:
        path = self._path(build_id)
        try:
            record = _read(path)
        except FileNotFoundError:
            raise SavedBuildError(f"no saved build {build_id!r}; use list_saved_builds to see ids") from None
        except SavedBuildError:
            raise
        except (OSError, ValueError, RecursionError) as exc:
            raise SavedBuildError(f"saved build {build_id} can't be read: {exc}") from None
        return record

    def delete(self, build_id: str) -> None:
        path = self._path(build_id)
        try:
            path.unlink()
        except FileNotFoundError:
            raise SavedBuildError(f"no saved build {build_id!r}") from None

    def list(self, query: str = "") -> tuple[list[dict[str, Any]], int]:
        """(matching entries newest first, number of files that couldn't be read).

        `query` matches name, class, ascendancy, skill or note (all words, any case).
        """
        words = query.lower().split()
        out, unreadable = [], 0
        for path in self._files():
            try:
                entry = _entry(_read(path))
                entry["id"] = path.stem  # the file name is the id load/delete accept
            except Exception:  # noqa: BLE001 - one bad file must not hide the others
                unreadable += 1
                continue
            haystack = " ".join(str(v) for v in entry.values() if v is not None).lower()
            if all(w in haystack for w in words):
                out.append(entry)
        out.sort(key=lambda e: str(e.get("saved_at") or ""), reverse=True)
        return out, unreadable


def _read(path: Path) -> dict[str, Any]:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise SavedBuildError(f"saved build {path.stem} is too large to load")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise SavedBuildError(f"saved build {path.stem} is not a saved build")
    return record


def _unlink(path: str | Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass  # already gone, or in use: only a leftover file


def _replace(src: str, dst: Path) -> None:
    """os.replace, retried briefly: on Windows a virus scanner can hold a fresh file for a moment."""
    for attempt in range(4):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 3 or os.name != "nt":
                raise
            time.sleep(0.05 * (attempt + 1))


def _entry(record: dict[str, Any]) -> dict[str, Any]:
    build = record.get("build") if isinstance(record.get("build"), dict) else {}
    summary = record.get("summary") if isinstance(record.get("summary"), dict) else {}
    stats = summary.get("stats") if isinstance(summary.get("stats"), dict) else {}
    main = build.get("main_skill")
    return {
        "id": record.get("id"),
        "name": build.get("name"),
        "class": build.get("class"),
        "ascendancy": build.get("ascendancy"),
        "main_skill": main.get("name") if isinstance(main, dict) else main,
        "level": build.get("level"),
        "combined_dps": stats.get("combined_dps"),
        "life": stats.get("life"),
        "energy_shield": stats.get("energy_shield"),
        "note": record.get("note"),
        "saved_at": record.get("saved_at"),
        # saved before skills shown per use were scored per second: its number may be damage per use
        **({} if isinstance(record.get("score_version"), int) and record["score_version"] >= SCORE_VERSION
           else {"old_score": True}),
    }
