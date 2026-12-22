#!/usr/bin/env bash
# Build the pinned LuaJIT into ./vendor/luajit (macOS and Linux). Release wheels
# bundle this binary so users don't need to install LuaJIT. On Windows use
# scripts/build_luajit.ps1 (MSVC) instead.
#
# Requirements: git, make and a C compiler (macOS: Xcode Command Line Tools).
# Env:
#   MACOS_ARCH=x86_64|arm64   cross-build for that macOS architecture
#   MACOSX_DEPLOYMENT_TARGET  oldest macOS to support (default 11.0)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=pins.env
source "$ROOT/scripts/pins.env"
SRC="$ROOT/vendor/luajit-src"
OUT="$ROOT/vendor/luajit"

for tool in git make cc; do
  command -v "$tool" >/dev/null || { echo "error: '$tool' not found on PATH" >&2; exit 1; }
done

if [ ! -d "$SRC/.git" ]; then
  git init -q "$SRC"
  git -C "$SRC" remote add origin https://github.com/LuaJIT/LuaJIT.git
fi
echo "Fetching LuaJIT @ ${LUAJIT_COMMIT:0:12} ..."
# Full commit object (not a blob-filtered one): LuaJIT's Makefile derives its
# version number from the commit timestamp.
git -C "$SRC" fetch -q --depth 1 origin "$LUAJIT_COMMIT"
git -C "$SRC" -c advice.detachedHead=false checkout -q -f FETCH_HEAD
git -C "$SRC" clean -qfdx

MAKE_ARGS=(BUILDMODE=static)
if [ "$(uname -s)" = "Darwin" ]; then
  export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-11.0}"
  HOST_ARCH="$(uname -m)"
  TARGET_ARCH="${MACOS_ARCH:-$HOST_ARCH}"
  if [ "$TARGET_ARCH" != "$HOST_ARCH" ]; then
    MAKE_ARGS+=("HOST_CC=clang -arch $HOST_ARCH" "STATIC_CC=clang -arch $TARGET_ARCH"
      "DYNAMIC_CC=clang -arch $TARGET_ARCH -fPIC" "TARGET_LD=clang -arch $TARGET_ARCH")
  fi
fi

echo "Building LuaJIT ..."
make -C "$SRC" -j"$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)" "${MAKE_ARGS[@]}" >/dev/null

rm -rf "$OUT"
mkdir -p "$OUT/bin"
cp "$SRC/src/luajit" "$OUT/bin/luajit"
cp "$SRC/COPYRIGHT" "$OUT/COPYRIGHT"
chmod 755 "$OUT/bin/luajit"
echo "OK: $("$OUT/bin/luajit" -v 2>/dev/null || echo "built $OUT/bin/luajit (cross-compiled)")"
file "$OUT/bin/luajit" 2>/dev/null || true
