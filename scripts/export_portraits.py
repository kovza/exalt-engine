"""Write src/exalt_engine/data/portrait_art.json: where each class and ascendancy picture is in
Path of Building's passive tree art, and the fingerprints of those art files.

    uv run python scripts/export_portraits.py      (scripts/export_data.sh runs it)

No art is written anywhere: each sheet is downloaded into memory at the pinned PoB commit, checked
against the git blob id PoB's checkout lists for it, measured and hashed. The art is (c) Grinding
Gear Games; exalt_engine/portraits.py fetches it onto each user's own computer.
Honors EXALT_POB_DIR and EXALT_LUAJIT (see scripts/pob-lua.sh).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src" / "exalt_engine" / "data" / "portrait_art.json"
POB_DIR = Path(os.environ.get("EXALT_POB_DIR") or ROOT / "vendor" / "PathOfBuilding-PoE2")
sys.path.insert(0, str(ROOT / "src"))
from exalt_engine.portraits import MAX_SHEET_BYTES, SOURCE  # noqa: E402


def git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def listed_blobs(commit: str, folder: str) -> dict[str, str]:
    # names and blob ids only: this never downloads file contents (PoB's checkout has no images)
    out = subprocess.run(["git", "-C", str(POB_DIR), "ls-tree", commit, f"src/TreeData/{folder}/"],
                         check=True, capture_output=True, text=True).stdout
    blobs = {}
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        blobs[path.rsplit("/", 1)[-1]] = meta.split()[2]
    return blobs


def main() -> None:
    commit = subprocess.run(["git", "-C", str(POB_DIR), "rev-parse", "HEAD"], check=True,
                            capture_output=True, text=True).stdout.strip()
    layout = json.loads(subprocess.run([str(ROOT / "scripts" / "pob-lua.sh"),
                                        str(ROOT / "src" / "exalt_engine" / "lua" / "export_portraits.lua")],
                                       check=True, capture_output=True, text=True).stdout)
    folder = layout["treeVersion"]
    blobs = listed_blobs(commit, folder)
    portraits = sorted(layout["portraits"], key=lambda p: (p["class"], p.get("ascendancy") or ""))
    sheets = {}
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        for name in sorted({p["sheet"] for p in portraits}):
            r = client.get(SOURCE.format(commit=commit, tree=folder, sheet=name))
            r.raise_for_status()
            data = r.content
            if len(data) > MAX_SHEET_BYTES:
                sys.exit(f"{name} is {len(data)} bytes, over the {MAX_SHEET_BYTES} limit portraits.py allows")
            if git_blob_id(data) != blobs.get(name):
                sys.exit(f"{name}: the download doesn't match PoB's git blob {blobs.get(name)}")
            with Image.open(io.BytesIO(data)) as im:
                width, height = im.size
            for p in portraits:
                if p["sheet"] == name and (p["x"] + p["w"] > width or p["y"] + p["h"] > height):
                    sys.exit(f"{p} lies outside {name} ({width}x{height})")
            sheets[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            print(f"{name}: {len(data)} bytes, {width}x{height}", file=sys.stderr)
    out = {
        "pobCommit": commit,
        "treeVersion": folder,
        "sheets": sheets,
        "portraits": portraits,
    }
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}: {len(portraits)} portraits from {len(sheets)} sheets", file=sys.stderr)


if __name__ == "__main__":
    main()
