#!/usr/bin/env bash
# Run a Lua script inside headless Path of Building.
# Usage: scripts/pob-lua.sh /abs/path/to/script.lua [args...]
# Honors EXALT_POB_DIR (default ./vendor/PathOfBuilding-PoE2) and EXALT_LUAJIT
# (default: ./vendor/luajit/bin/luajit from scripts/build_luajit.sh, else `luajit`).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
POB_DIR="${EXALT_POB_DIR:-$ROOT/vendor/PathOfBuilding-PoE2}"
LUAJIT="${EXALT_LUAJIT:-}"
if [ -z "$LUAJIT" ]; then
  if [ -x "$ROOT/vendor/luajit/bin/luajit" ]; then LUAJIT="$ROOT/vendor/luajit/bin/luajit"; else LUAJIT=luajit; fi
fi
LUA_DIR="$ROOT/src/exalt_engine/lua"
SCRIPT="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
shift
[ -f "$POB_DIR/src/HeadlessWrapper.lua" ] || { echo "PoB not found at $POB_DIR; run scripts/setup_pob.sh" >&2; exit 1; }
cd "$POB_DIR/src"
export LUA_PATH="$LUA_DIR/?.lua;$POB_DIR/runtime/lua/?.lua;$POB_DIR/runtime/lua/?/init.lua;;"
# No native modules: src/exalt_engine/lua/lua-utf8.lua stands in for the luautf8 rock.
export LUA_CPATH=""
exec "$LUAJIT" "$SCRIPT" "$@"
