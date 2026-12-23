"""Class and ascendancy portraits, kept on the user's own computer.

The pictures are Grinding Gear Games' passive tree art, as Path of Building ships it. They are never
in this repository or in a release. The engine, quietly in the background when it starts, downloads
the art sheets listed in data/portrait_art.json from Path of Building's GitHub at the pinned PoB
commit, checks each against the fingerprint saved at release time, cuts two pictures per class and
ascendancy and keeps those in the data folder (portraits/): the whole portrait ("lg", for the
viewer's build header and the share image) and a head-and-shoulders close-up ("sm", for the small
round pictures: the Start page and the build card). The sheets themselves are thrown away.

Path of Building has shipped the art in two layouts, and a sheet here is either:
- a WebP picture per class (to 0.26.0), with each portrait at a rectangle, or
- one zstd-packed DDS texture array of BC7 pictures (from 0.27.0; about 49 MB), a layer per portrait.

Where each close-up sits is chosen by hand, in data/portrait_faces.json: a face point (x, y, as
shares of the portrait's width and height) and, when the default doesn't suit, a zoom (the crop's
side as a share of the width). A portrait without one (say a new ascendancy, before someone picks
its point) gets a crop of the upper middle.

A newer release downloads again only the sheets whose pictures would come out different (new
ascendancies, new art, moved face points), not on every Path of Building update: each layer of a
texture array has its own fingerprint, so a change to art we don't use costs nothing. The pictures
in use stay until the new ones are ready. Without any (offline, a failed download, or
EXALT_PORTRAITS=off) the viewer and the build card show initials, and the next start tries again.
One engine downloads at a time; another one running beside it leaves it to the first. Two releases on
one computer share the pictures: the older one leaves a newer one's alone, so they never take turns
downloading.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import __version__
from .saved_builds import data_dir

log = logging.getLogger(__name__)

SOURCE = ("https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/"
          "{commit}/src/TreeData/{tree}/{sheet}")
ART_FILE = Path(__file__).resolve().parent / "data" / "portrait_art.json"
FACES_FILE = Path(__file__).resolve().parent / "data" / "portrait_faces.json"
MAX_SHEET_BYTES = 8_000_000  # a WebP sheet (and icons.py's sheet)
MAX_ARRAY_BYTES = 100_000_000  # a texture array: 49 MB in Path of Building 0.27.0
MAX_ARRAY_SIDE = 2048
MAX_ARRAY_LAYERS = 512
SIZES = {"lg": 192, "sm": 96}  # lg: the whole portrait (viewer header, share image); sm: the close-up
CREDIT = "Path of Exile art © Grinding Gear Games. Not affiliated with GGG."
RECORD = "pictures.json"  # which release made the pictures here, from what, and their fingerprints
INDEX = "index.json"  # 0.1.1's record. Only read: 0.1.1 finds it as it left it, and downloads nothing again
INSET = 0.12  # trim each edge of the round tile: the character fills more of a small circle
DEFAULT_FACE = (0.5, 0.3)  # a portrait with no face point: the upper middle, where heads mostly are
CUT_VERSION = 2  # change it when the way pictures are cut changes, so every cache cuts them again
TIMEOUT_S = 30  # without any data
DOWNLOAD_LIMIT_S = 1200  # for one sheet, retries included
RETRY_WAITS_S = (2, 10)
LOCK = "download.lock"
_WORK = ".download-"  # the folder a sheet is downloaded and cut in, inside the pictures' folder
_FILE_RE = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)-(lg|sm)\.webp")
_SHEET_RE = re.compile(r"background-[a-z0-9-]+\.webp")
_ARRAY_RE = re.compile(r"ascendancy-background_(\d+)_(\d+)_BC7\.dds\.zst")
_ARRAY_HEADER = 128 + 20  # the DDS header, then its DX10 part
_BC7 = (98, 99)  # DXGI_FORMAT_BC7_UNORM and its sRGB twin
_TEXTURE_2D = 3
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


def _int(v: Any, low: int, high: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and low <= v <= high


def is_array(sheet_name: str) -> bool:
    """True for a texture array (a layer per portrait), False for a WebP sheet (a rectangle per portrait)."""
    return _ARRAY_RE.fullmatch(sheet_name) is not None


def _valid_sheet(name: str, sheet: Any) -> bool:
    if not isinstance(sheet, dict) or not _HEX64.fullmatch(str(sheet.get("sha256"))):
        return False
    if is_array(name):
        side = sheet.get("size")
        return _int(side, 4, MAX_ARRAY_SIDE) and side % 4 == 0 and _int(sheet.get("layers"), 1, MAX_ARRAY_LAYERS)
    return _SHEET_RE.fullmatch(name) is not None


def _valid_layer(p: dict, sheet: dict) -> bool:
    """A portrait in a texture array is one whole layer, with the layer's own fingerprint."""
    return (_int(p.get("layer"), 1, sheet["layers"]) and _HEX64.fullmatch(str(p.get("sha256"))) is not None
            and (p["x"], p["y"], p["w"], p["h"]) == (0, 0, sheet["size"], sheet["size"]))


def _valid_art(art: Any) -> bool:
    if not isinstance(art, dict) or not isinstance(art.get("sheets"), dict) or not isinstance(art.get("portraits"), list):
        return False
    if not _COMMIT_RE.fullmatch(str(art.get("pobCommit"))) or not _TREE_RE.fullmatch(str(art.get("treeVersion"))):
        return False
    for name, sheet in art["sheets"].items():
        if not _valid_sheet(name, sheet):
            return False
    for p in art["portraits"]:
        if not (isinstance(p, dict) and isinstance(p.get("class"), str) and p.get("sheet") in art["sheets"]
                and all(isinstance(p.get(k), int) and p[k] >= 0 for k in ("x", "y", "w", "h"))
                and p["w"] > 0 and p["h"] > 0 and key(p["class"], p.get("ascendancy"))):
            return False
        if is_array(p["sheet"]) and not _valid_layer(p, art["sheets"][p["sheet"]]):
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
    ours = [p for p in a["portraits"] if p["sheet"] == sheet]
    how: dict[str, Any] = {"cut": CUT_VERSION, "inset": INSET, "sizes": SIZES}
    if is_array(sheet):  # by each layer's fingerprint: the file also changes for art we don't use
        how["portraits"] = sorted([key(p["class"], p.get("ascendancy")), p["sha256"], face(p, faces)] for p in ours)
    else:
        how["sha256"] = a["sheets"][sheet]["sha256"]
        how["portraits"] = [[key(p["class"], p.get("ascendancy")), p["x"], p["y"], p["w"], p["h"], face(p, faces)]
                            for p in ours]
    return hashlib.sha256(json.dumps(how, sort_keys=True).encode()).hexdigest()


def cache_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "portraits"


def _read_record(cache: Path) -> dict[str, Any]:
    """{"version", "sheets": cut id by sheet, "pictures": sha256 by file name}. 0.1.1's has only the sheets."""
    record: dict[str, Any] = {"version": "", "sheets": {}, "pictures": {}}
    for name in (RECORD, INDEX):
        try:
            data = json.loads((cache / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        record["version"] = str(data.get("version") or "")
        for part in ("sheets", "pictures"):
            if isinstance(data.get(part), dict):
                record[part] = {k: v for k, v in data[part].items() if isinstance(v, str)}
        break
    return record


def _release(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def _is_made(cache: Path, record: dict, name: str) -> bool:
    """True if a picture is there and is still the one the record says (0.1.1 may have written over it)."""
    try:
        return record["pictures"].get(name) in (None, _sha256(cache / name))
    except OSError:
        return False


def _made_by_newer(cache: Path, record: dict, a: dict) -> bool:
    """True if a newer release on this computer made the pictures, and all of its and ours are there.

    Pictures only one of the two releases has stay in the folder for this: were they removed, each
    release would find some missing and download again, in turns. (A source checkout with other art
    under the same version number still does that beside the release.)"""
    return (_release(record["version"]) > _release(__version__) and bool(record["pictures"])
            and all(_FILE_RE.fullmatch(f) and _is_made(cache, record, f) for f in record["pictures"])
            and all((cache / f).is_file() for p in a["portraits"] for f in _files(p)))


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        _swap_in(Path(tmp), path)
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
    record = _read_record(cache)
    if _made_by_newer(cache, record, a):
        return []
    stale = []
    for name, sheet in sorted(a["sheets"].items()):
        pictures = [f for p in a["portraits"] if p["sheet"] == name for f in _files(p)]
        if record["sheets"].get(name) != _cut_id(a, name, faces) or not all(_is_made(cache, record, f) for f in pictures):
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


def _download_to(url: str, path: Path, limit: int) -> None:
    """Stream a sheet to a file. A broken connection or a busy server is tried again, from where it stopped."""
    import httpx

    from .patch_notes import USER_AGENT

    deadline = time.monotonic() + DOWNLOAD_LIMIT_S
    path.write_bytes(b"")
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=True) as client:
        for wait in (*RETRY_WAITS_S, None):
            have = path.stat().st_size
            # identity: the ranges below count the file's own bytes
            headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
            if have:
                headers["Range"] = f"bytes={have}-"
            try:
                with client.stream("GET", url, headers=headers) as r:
                    r.raise_for_status()
                    resumed = r.status_code == 206
                    size = have if resumed else 0
                    with path.open("ab" if resumed else "wb") as f:
                        for chunk in r.iter_bytes():
                            size += len(chunk)
                            if size > limit:
                                raise ValueError("art sheet too large")
                            if time.monotonic() > deadline:
                                raise TimeoutError("the download took too long")
                            f.write(chunk)
                return
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 416 and have:
                    return  # nothing left to send: the connection broke after the last byte
                if wait is None or not (exc.response.status_code >= 500 or exc.response.status_code == 429):
                    raise
            except httpx.TransportError:
                if wait is None:
                    raise
            time.sleep(wait)


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _array_header(head: bytes) -> tuple[int, int, int]:
    """Check a texture array's header is the layout we read: (side, layers, bytes per layer with its mipmaps)."""
    if len(head) != _ARRAY_HEADER or head[:4] != b"DDS " or head[84:88] != b"DX10":
        raise ValueError("not a DDS texture array")
    header_size, _, height, width, _, _, mips = struct.unpack_from("<7I", head, 4)
    dxgi, dimension, _, layers, _ = struct.unpack_from("<5I", head, 128)
    if header_size != 124 or dxgi not in _BC7 or dimension != _TEXTURE_2D:
        raise ValueError("not a BC7 texture array")
    if width != height or width % 4 or not 4 <= width <= MAX_ARRAY_SIDE or not 1 <= layers <= MAX_ARRAY_LAYERS:
        raise ValueError(f"unexpected texture array: {width}x{height}, {layers} layers")
    if not 1 <= mips <= 16:
        raise ValueError(f"unexpected texture array: {mips} mipmaps")
    per, side = 0, width
    for _ in range(mips):
        per += ((side + 3) // 4) ** 2 * 16  # 16 bytes per 4x4 block
        side = max(1, side // 2)
    return width, layers, per


def array_layers(path: Path) -> Generator[tuple[int, int, bytes], None, None]:
    """Unpack a texture array one layer at a time: (side, layer from 1, its bytes, the full-size picture first).

    The whole array is over 100 MB unpacked; this holds one layer (3 MB) in memory. Raises ValueError
    if the file isn't the layout we read."""
    import zstandard

    with path.open("rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as stream:
        def read(n: int) -> bytes:
            out = bytearray()
            while len(out) < n:
                chunk = stream.read(n - len(out))
                if not chunk:
                    raise ValueError("the texture array ends early")
                out += chunk
            return bytes(out)

        try:
            side, layers, per = _array_header(read(_ARRAY_HEADER))
            for layer in range(1, layers + 1):
                yield side, layer, read(per)
            if stream.read(1):
                raise ValueError("the texture array is longer than its header says")
        except zstandard.ZstdError as exc:
            raise ValueError(f"not a zstd file: {exc}") from exc


def _bc7_header(side: int) -> bytes:
    """A DDS header for one side x side BC7 picture without mipmaps, which Pillow reads."""
    header = bytearray(_ARRAY_HEADER)
    header[:4] = b"DDS "
    # size, flags (caps, height, width, pixel format, linear size), height, width, linear size, depth, mipmaps
    struct.pack_into("<7I", header, 4, 124, 0x1007 | 0x80000, side, side, (side // 4) ** 2 * 16, 0, 1)
    struct.pack_into("<2I4s", header, 76, 32, 0x4, b"DX10")  # pixel format: see the DX10 part
    struct.pack_into("<I", header, 108, 0x1000)  # caps: texture
    struct.pack_into("<5I", header, 128, _BC7[0], _TEXTURE_2D, 0, 1, 0)
    return bytes(header)


def _cut_one(art: Any, p: dict, faces: dict | None, out: Path) -> None:
    """Write one portrait's two pictures from its open sheet or layer: the whole portrait, the close-up."""
    from PIL import Image

    box = (p["x"], p["y"], p["x"] + p["w"], p["y"] + p["h"])
    if box[2] > art.width or box[3] > art.height:
        raise ValueError(f"{key(p['class'], p.get('ascendancy'))} lies outside its sheet")
    dx, dy = round(p["w"] * INSET), round(p["h"] * INSET)
    crops = {"lg": (box[0] + dx, box[1] + dy, box[2] - dx, box[3] - dy), "sm": _close_box(p, faces)}
    for name, (label, px) in zip(_files(p), SIZES.items(), strict=True):
        picture = art.crop(crops[label]).convert("RGBA").resize((px, px), Image.Resampling.LANCZOS)
        # method 6 saves nothing here and takes 90 times as long, beside a tuning run
        picture.save(out / name, "WEBP", quality=82, method=4)


def cut(sheet: Path, name: str, entry: dict, portraits: list[dict], out: Path, faces: dict | None = None) -> None:
    """Cut every portrait of one verified sheet into the folder `out`. Raises if any can't be."""
    from PIL import Image

    if not is_array(name):
        with Image.open(sheet, formats=["WEBP"]) as art:
            art.load()
            for p in portraits:
                _cut_one(art, p, faces, out)
        return
    left = {}
    for p in portraits:
        left.setdefault(p["layer"], []).append(p)
    with closing(array_layers(sheet)) as layers:  # so that Windows can remove the file after an error too
        for side, layer, body in layers:
            if side != entry["size"]:
                raise ValueError(f"the texture array is {side} pixels wide, not {entry['size']}")
            if layer not in left:
                continue
            picture = io.BytesIO(_bc7_header(side) + body[:(side // 4) ** 2 * 16])
            with Image.open(picture, formats=["DDS"]) as art:
                for p in left.pop(layer):
                    if hashlib.sha256(body).hexdigest() != p["sha256"]:
                        raise ValueError(f"layer {layer} isn't {key(p['class'], p.get('ascendancy'))}'s art")
                    _cut_one(art, p, faces, out)
    if left:
        raise ValueError(f"the texture array has no layer {min(left)}")


@contextmanager
def _only_one(cache: Path) -> Iterator[bool | None]:
    """Yields False if another engine on this computer is downloading into this folder now, else True.

    The operating system drops the lock when its process ends, however it ends. Where a folder can't
    be locked (some network drives), it yields None: go on, but another engine may be at work too."""
    with (cache / LOCK).open("a+b") as f:
        ours: bool | None = True
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            busy = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK)
            ours = False if busy else None
        yield ours  # closing the file releases the lock


def _swap_in(new: Path, old: Path) -> None:
    """Replace a picture. Windows refuses while something reads the old one, so wait a moment for that."""
    for wait in (0.1, 0.5, 2, None):
        try:
            os.replace(new, old)
            return
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def _leftovers(cache: Path) -> list[Path]:
    """Work folders of downloads that were cut short, or that couldn't be removed at the time."""
    return list(cache.glob(f"{_WORK}*"))


def update(base: Path | None = None, *, fetch: Fetch | None = None, manifest: dict | None = None,
           faces: dict | None = None) -> dict:
    """Download and cut every stale sheet. Never raises: returns {"updated", "unchanged", "failed"}.
    Nothing is updated or failed when another engine on this computer is already downloading them."""
    a = art(manifest)
    result: dict[str, Any] = {"updated": [], "unchanged": 0, "failed": []}
    if not a or not enabled():
        return result
    cache = cache_dir(base)
    stale = stale_sheets(base, a, faces)
    if stale or _leftovers(cache):
        try:
            cache.mkdir(parents=True, exist_ok=True)
            with _only_one(cache) as ours:
                if ours is False:
                    log.info("another Exalt Engine is downloading the portraits")
                    return result
                stale = stale_sheets(base, a, faces)  # another engine may have just finished
                for leftover in _leftovers(cache) if ours else ():  # without a lock, one may be in use
                    shutil.rmtree(leftover, ignore_errors=True)
                for name in stale:
                    result["updated" if _update_sheet(cache, a, name, faces, fetch) else "failed"].append(name)
        except OSError as exc:  # e.g. a data folder that can't be written to
            log.info("portraits not updated: %s", exc)
            result["failed"] = [n for n in stale if n not in result["updated"]]
    result["unchanged"] = len(a["sheets"]) - len(stale)
    return result


def _update_sheet(cache: Path, a: dict, name: str, faces: dict | None, fetch: Fetch | None) -> bool:
    """Download, check and cut one sheet in a folder of its own, then swap its pictures in."""
    url = SOURCE.format(commit=a["pobCommit"], tree=a["treeVersion"], sheet=name)
    entry, limit = a["sheets"][name], MAX_ARRAY_BYTES if is_array(name) else MAX_SHEET_BYTES
    try:
        with tempfile.TemporaryDirectory(prefix=_WORK, dir=cache, ignore_cleanup_errors=True) as tmp:
            work = Path(tmp)
            sheet = work / "sheet"
            if fetch:
                sheet.write_bytes(fetch(url))
            else:
                _download_to(url, sheet, limit)
            if sheet.stat().st_size > limit or _sha256(sheet) != entry["sha256"]:
                raise ValueError("the download doesn't match the release's fingerprint")
            ours = [p for p in a["portraits"] if p["sheet"] == name]
            cut(sheet, name, entry, ours, work, faces)
            made = {f: _sha256(work / f) for p in ours for f in _files(p)}
            for file_name in made:
                _swap_in(work / file_name, cache / file_name)
        record = _read_record(cache)
        record["version"] = __version__
        # another release's sheets no longer say what is in the folder
        record["sheets"] = {k: v for k, v in record["sheets"].items() if k in a["sheets"]}
        record["sheets"][name] = _cut_id(a, name, faces)
        record["pictures"].update(made)
        _write_atomic(cache / RECORD, json.dumps(record, indent=1).encode())
        return True
    except Exception as exc:  # offline, a changed file, a broken image: the old pictures or initials until next time
        log.info("portrait art %s not updated: %s", name, exc)
        return False


def setup_message(base: Path | None = None) -> str:
    """One line for `exalt-engine setup` about the portraits. Setup never downloads them itself."""
    if not enabled():
        return "Portraits: switched off (EXALT_PORTRAITS), so the viewer shows class initials."
    a = art()
    if not a:
        return "Portraits: this version has none, so the viewer shows class initials."
    stale = stale_sheets(base)
    if not stale:
        return "Portraits: already up to date."
    size = sum(a["sheets"][n].get("bytes") or 0 for n in stale) / 1_000_000
    now = "the current ones" if any(cache_dir(base).glob("*.webp")) else "class initials"
    return (f"Portraits: the class pictures (about {size:.0f} MB to download, once) arrive in the background when "
            f"your AI app starts Exalt Engine. You'll see {now} until they're ready.")


_started: set[Path] = set()
_started_lock = threading.Lock()


def ensure_in_background(base: Path | None = None) -> bool:
    """Start one background download if pictures are missing or out of date. Never waits for it."""
    cache = cache_dir(base)
    if not enabled() or not (stale_sheets(base) or _leftovers(cache)):
        return False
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
