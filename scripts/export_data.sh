#!/usr/bin/env bash
# Regenerate all committed data from the pinned Path of Building checkout:
#   src/exalt_engine/data/{skills,supports,passives,uniques,meta}.json
#   viewer/data/tree.json
#   src/exalt_engine/data/portrait_art.json (positions and fingerprints of the portrait art, not the art)
# Honors EXALT_POB_DIR and EXALT_LUAJIT (see scripts/pob-lua.sh).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
POB_DIR="${EXALT_POB_DIR:-$ROOT/vendor/PathOfBuilding-PoE2}"

POB_COMMIT_SHA="$(git -C "$POB_DIR" rev-parse HEAD)" || {
  echo "error: cannot read the PoB commit from $POB_DIR (run scripts/setup_pob.sh)" >&2
  exit 1
}

# PoB's own version number, as players see it (the update notice names it)
POB_VERSION="$(sed -n 's/.*<Version number="\([0-9][0-9.]*\)".*/\1/p' "$POB_DIR/manifest.xml" | head -n 1)"
if [ -z "$POB_VERSION" ]; then
  echo "error: cannot read PoB's version number from $POB_DIR/manifest.xml" >&2
  exit 1
fi

mkdir -p src/exalt_engine/data viewer/data
LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT

# Run one exporter; PoB is chatty on stderr, so only show its log if the run fails.
run() {
  local label="$1"
  shift
  echo "$label ..." >&2
  if ! scripts/pob-lua.sh "$@" 2>"$LOG"; then
    echo "error: $label failed. PoB output:" >&2
    tail -n 40 "$LOG" >&2
    exit 1
  fi
}

run "Exporting game data (PoB ${POB_COMMIT_SHA:0:12})" \
  src/exalt_engine/lua/export_data.lua "$ROOT/src/exalt_engine/data" "$POB_COMMIT_SHA" "$POB_VERSION"
run "Exporting passive tree" \
  src/exalt_engine/lua/export_tree.lua "$ROOT/viewer/data/tree.json"

echo "Exporting portrait positions and fingerprints ..." >&2
uv run --quiet python scripts/export_portraits.py

echo "Exporting skill icon positions and the icon sheet's fingerprint ..." >&2
uv run --quiet python scripts/export_gem_icons.py

ls -l src/exalt_engine/data/*.json viewer/data/tree.json >&2
