"""Command-line helper: score or export a candidate build JSON without an AI client.

    uv run exalt-engine-cli score examples/candidate-build.json
    uv run exalt-engine-cli export examples/candidate-build.json
    uv run exalt-engine-cli decode <pob-code-file>     # print the build XML
    uv run exalt-engine-cli benchmark [--testset DIR]  # score the meta test set (see benchmark.py)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from . import pobcode
from .build_format import CandidateBuild
from .pob import PobEngine, PobError


def _load(path: str) -> CandidateBuild:
    try:
        return CandidateBuild.model_validate_json(Path(path).read_text(encoding="utf-8"))
    except ValidationError as exc:
        sys.exit(f"invalid build file:\n{exc}")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["benchmark"]:
        from . import benchmark

        benchmark.main(argv[1:])
        return
    parser = argparse.ArgumentParser(prog="exalt-engine-cli", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("score", "export"):
        p = sub.add_parser(name)
        p.add_argument("build_json")
    p = sub.add_parser("decode")
    p.add_argument("code_file")
    sub.add_parser("benchmark", help="score the meta test set into benchmark.json (--help for options)")
    args = parser.parse_args(argv)

    if args.cmd == "decode":
        try:
            print(pobcode.decode(Path(args.code_file).read_text(encoding="utf-8")))
        except pobcode.PobCodeError as exc:
            sys.exit(str(exc))
        return

    build = _load(args.build_json)
    from .server import driver_payload

    engine = PobEngine()
    try:
        result = engine.score(driver_payload(build))
    except PobError as exc:
        sys.exit(f"PoB error: {exc}")
    finally:
        engine.close()

    if args.cmd == "export":
        from .server import _inject_notes

        print(pobcode.encode(_inject_notes(result["xml"], build)))
        return
    from .server import _summarise

    print(json.dumps({"name": build.name, **_summarise(result)}, indent=2))


if __name__ == "__main__":
    main()
