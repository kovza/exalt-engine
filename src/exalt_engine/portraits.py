"""Class and ascendancy portraits, kept on the user's own computer.

The pictures are Grinding Gear Games' passive tree art, as Path of Building ships it. They are never
in this repository or in a release. `exalt-engine setup`, or the engine quietly in the background
the first time it needs them, downloads the art sheets listed in data/portrait_art.json from Path
of Building's GitHub at the pinned PoB commit, checks each against the fingerprint saved at release
time, cuts two pictures per class and ascendancy and keeps those in the data folder (portraits/):
the whole portrait ("lg", for the viewer's build header and the share image) and a head-and-shoulders
close-up ("sm", for the small round pictures: the Start page and the build card). The sheets
themselves are never saved.

Where each close-up sits is chosen by hand, in data/portrait_faces.json: a face point (x, y, as
shares of the portrait's width and height) and, when the default doesn't suit, a zoom (the crop's
side as a share of the width). A portrait without one (say a new ascendancy, before someone picks
its point) gets a crop of the upper middle.

A newer release downloads again only the sheets whose pictures would come out different (new
ascendancies, new art, moved face points), not on every Path of Building update. Without the
pictures (offline, a failed download, or EXALT_PORTRAITS=off) the viewer and the build card show
initials, and the next start tries again.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from .saved_builds import data_dir

log = logging.getLogger(__name__)

SOURCE = ("https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/"
          "{commit}/src/TreeData/{tree}/{sheet}")
ART_FILE = Path(__file__).resolve().parent / "data" / "portrait_art.json"
FACES_FILE = Path(__file__).resolve().parent / "data" / "portrait_faces.json"
MAX_SHEET_BYTES = 8_000_000
SIZES = {"lg": 192, "sm": 96}  # lg: the whole portrait (viewer header, share image); sm: the close-up
CREDIT = "Path of Exile art © Grinding Gear Games. Not affiliated with GGG."
INDEX = "index.json"
INSET = 0.12  # trim each edge of the round tile: the character fills more of a small circle
DEFAULT_FACE = (0.5, 0.3)  # a portrait with no face point: the upper middle, where heads mostly are
CUT_VERSION = 2  # change it when the way pictures are cut changes, so every cache cuts them again
TIMEOUT_S = 30
_FILE_RE = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)-(lg|sm)\.webp")
_SHEET_RE = re.compile(r"background-[a-z0-9-]+\.webp")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_TREE_RE = re.compile(r"\d+_\d+")

Fetch = Callable[[str], bytes]


def enabled(env: dict[str, str] | None = None) -> bool:
    """False when the user switched portraits off (EXALT_PORTRAITS=off, 0, false or no)."""
    env = os.environ if env is None else env
    return (env.get("EXALT_PORTRAITS") or "").strip().lower() not in {"off", "0", "false", "no"}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def key(class_name: str | None, ascendancy: str | None = None) -> str:
    """The picture's file name stem: the ascendancy's when there is one, else the class's."""
    return slug(ascendancy or class_name or "")


def _valid_art(art: Any) -> bool:
    if not isinstance(art, dict) or not isinstance(art.get("sheets"), dict) or not isinstance(art.get("portraits"), list):
        return False
    if not _COMMIT_RE.fullmatch(str(art.get("pobCommit"))) or not _TREE_RE.fullmatch(str(art.get("treeVersion"))):
        return False
    for name, sheet in art["sheets"].items():
        if not (_SHEET_RE.fullmatch(name) and isinstance(sheet, dict) and _HEX64.fullmatch(str(sheet.get("sha256")))):
            return False
    for p in art["portraits"]:
        if not (isinstance(p, dict) and isinstance(p.get("class"), str) and p.get("sheet") in art["sheets"]
                and all(isinstance(p.get(k), int) and p[k] >= 0 for k in ("x", "y", "w", "h"))
                and p["w"] > 0 and p["h"] > 0 and key(p["class"], p.get("ascendancy"))):
            return False
    return True


@lru_cache(maxsize=1)
def _packaged_art() -> dict:
    try:
        art = json.loads(ART_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return art if _valid_art(art) else {}


def art(manifest: dict | None = None) -> dict:
    """What to download and where each picture is: data/portrait_art.json, or {} if it is unusable."""
    if manifest is None:
        return _packaged_art()
    return manifest if _valid_art(manifest) else {}


def _valid_faces(data: Any) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("faces"), dict):
        return False
    zoom, face_at = data.get("zoom"), data.get("faceAt")
    return _share(zoom, 0.1, 1) and _share(face_at, 0, 1)


def _share(v: Any, low: float, high: float) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and low <= v <= high


@lru_cache(maxsize=1)
def _packaged_faces() -> dict:
    try:
        data = json.loads(FACES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if _valid_faces(data) else {}


def face(p: dict, faces: dict | None = None) -> tuple[float, float, float, float]:
    """Where a portrait's close-up is: (x, y, zoom, face_at), from data/portrait_faces.json or the default."""
    data = _packaged_faces() if faces is None else (faces if _valid_faces(faces) else {})
    zoom, face_at = (data.get("zoom", 0.3), data.get("faceAt", 0.42)) if data else (0.3, 0.42)
    point = (data.get("faces") or {}).get(p.get("ascendancy") or p["class"]) if data else None
    if (isinstance(point, list) and len(point) in (2, 3) and _share(point[0], 0, 1) and _share(point[1], 0, 1)
            and (len(point) == 2 or _share(point[2], 0.1, 1))):
        return (point[0], point[1], point[2] if len(point) == 3 else zoom, face_at)
    return (*DEFAULT_FACE, zoom, face_at)


def _close_box(p: dict, faces: dict | None = None) -> tuple[int, int, int, int]:
    """The close-up's square in sheet pixels: the face point face_at of the way down, kept inside the portrait."""
    x, y, zoom, face_at = face(p, faces)
    side = zoom * min(p["w"], p["h"])
    cx, cy = p["x"] + x * p["w"], p["y"] + y * p["h"] + (0.5 - face_at) * side
    left = min(max(cx - side / 2, p["x"]), p["x"] + p["w"] - side)
    top = min(max(cy - side / 2, p["y"]), p["y"] + p["h"] - side)
    return round(left), round(top), round(left + side), round(top + side)


def _cut_id(a: dict, sheet: str, faces: dict | None = None) -> str:
    """What a sheet's pictures are made from and how: it changes when any of them would come out different."""
    how = {"sha256": a["sheets"][sheet]["sha256"], "cut": CUT_VERSION, "inset": INSET, "sizes": SIZES,
           "portraits": [[key(p["class"], p.get("ascendancy")), p["x"], p["y"], p["w"], p["h"], face(p, faces)]
                         for p in a["portraits"] if p["sheet"] == sheet]}
    return hashlib.sha256(json.dumps(how, sort_keys=True).encode()).hexdigest()


def cache_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "portraits"


def _read_index(cache: Path) -> dict[str, str]:
    try:
        sheets = json.loads((cache / INDEX).read_text(encoding="utf-8")).get("sheets")
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in sheets.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(sheets, dict) else {}


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _files(p: dict) -> list[str]:
    stem = key(p["class"], p.get("ascendancy"))
    return [f"{stem}-{label}.webp" for label in SIZES]


def stale_sheets(base: Path | None = None, manifest: dict | None = None, faces: dict | None = None) -> list[str]:
    """The sheets to (re)download: new or changed art or face points, or pictures missing from the folder."""
    a = art(manifest)
    if not a:
        return []
    cache = cache_dir(base)
    done = _read_index(cache)
    stale = []
    for name, sheet in sorted(a["sheets"].items()):
        pictures = [f for p in a["portraits"] if p["sheet"] == name for f in _files(p)]
        if done.get(name) != _cut_id(a, name, faces) or not all((cache / f).is_file() for f in pictures):
            stale.append(name)
    return stale


def _download(url: str) -> bytes:
    import httpx

    from .patch_notes import USER_AGENT

    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(timeout=TIMEOUT_S, headers=headers, follow_redirects=True) as client, client.stream("GET", url) as r:
        r.raise_for_status()
        chunks, size = [], 0
        for chunk in r.iter_bytes():
            size += len(chunk)
            if size > MAX_SHEET_BYTES:
                raise ValueError("art sheet too large")
            chunks.append(chunk)
    return b"".join(chunks)


def _cut(data: bytes, portraits: list[dict], faces: dict | None = None) -> dict[str, bytes]:
    """The pictures from one verified sheet, as {file name: WebP bytes}: the whole portrait, the close-up."""
    from PIL import Image

    out = {}
    with Image.open(io.BytesIO(data)) as sheet:
        sheet.load()
        for p in portraits:
            box = (p["x"], p["y"], p["x"] + p["w"], p["y"] + p["h"])
            if box[2] > sheet.width or box[3] > sheet.height:
                raise ValueError(f"{key(p['class'], p.get('ascendancy'))} lies outside its sheet")
            dx, dy = round(p["w"] * INSET), round(p["h"] * INSET)
            crops = {"lg": (box[0] + dx, box[1] + dy, box[2] - dx, box[3] - dy), "sm": _close_box(p, faces)}
            for name, (label, px) in zip(_files(p), SIZES.items(), strict=True):
                buf = io.BytesIO()
                picture = sheet.crop(crops[label]).convert("RGBA").resize((px, px), Image.Resampling.LANCZOS)
                picture.save(buf, "WEBP", quality=82, method=6)
                out[name] = buf.getvalue()
    return out


def update(base: Path | None = None, *, fetch: Fetch | None = None, manifest: dict | None = None,
           faces: dict | None = None) -> dict:
    """Download and cut every stale sheet. Never raises: returns {"updated", "unchanged", "failed"}."""
    a = art(manifest)
    result: dict[str, Any] = {"updated": [], "unchanged": 0, "failed": []}
    if not a or not enabled():
        return result
    fetch = fetch or _download
    cache = cache_dir(base)
    stale = stale_sheets(base, a, faces)
    result["unchanged"] = len(a["sheets"]) - len(stale)
    for name in stale:
        try:
            data = fetch(SOURCE.format(commit=a["pobCommit"], tree=a["treeVersion"], sheet=name))
            if len(data) > MAX_SHEET_BYTES or hashlib.sha256(data).hexdigest() != a["sheets"][name]["sha256"]:
                raise ValueError("the download doesn't match the release's fingerprint")
            pictures = _cut(data, [p for p in a["portraits"] if p["sheet"] == name], faces)
            cache.mkdir(parents=True, exist_ok=True)
            for file_name, body in pictures.items():
                _write_atomic(cache / file_name, body)
            done = _read_index(cache)
            done[name] = _cut_id(a, name, faces)
            _write_atomic(cache / INDEX, json.dumps({"sheets": done}, indent=1).encode())
            result["updated"].append(name)
        except Exception as exc:  # offline, a changed file, a broken image: initials until next time
            log.info("portrait art %s not updated: %s", name, exc)
            result["failed"].append(name)
    _prune(cache, a)
    return result


def setup_message(result: dict) -> str:
    """One line for `exalt-engine setup` about the portraits."""
    if not enabled():
        return "Portraits: switched off (EXALT_PORTRAITS), so the viewer shows class initials."
    if not art():
        return "Portraits: this version has none, so the viewer shows class initials."
    if result["failed"]:
        return ("Portraits: couldn't download the class pictures now; Exalt Engine tries again when it "
                "starts, and shows class initials until then.")
    if result["updated"]:
        return "Portraits: downloaded the class and ascendancy pictures (Path of Exile art © Grinding Gear Games)."
    return "Portraits: already up to date."


def _prune(cache: Path, a: dict) -> None:
    """Remove pictures of classes or ascendancies the art no longer has."""
    keep = {f for p in a["portraits"] for f in _files(p)}
    if not cache.is_dir():
        return
    for path in cache.glob("*.webp"):
        if path.name not in keep:
            path.unlink(missing_ok=True)


_started: set[Path] = set()
_started_lock = threading.Lock()


def ensure_in_background(base: Path | None = None) -> bool:
    """Start one background download if pictures are missing or out of date. Never waits for it."""
    if not enabled() or not stale_sheets(base):
        return False
    cache = cache_dir(base)
    with _started_lock:
        if cache in _started:
            return False
        _started.add(cache)
    threading.Thread(target=update, args=(base,), name="exalt-portraits", daemon=True).start()
    return True


def file_for(name: str, base: Path | None = None) -> Path | None:
    """The cached picture called `name` (e.g. "lich-lg.webp"), if it is one of ours and exists."""
    a = art()
    if not a or not enabled() or not _FILE_RE.fullmatch(name):
        return None
    if name not in {f for p in a["portraits"] for f in _files(p)}:
        return None
    path = cache_dir(base) / name
    return path if path.is_file() else None


def viewer_manifest(base: Path | None = None) -> dict:
    """data/portraits.json as the local viewer gets it: the pictures this computer has."""
    out: dict[str, Any] = {"credit": CREDIT, "allowedOrigins": [], "classes": {}, "ascendancies": {},
                           "closeups": {"classes": {}, "ascendancies": {}}}
    a = art()
    if not a or not enabled():
        return out
    cache = cache_dir(base)
    for p in a["portraits"]:
        group = "ascendancies" if p.get("ascendancy") else "classes"
        whole, close = _files(p)
        for target, name in ((out, whole), (out["closeups"], close)):
            if (cache / name).is_file():
                target[group][p.get("ascendancy") or p["class"]] = f"portraits/{name}"
    return out


def data_uri(class_name: str | None, ascendancy: str | None = None, *, base: Path | None = None) -> str | None:
    """The build card's close-up as a data: URL (ascendancy, else class), or None for initials."""
    import base64

    for stem in (key(class_name, ascendancy), key(class_name)):
        path = file_for(f"{stem}-sm.webp", base) if stem else None
        if path:
            return "data:image/webp;base64," + base64.b64encode(path.read_bytes()).decode()
    return None
