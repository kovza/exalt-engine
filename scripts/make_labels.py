"""Create or update the repository's issue labels from .github/labels.json.

    uv run scripts/make_labels.py            # print the gh commands, change nothing
    uv run scripts/make_labels.py --apply    # run them (needs the gh command, logged in)

`gh label create --force` updates a label that already exists, so running it again is safe. Labels that
aren't in the file are left alone. The issue forms in .github/ISSUE_TEMPLATE/ add `bug` and `enhancement`
by themselves; the app and system labels are added by hand.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

LABELS = Path(__file__).resolve().parent.parent / ".github" / "labels.json"


def commands(labels: list[dict]) -> list[list[str]]:
    return [["gh", "label", "create", label["name"], "--color", label["color"],
             "--description", label["description"], "--force"] for label in labels]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ["--apply"]):
        print(__doc__, file=sys.stderr)
        return 2
    cmds = commands(json.loads(LABELS.read_text(encoding="utf-8")))
    for cmd in cmds:
        print(shlex.join(cmd))
        if argv == ["--apply"]:
            subprocess.run(cmd, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
