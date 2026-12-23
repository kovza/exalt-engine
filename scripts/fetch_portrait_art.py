"""Download the art sheets data/portrait_art.json lists into a folder, for the test that cuts the real art.

    uv run python scripts/fetch_portrait_art.py --key      the sheets' fingerprint (CI's cache key)
    uv run python scripts/fetch_portrait_art.py FOLDER     download what the folder doesn't have yet
    EXALT_PORTRAIT_ART=FOLDER uv run pytest tests/test_portraits.py

The art is (c) Grinding Gear Games: keep the folder out of the repository (portrait-art/ is ignored).
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from exalt_engine import portraits  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    art = portraits.art()
    if not art:
        sys.exit("data/portrait_art.json isn't usable")
    if argv[0] == "--key":
        print(hashlib.sha256("".join(sorted(s["sha256"] for s in art["sheets"].values())).encode()).hexdigest()[:16])
        return 0
    folder = Path(argv[0])
    folder.mkdir(parents=True, exist_ok=True)
    for name, sheet in sorted(art["sheets"].items()):
        path = folder / name
        if not (path.is_file() and portraits._sha256(path) == sheet["sha256"]):
            url = portraits.SOURCE.format(commit=art["pobCommit"], tree=art["treeVersion"], sheet=name)
            portraits._download_to(url, path, portraits.MAX_ARRAY_BYTES)
            if portraits._sha256(path) != sheet["sha256"]:
                path.unlink()
                sys.exit(f"{name}: the download doesn't match data/portrait_art.json")
        print(f"{name}: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
