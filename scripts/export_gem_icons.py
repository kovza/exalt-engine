"""Write src/exalt_engine/data/gem_icon_art.json: which icon in Path of Building's gem icon sheet each skill
uses, and the sheet's fingerprint.

    uv run python scripts/export_gem_icons.py      (scripts/export_data.sh runs it)

No art is written anywhere: the sheet is downloaded into memory at the pinned PoB commit, checked
against the git blob id PoB's checkout lists for it, unpacked to check its layout, and hashed. The art
is (c) Grinding Gear Games; exalt_engine/icons.py fetches it onto each user's own computer.
Run it after export_data.lua (it reads data/skills.json for the gems' names).
Honors EXALT_POB_DIR and EXALT_LUAJIT (see scripts/pob-lua.sh).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "src" / "exalt_engine" / "data"
OUT = DATA / "gem_icon_art.json"
POB_DIR = Path(os.environ.get("EXALT_POB_DIR") or ROOT / "vendor" / "PathOfBuilding-PoE2")
sys.path.insert(0, str(ROOT / "src"))
from exalt_engine.icons import MAX_SHEET_BYTES, SOURCE, _layers, _unpack  # noqa: E402

SIZE = 64  # the sheet's icons are 64x64 (its name says so)


def git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def listed_blob(commit: str, name: str) -> str | None:
    # names and blob ids only: this never downloads file contents (PoB's checkout has no images)
    out = subprocess.run(["git", "-C", str(POB_DIR), "ls-tree", commit, f"src/Data/Skills/{name}"],
                         check=True, capture_output=True, text=True).stdout.split()
    return out[2] if len(out) >= 4 else None


def stem(icon: str) -> str:
    """The icon's file name stem: "Art/2DArt/SkillIcons/SorceressArc.dds" -> "sorceressarc"."""
    base = icon.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")


def main() -> None:
    commit = subprocess.run(["git", "-C", str(POB_DIR), "rev-parse", "HEAD"], check=True,
                            capture_output=True, text=True).stdout.strip()
    layout = json.loads(subprocess.run([str(ROOT / "scripts" / "pob-lua.sh"),
                                        str(ROOT / "src" / "exalt_engine" / "lua" / "export_gem_icons.lua")],
                                       check=True, capture_output=True, text=True).stdout)
    name = layout["sheet"]
    if f"_{SIZE}_{SIZE}_" not in name:
        sys.exit(f"{name}: expected {SIZE}x{SIZE} icons")
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        r = client.get(SOURCE.format(commit=commit, sheet=name))
        r.raise_for_status()
        data = r.content
    if len(data) > MAX_SHEET_BYTES:
        sys.exit(f"{name} is {len(data)} bytes, over the {MAX_SHEET_BYTES} limit icons.py allows")
    if git_blob_id(data) != listed_blob(commit, name):
        sys.exit(f"{name}: the download doesn't match PoB's git blob")
    dds = _unpack(data)
    layers = int.from_bytes(dds[128 + 12:128 + 16], "little")  # the DX10 header's array size
    _layers(dds, SIZE, layers)  # the layout icons.py expects, or it stops here

    # one file per icon: skills that share an icon share the file; two icons never share a name
    icons: dict[str, int] = {}
    by_layer: dict[int, str] = {}
    skills: dict[str, str] = {}
    for skill_id, s in sorted(layout["skills"].items()):
        layer = s["layer"]
        if not 1 <= layer <= layers:
            sys.exit(f"{skill_id}: layer {layer} is not in the sheet ({layers} layers)")
        if layer not in by_layer:
            base = stem(s["icon"]) or "icon"
            pick = base if base not in icons else f"{base}-{layer}"
            icons[pick], by_layer[layer] = layer, pick
        skills[skill_id] = by_layer[layer]
    gems = json.loads((DATA / "skills.json").read_text(encoding="utf-8"))
    names = {g["name"]: skills[g["skillId"]] for g in gems if g.get("skillId") in skills}
    missing = sorted(g["name"] for g in gems if g.get("skillId") not in skills)
    out = {
        "pobCommit": commit,
        "sheet": {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)},
        "size": SIZE,
        "layers": layers,
        "icons": dict(sorted(icons.items())),
        "skills": skills,
        "names": dict(sorted(names.items())),
    }
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}: {len(icons)} icons for {len(skills)} skills, {len(names)} of "
          f"{len(gems)} gems by name ({len(data)} bytes, {layers} layers)", file=sys.stderr)
    if missing:
        print(f"gems without an icon in Path of Building: {', '.join(missing)}", file=sys.stderr)


if __name__ == "__main__":
    main()
