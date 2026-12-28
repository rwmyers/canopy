#!/usr/bin/env bash
# Scans the C++ and Rust projects with the Rust program. Each graph has to be the same as Python's,
# byte for byte. Run venation's tools/check-projects.sh first: it fetches the code and saves what
# Python finds. InfiniTime also has Python files. Rust can't read those yet, so their facts come
# from Python. CANOPY_RUST is the program, and VENATION the folder with venation in it.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
venation=${VENATION:-$here/../../venation}
projects=$venation/.tools/projects
canopy=${CANOPY_RUST:-$here/target/release/canopy}
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
failed=0

while read -r name skip; do
  # shellcheck disable=SC2086
  "$canopy" facts "$projects/code/$name" $skip >"$temporary/facts.json" &&
    python3 "$here/tools/compare-facts.py" "$projects/facts/$name.json" "$temporary/facts.json" "$temporary/all.json" ||
    failed=1
  if [ "$name" = InfiniTime ]; then
    "$venation/venation/target/release/venation" link "$temporary/all.json" >"$temporary/graph.json" || failed=1
  else
    # shellcheck disable=SC2086
    "$canopy" graph "$projects/code/$name" $skip >"$temporary/graph.json" || failed=1
  fi
  if cmp "$temporary/graph.json" "$projects/graphs/$name/graph.json"; then echo "$name: same graph"; else failed=1; fi
done <<'PROJECTS'
firmware-v1
firmware-v2
sensor-v1
sensor-v2
InfiniTime src/libs src/FreeRTOS
ripgrep tests benches
PROJECTS
[ $failed -eq 0 ] || { echo "FAILED: Rust and Python differ"; exit 1; }
