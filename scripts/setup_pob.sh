#!/usr/bin/env bash
# Fetch the pinned copy of Path of Building Community (PoE2) into ./vendor
# (gitignored), then run a smoke test. Nothing here touches the game.
#
# Requirements: git, plus LuaJIT for the smoke test: either `luajit` on PATH
# (macOS: `brew install luajit`; Debian/Ubuntu: `sudo apt install luajit`) or
# one built with scripts/build_luajit.sh. No LuaRocks or native modules needed.
# SKIP_SMOKE=1 skips the smoke test (e.g. on Windows CI, which runs pytest instead).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=pins.env
source "$ROOT/scripts/pins.env"
POB_REPO="https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2.git"
POB_COMMIT="${POB_COMMIT_OVERRIDE:-$POB_COMMIT}"
VENDOR="$ROOT/vendor"
POB_DIR="$VENDOR/PathOfBuilding-PoE2"

command -v git >/dev/null || { echo "error: 'git' not found on PATH" >&2; exit 1; }

mkdir -p "$VENDOR"
if [ ! -d "$POB_DIR/.git" ]; then
  git init -q "$POB_DIR"
  git -C "$POB_DIR" remote add origin "$POB_REPO"
fi

# Sparse, blob-filtered checkout: Lua sources and data only, no images or Windows binaries.
git -C "$POB_DIR" config core.sparseCheckout true
git -C "$POB_DIR" sparse-checkout set --no-cone \
  '/*' '!*.png' '!*.jpg' '!*.webp' '!*.zst' '!*.dds' '!/runtime/*.dll' '!/runtime/*.exe' '!/runtime-win32.zip'
echo "Fetching Path of Building PoE2 @ ${POB_COMMIT:0:12} ..."
git -C "$POB_DIR" fetch -q --depth 1 --filter=blob:none origin "$POB_COMMIT"
git -C "$POB_DIR" -c advice.detachedHead=false checkout -q FETCH_HEAD

echo "OK: PoB at $POB_DIR"
if [ "${SKIP_SMOKE:-}" = "1" ]; then exit 0; fi
echo "Smoke test:"
"$ROOT/scripts/pob-lua.sh" "$ROOT/src/exalt_engine/lua/smoke.lua"
