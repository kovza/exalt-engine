"""Skill icons, kept on the user's own computer.

The icons are Grinding Gear Games' art, as Path of Building ships it: one sheet,
src/Data/Skills/gem-icons_64_64_BC1.dds.zst, a zstd-packed DDS texture array with one 64x64 icon per
layer. They are never in this repository or in a release. `exalt-engine setup`, or the engine quietly
in the background the first time it needs them, downloads the sheet from Path of Building's GitHub at
the pinned PoB commit, checks it against the fingerprint in data/gem_icon_art.json (made at release
time by scripts/export_gem_icons.py, with which layer each skill uses), cuts each icon into a small
WebP and keeps those in the data folder (icons/). The sheet itself is never saved.

Support gems have no icons in Path of Building: the viewer colours their dots by the gem's attribute
instead (support_colours, which is game data, not art, so the public site has it too). Without the
icons (offline, a failed download, or EXALT_ICONS=off) the viewer and the build card look as they
did before: a dot, or the skill's name alone. The next start tries again.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import struct
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import portraits
from .portraits import Fetch
from .saved_builds import data_dir

log = logging.getLogger(__name__)

SOURCE = ("https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/"
          "{commit}/src/Data/Skills/{sheet}")
DATA = Path(__file__).resolve().parent / "data"
ART_FILE = DATA / "gem_icon_art.json"
SUPPORTS_FILE = DATA / "supports.json"
MAX_SHEET_BYTES = portraits.MAX_SHEET_BYTES  # the download (about 2 MB)
MAX_UNPACKED_BYTES = 16_000_000  # the sheet unpacked (about 2.2 MB): a bigger one is refused, not unpacked
MAX_LAYERS = 4096
MAX_CARD_ICON_BYTES = 14_000  # the largest icon the build card is sent (its 20,000 base64 characters); real ones are about 2 KB
CREDIT = portraits.CREDIT
INDEX = "index.json"
CUT_VERSION = 1  # change it when the way icons are cut changes, so every cache cuts them again
COLOURS = ("str", "dex", "int")
_STEM = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_FILE_RE = re.compile(_STEM + r"\.webp")
_STEM_RE = re.compile(_STEM)
_SHEET_RE = re.compile(r"gem-icons_\d+_\d+_BC1\.dds\.zst")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_DDS_HEADER = 128  # "DDS " and the 124-byte header
_DX10_HEADER = 20
_BC1 = (71, 72)  # DXGI_FORMAT_BC1_UNORM and its sRGB twin
_TEXTURE_2D = 3


def enabled(env: dict[str, str] | None = None) -> bool:
    """False when the user switched icons off (EXALT_ICONS=off, 0, false or no)."""
    env = os.environ if env is None else env
    return (env.get("EXALT_ICONS") or "").strip().lower() not in {"off", "0", "false", "no"}


def _valid_art(a: Any) -> bool:
    if not isinstance(a, dict) or not _COMMIT_RE.fullmatch(str(a.get("pobCommit"))):
        return False
    sheet, size, layers = a.get("sheet"), a.get("size"), a.get("layers")
    if not (isinstance(sheet, dict) and _SHEET_RE.fullmatch(str(sheet.get("name")))
            and _HEX64.fullmatch(str(sheet.get("sha256")))):
        return False
    if not (_int(size) and 4 <= size <= 256 and size % 4 == 0 and _int(layers) and 1 <= layers <= MAX_LAYERS):
        return False
    stems, skills, names = a.get("icons"), a.get("skills"), a.get("names")
    if not (isinstance(stems, dict) and isinstance(skills, dict) and isinstance(names, dict)):
        return False
    if not all(isinstance(k, str) and _STEM_RE.fullmatch(k) and _int(v) and 1 <= v <= layers for k, v in stems.items()):
        return False
    return all(isinstance(k, str) and k and v in stems for m in (skills, names) for k, v in m.items())


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


@lru_cache(maxsize=1)
def _packaged_art() -> dict:
    try:
        a = json.loads(ART_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return a if _valid_art(a) else {}


def art(manifest: dict | None = None) -> dict:
    """What to download and which layer each icon is: data/gem_icon_art.json, or {} if it is unusable."""
    if manifest is None:
        return _packaged_art()
    return manifest if _valid_art(manifest) else {}


def _cut_id(a: dict) -> str:
    """What the icons are made from and how: it changes when any of them would come out different."""
    how = {"sha256": a["sheet"]["sha256"], "cut": CUT_VERSION, "size": a["size"], "layers": a["layers"],
           "icons": a["icons"]}
    return hashlib.sha256(json.dumps(how, sort_keys=True).encode()).hexdigest()


def cache_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "icons"


def _done(cache: Path) -> str:
    try:
        made = json.loads((cache / INDEX).read_text(encoding="utf-8")).get("cut")
    except (OSError, ValueError, AttributeError):
        return ""
    return made if isinstance(made, str) else ""


def stale(base: Path | None = None, manifest: dict | None = None) -> bool:
    """True when the icons must be (re)made: new or changed art, or icons missing from the folder."""
    a = art(manifest)
    if not a:
        return False
    cache = cache_dir(base)
    return _done(cache) != _cut_id(a) or not all((cache / f"{stem}.webp").is_file() for stem in a["icons"])


def _unpack(blob: bytes) -> bytes:
    """The sheet's DDS bytes. Refuses (before unpacking it all) a sheet that unpacks to more than the limit."""
    import zstandard

    out, size = [], 0
    for chunk in zstandard.ZstdDecompressor().read_to_iter(blob):
        size += len(chunk)
        if size > MAX_UNPACKED_BYTES:
            raise ValueError("the icon sheet unpacks to more than the limit")
        out.append(chunk)
    return b"".join(out)


def _layer_bytes(size: int, mips: int) -> int:
    """Bytes one BC1 layer takes with its mipmaps (8 bytes per 4x4 block)."""
    total, side = 0, size
    for _ in range(max(1, mips)):
        total += max(1, (side + 3) // 4) ** 2 * 8
        side = max(1, side // 2)
    return total


def _layers(dds: bytes, size: int, layers: int) -> tuple[int, int]:
    """Check the sheet is the texture array the art file describes; returns (start of layer 1, bytes per layer)."""
    if len(dds) < _DDS_HEADER + _DX10_HEADER or dds[:4] != b"DDS ":
        raise ValueError("not a DDS file")
    header_size, _, height, width, _, _, mips = struct.unpack_from("<7I", dds, 4)
    fourcc = dds[84:88]
    dxgi, dimension, _, array, _ = struct.unpack_from("<5I", dds, _DDS_HEADER)
    if header_size != 124 or fourcc != b"DX10" or dxgi not in _BC1 or dimension != _TEXTURE_2D:
        raise ValueError("not a BC1 texture array")
    if (width, height, array) != (size, size, layers) or not 1 <= mips <= 16:
        raise ValueError(f"the sheet is {width}x{height} with {array} layers, not what the art file says")
    per = _layer_bytes(size, mips)
    start = _DDS_HEADER + _DX10_HEADER
    if len(dds) != start + per * layers:
        raise ValueError("the sheet's size doesn't match its header")
    return start, per


def _dxt1_header(size: int) -> bytes:
    """A plain DDS header for one size x size BC1 (DXT1) picture without mipmaps, which Pillow reads."""
    header = bytearray(_DDS_HEADER)
    header[:4] = b"DDS "
    # size, flags (caps, height, width, pixel format, linear size), height, width, linear size, depth, mipmaps
    struct.pack_into("<7I", header, 4, 124, 0x1007 | 0x80000, size, size, (size // 4) ** 2 * 8, 0, 1)
    struct.pack_into("<2I4s", header, 76, 32, 0x4, b"DXT1")  # pixel format: four-character code DXT1
    struct.pack_into("<I", header, 108, 0x1000)  # caps: texture
    return bytes(header)


def _cut(blob: bytes, a: dict) -> dict[str, bytes]:
    """Every icon the art file lists, from the verified sheet, as {file name: WebP bytes}."""
    from PIL import Image

    size, dds = a["size"], _unpack(blob)
    start, per = _layers(dds, size, a["layers"])
    header, first = _dxt1_header(size), (size // 4) ** 2 * 8  # the full-size picture comes first in each layer
    out = {}
    for stem, layer in sorted(a["icons"].items()):
        at = start + (layer - 1) * per
        with Image.open(io.BytesIO(header + dds[at:at + first])) as picture:
            buf = io.BytesIO()
            picture.convert("RGB").save(buf, "WEBP", quality=85, method=6)
        out[f"{stem}.webp"] = buf.getvalue()
    return out


def update(base: Path | None = None, *, fetch: Fetch | None = None, manifest: dict | None = None) -> dict:
    """Download and cut the sheet if the icons are stale. Never raises: returns {"updated", "unchanged", "failed"}
    (lists of sheet names and a count, as portraits.update)."""
    a = art(manifest)
    result: dict[str, Any] = {"updated": [], "unchanged": 0, "failed": []}
    if not a or not enabled():
        return result
    cache, name = cache_dir(base), a["sheet"]["name"]
    if not stale(base, a):
        result["unchanged"] = 1
        _prune(cache, a)
        return result
    try:
        data = (fetch or portraits._download)(SOURCE.format(commit=a["pobCommit"], sheet=name))
        if len(data) > MAX_SHEET_BYTES or hashlib.sha256(data).hexdigest() != a["sheet"]["sha256"]:
            raise ValueError("the download doesn't match the release's fingerprint")
        pictures = _cut(data, a)
        cache.mkdir(parents=True, exist_ok=True)
        for file_name, body in pictures.items():
            portraits._write_atomic(cache / file_name, body)
        portraits._write_atomic(cache / INDEX, json.dumps({"cut": _cut_id(a)}).encode())
        result["updated"].append(name)
    except Exception as exc:  # offline, a changed file, a broken sheet: dots until next time
        log.info("skill icons not updated: %s", exc)
        result["failed"].append(name)
    _prune(cache, a)
    return result


def setup_message(result: dict) -> str:
    """One line for `exalt-engine setup` about the icons."""
    if not enabled():
        return "Skill icons: switched off (EXALT_ICONS), so the viewer shows dots."
    if not art():
        return "Skill icons: this version has none, so the viewer shows dots."
    if result["failed"]:
        return ("Skill icons: couldn't download them now; Exalt Engine tries again when it starts, and shows "
                "dots until then.")
    if result["updated"]:
        return "Skill icons: downloaded (Path of Exile art © Grinding Gear Games)."
    return "Skill icons: already up to date."


def _prune(cache: Path, a: dict) -> None:
    """Remove icons the art file no longer lists."""
    if not cache.is_dir():
        return
    keep = {f"{stem}.webp" for stem in a["icons"]}
    for path in cache.glob("*.webp"):
        if path.name not in keep:
            path.unlink(missing_ok=True)


_started: set[Path] = set()
_started_lock = threading.Lock()


def ensure_in_background(base: Path | None = None) -> bool:
    """Start one background download if icons are missing or out of date. Never waits for it."""
    if not enabled() or not stale(base):
        return False
    cache = cache_dir(base)
    with _started_lock:
        if cache in _started:
            return False
        _started.add(cache)
    threading.Thread(target=update, args=(base,), name="exalt-icons", daemon=True).start()
    return True


def file_for(name: str, base: Path | None = None) -> Path | None:
    """The cached icon called `name` (e.g. "sorceressarc.webp"), if it is one of ours and exists."""
    a = art()
    if not a or not enabled() or not _FILE_RE.fullmatch(name) or name[:-5] not in a["icons"]:
        return None
    path = cache_dir(base) / name
    return path if path.is_file() else None


def stem_for(skill_name: str | None = None, skill_id: str | None = None, manifest: dict | None = None) -> str | None:
    """The icon of a skill gem: by Path of Building's skill id, else by the gem's name (any case)."""
    a = art(manifest)
    if not a:
        return None
    if skill_id and skill_id in a["skills"]:
        return a["skills"][skill_id]
    name = " ".join(str(skill_name or "").split())
    if not name:
        return None
    if name in a["names"]:
        return a["names"][name]
    folded = {k.casefold(): v for k, v in a["names"].items()}
    return folded.get(name.casefold())


def data_uri(skill_name: str | None, *, base: Path | None = None) -> str | None:
    """The build card's main skill icon as a data: URL, or None (the card shows the name alone)."""
    stem = stem_for(skill_name)
    path = file_for(f"{stem}.webp", base) if stem else None
    if not path:
        return None
    data = path.read_bytes()
    if len(data) > MAX_CARD_ICON_BYTES:  # the card takes 20,000 characters at most; an icon is about 2 KB
        return None
    return "data:image/webp;base64," + base64.b64encode(data).decode()


@lru_cache(maxsize=1)
def support_colours() -> dict:
    """Each support gem's attribute ("str", "dex" or "int"), by lowercase name and by Path of Building's skill id:
    {"supports": {...}, "supportIds": {...}}. Game data, not art: the public site gets it too."""
    try:
        rows = json.loads(SUPPORTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rows = []
    names, ids = {}, {}
    for row in rows if isinstance(rows, list) else []:
        colour = row.get("color") if isinstance(row, dict) else None
        if colour not in COLOURS:
            continue
        if isinstance(row.get("name"), str) and row["name"].strip():
            names[" ".join(row["name"].split()).lower()] = colour
        if isinstance(row.get("skillId"), str) and row["skillId"]:
            ids[row["skillId"]] = colour
    return {"supports": dict(sorted(names.items())), "supportIds": dict(sorted(ids.items()))}


def viewer_manifest(base: Path | None = None) -> dict:
    """data/icons.json as the local viewer gets it: the icons this computer has, and the support colours."""
    out: dict[str, Any] = {"credit": CREDIT, "skills": {}, "names": {}, **support_colours()}
    a = art()
    if not a or not enabled():
        return out
    cache = cache_dir(base)
    have = {stem for stem in a["icons"] if (cache / f"{stem}.webp").is_file()}
    out["skills"] = {k: f"icons/{v}.webp" for k, v in sorted(a["skills"].items()) if v in have}
    out["names"] = {k: f"icons/{v}.webp" for k, v in sorted(a["names"].items()) if v in have}
    return out
