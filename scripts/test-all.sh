#!/usr/bin/env bash
# Every test, as required before every merge: the full Python suite (the slow optimizer and benchmark
# tests too) on 4 workers, then the viewer's in-browser tests in headless Chromium.
# A plain `uv run pytest` is only the fast set (see [tool.pytest.ini_options] in pyproject.toml).
# Only one full run at a time on this computer, across every worktree: a second one waits for the
# first (tests/conftest.py). Extra arguments go to pytest, e.g. scripts/test-all.sh -x
set -euo pipefail
cd "$(dirname "$0")/.."

PLAYWRIGHT_VERSION="${PLAYWRIGHT_VERSION:-1.66.0}"  # the same as the viewer job in .github/workflows/ci.yml

start=$SECONDS
uv run pytest -m "" -q -rs "$@"
python_s=$((SECONDS - start))

start=$SECONDS
uv run --no-project --with "playwright==$PLAYWRIGHT_VERSION" python scripts/viewer_tests.py
viewer_s=$((SECONDS - start))

echo "All tests passed: Python ${python_s}s, viewer ${viewer_s}s."
