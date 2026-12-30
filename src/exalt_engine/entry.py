"""The `exalt-engine` command.

    exalt-engine            run the MCP server over stdio (what AI apps launch)
    exalt-engine setup      connect Exalt Engine to the AI apps on this computer
    exalt-engine check      make sure the bundled Path of Building engine starts
    exalt-engine --version  show versions

Only the server needs the MCP SDK, so the other commands import it lazily.
"""

from __future__ import annotations

import json
import sys
import time
from importlib import resources

from . import __version__

USAGE = """\
Exalt Engine {version}: a Path of Exile 2 theorycrafting server for your AI app (MCP).

  exalt-engine setup       connect it to Claude Code, Cursor, VS Code, Devin Desktop, Antigravity...
  exalt-engine setup --help    more options (--list, --remove, --print-config, ...)
  exalt-engine check       make sure the game engine starts on this computer
  exalt-engine --version   show versions

Your AI app starts the server itself; you don't need to keep this running.
With uv installed, run these as `uvx exalt-engine setup` and so on.
"""

_SETUP_ONLY_FLAGS = {"--list", "--dry-run", "--remove", "--print-config", "-h", "--help"}


def _only_claude_desktop(rest: list[str]) -> bool:
    """setup --client claude-desktop alone: its extension runs its own copy, so this one needn't be checked."""
    names = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "--client"]
    names += [a.split("=", 1)[1] for a in rest if a.startswith("--client=")]
    return bool(names) and all(n == "claude-desktop" for n in names)


def _data_meta() -> dict:
    try:
        return json.loads(resources.files("exalt_engine").joinpath("data/meta.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def version_text() -> str:
    meta = _data_meta()
    commit = str(meta.get("pobCommit", "unknown"))[:12]
    tree = meta.get("treeVersion", "unknown")
    return f"exalt-engine {__version__} (Path of Building PoE2 {commit}, passive tree {tree})"


def check(out=None) -> int:
    """Boot headless Path of Building once and report whether it works."""
    from .pob import TRANSLATED, PobEngine, PobError, translated_engine

    out = out or sys.stdout
    print("Checking the game engine (Path of Building) ...", file=out, flush=True)
    engine = PobEngine()
    start = time.monotonic()
    try:
        engine.request("ping")
        classes = engine.request("classes")
    except PobError as exc:
        print(f"  Problem: {exc}", file=out)
        print("  Please report this at the project's GitHub issues page with the text above.", file=out)
        return 1
    finally:
        engine.close()
    n = len(classes.get("classes", classes)) if isinstance(classes, dict) else len(classes)
    print(f"  OK: engine started in {time.monotonic() - start:.1f}s and knows {n} classes.", file=out)
    if translated_engine(engine.luajit):
        print("  Slow: " + TRANSLATED.replace("\n", "\n  "), file=out)
    return 0


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else list(argv)

    if not argv:
        if sys.stdin.isatty():
            # Started by a person in a terminal, not by an AI app: explain instead of
            # silently waiting for MCP messages.
            sys.stdout.write(USAGE.format(version=__version__))
            sys.exit(0)
        from .server import serve

        serve()
        return

    cmd, rest = argv[0], argv[1:]
    if cmd in ("--version", "-V", "version"):
        print(version_text())
        sys.exit(0)
    if cmd in ("-h", "--help", "help"):
        sys.stdout.write(USAGE.format(version=__version__))
        sys.exit(0)
    if cmd == "check":
        sys.exit(check())
    if cmd == "serve":
        # setup --pin writes --pinned, the Claude Code plugin --plugin: a restart doesn't update this install
        if "--pinned" in rest or "--plugin" in rest:
            from . import updates

            updates.mark_pinned(plugin="--plugin" in rest)
        from .server import serve

        serve()
        return
    if cmd == "setup":
        from . import setup_clients

        code = setup_clients.main(rest)
        if code == 0 and not _SETUP_ONLY_FLAGS.intersection(rest) and not _only_claude_desktop(rest):
            print()
            code = check()
        sys.exit(code)

    sys.stderr.write(f"Unknown command: {cmd}\n\n" + USAGE.format(version=__version__))
    sys.exit(2)


if __name__ == "__main__":
    main()
