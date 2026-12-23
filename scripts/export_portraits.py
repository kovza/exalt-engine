"""Write src/exalt_engine/data/portrait_art.json: where each class and ascendancy picture is in
Path of Building's passive tree art, and the fingerprints of those art files.

    uv run python scripts/export_portraits.py      (scripts/export_data.sh runs it)

No art is kept anywhere: each sheet is downloaded to a temporary folder at the pinned PoB commit,
checked against the git blob id PoB's checkout lists for it, cut once the way players' computers will,
and hashed. The art is (c) Grinding Gear Games; exalt_engine/portraits.py fetches it onto each user's
own computer.

Portraits never hold up a Path of Building update: if PoB's art is in a layout we don't read, this
warns and keeps the current file, whose pictures still download from the older PoB commit it names.
It adds "kept" with the reason; the next export that can read the art drops it. A download that
fails or doesn't match PoB's git blob still stops the export.
Honors EXALT_POB_DIR and EXALT_LUAJIT (see scripts/pob-lua.sh).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src" / "exalt_engine" / "data" / "portrait_art.json"
POB_DIR = Path(os.environ.get("EXALT_POB_DIR") or ROOT / "vendor" / "PathOfBuilding-PoE2")
sys.path.insert(0, str(ROOT / "src"))
from exalt_engine import portraits  # noqa: E402


class UnknownLayout(Exception):
    """Path of Building's portrait art isn't in a layout we read."""


def git_blob_id(path: Path) -> str:
    h = hashlib.sha1(b"blob %d\0" % path.stat().st_size)
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def listed_blobs(commit: str, folder: str) -> dict[str, str]:
    # names and blob ids only: this never downloads file contents (PoB's checkout has no images)
    out = subprocess.run(["git", "-C", str(POB_DIR), "ls-tree", commit, f"src/TreeData/{folder}/"],
                         check=True, capture_output=True, text=True).stdout
    blobs = {}
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        blobs[path.rsplit("/", 1)[-1]] = meta.split()[2]
    return blobs


def read_sheet(name: str, path: Path, ours: list[dict], work: Path) -> dict:
    """Measure one checked sheet, fill in its portraits' places, and cut them all to be sure players can."""
    entry = {"sha256": portraits._sha256(path), "bytes": path.stat().st_size}
    try:
        if portraits.is_array(name):
            by_layer = {p["layer"]: p for p in ours}
            if len(by_layer) != len(ours):
                raise ValueError("two portraits share a layer")
            for side, layer, body in portraits.array_layers(path):
                entry.update(size=side, layers=layer)  # the last one is the number of layers
                if p := by_layer.get(layer):
                    p.update(x=0, y=0, w=side, h=side, sha256=hashlib.sha256(body).hexdigest())
        portraits.cut(path, name, entry, ours, work)
    except Exception as exc:  # the file is PoB's own (its git blob matched), so whatever is wrong is its layout
        if isinstance(exc, OSError) and exc.errno is not None:
            raise  # this computer's disk, not the art (Pillow's own errors have no errno)
        why = str(exc)  # it goes into the art file and the run's page: no paths of this computer
        for own in (repr(str(path)), repr(str(work)), str(path), str(work)):
            why = why.replace(own, "the file")
        raise UnknownLayout(f"{name}: {type(exc).__name__}: {why}") from exc
    return entry


def build(layout: dict, commit: str, blobs: dict[str, str], download: Callable[[str, Path, int], None]) -> dict:
    """The art file for this layout. Raises UnknownLayout, or SystemExit if a download is not PoB's file."""
    if layout.get("unknown"):
        raise UnknownLayout(layout["unknown"])
    folder = layout["treeVersion"]
    try:
        ours = sorted(layout["portraits"], key=lambda p: (p["class"], p.get("ascendancy") or ""))
        names = sorted({p["sheet"] for p in ours})
    except (KeyError, TypeError, AttributeError) as exc:
        raise UnknownLayout(f"a portrait without its class or sheet ({type(exc).__name__}: {exc})") from exc
    sheets = {}
    with tempfile.TemporaryDirectory(prefix="exalt-portraits-") as tmp:
        for name in names:
            if name not in blobs:
                raise UnknownLayout(f"{name} is not in Path of Building's repository")
            path = Path(tmp) / "sheet"
            limit = portraits.MAX_ARRAY_BYTES if portraits.is_array(name) else portraits.MAX_SHEET_BYTES
            try:
                download(portraits.SOURCE.format(commit=commit, tree=folder, sheet=name), path, limit)
            except ValueError as exc:  # over the size limit portraits.py allows
                raise UnknownLayout(f"{name}: {exc}") from exc
            if git_blob_id(path) != blobs[name]:
                sys.exit(f"{name}: the download doesn't match PoB's git blob {blobs[name]}")
            sheets[name] = read_sheet(name, path, [p for p in ours if p["sheet"] == name], Path(tmp))
            print(f"{name}: {sheets[name]['bytes']} bytes", file=sys.stderr)
    out = {"pobCommit": commit, "treeVersion": folder, "sheets": sheets, "portraits": ours}
    if not portraits.art(out):
        raise UnknownLayout("the exported art file isn't one portraits.py accepts")
    return out


def keep_current(reason: str) -> dict:
    """The current art file, marked as kept, with a warning on the run."""
    current = portraits.art(json.loads(OUT.read_text(encoding="utf-8"))) if OUT.is_file() else {}
    if not current:
        sys.exit(f"Path of Building's portrait art can't be read ({reason}), and there is no current art file to keep")
    reason = " ".join(reason.split())
    message = (f"Path of Building's portrait art is in a layout we don't read ({reason}). Kept the current portraits, "
               f"from PoB {current['pobCommit'][:12]}: a new class or ascendancy shows its initials until "
               "scripts/export_portraits.py and portraits.py read the new layout.")
    print(f"warning: {message}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Portraits kept::{message}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"**Portraits kept.** {message}\n")
    return {**current, "kept": reason}


def main() -> None:
    commit = subprocess.run(["git", "-C", str(POB_DIR), "rev-parse", "HEAD"], check=True,
                            capture_output=True, text=True).stdout.strip()
    layout = json.loads(subprocess.run([str(ROOT / "scripts" / "pob-lua.sh"),
                                        str(ROOT / "src" / "exalt_engine" / "lua" / "export_portraits.lua")],
                                       check=True, capture_output=True, text=True).stdout)
    try:
        out = build(layout, commit, listed_blobs(commit, layout["treeVersion"]), portraits._download_to)
    except UnknownLayout as exc:
        out = keep_current(str(exc))
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}: {len(out['portraits'])} portraits from {len(out['sheets'])} sheets",
          file=sys.stderr)


if __name__ == "__main__":
    main()
