#!/usr/bin/env bash
# Scans the pinned projects with the Rust program. Each graph has to be the same as Python's, byte
# for byte. Run venation's tools/check-projects.sh first: it fetches the code and saves what
# Python finds. CANOPY_RUST is the program, and VENATION the folder with venation in it.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
projects=${VENATION:-$here/../../venation}/.tools/projects
canopy=${CANOPY_RUST:-$here/target/release/canopy}
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
failed=0

while read -r name skip; do
  # shellcheck disable=SC2086
  "$canopy" facts "$projects/code/$name" $skip >"$temporary/facts.json" &&
    python3 "$here/tools/compare-facts.py" "$projects/facts/$name.json" "$temporary/facts.json" || failed=1
  # shellcheck disable=SC2086
  "$canopy" scan "$projects/code/$name" --out "$temporary/$name" ${skip:+$(printf -- '--ignore %s ' $skip)} >/dev/null || failed=1
  # Python doesn't read documentation comments, so they're left out here. tests/docs.rs covers them
  sed -i -E 's/, "doc": "([^"\\]|\\.)*"\}(,?)$/}\2/' "$temporary/$name/graph.json"
  if cmp "$temporary/$name/graph.json" "$projects/graphs/$name/graph.json"; then echo "$name: same graph"; else failed=1; fi
done <<'PROJECTS'
firmware-v1
firmware-v2
notes-v1
notes-v2
sensor-v1
sensor-v2
InfiniTime src/libs src/FreeRTOS
ripgrep tests benches
pip
PROJECTS
[ $failed -eq 0 ] || { echo "FAILED: Rust and Python differ"; exit 1; }
