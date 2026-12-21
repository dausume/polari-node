#!/bin/sh
# mj-3: bake the framework code the /mech/assembly-build route runs (the SAME assembly_worker.py and the family
# builders it imports) into the build context, with the framework commit it came from. Run before `docker build`.
#   ./sync-framework.sh [path to polari-framework, default ../polari-framework]
set -eu
SRC=${1:-../polari-framework}
DST=$(dirname "$0")/framework
rm -rf "$DST"
mkdir -p "$DST/modules"
cp -r "$SRC/modules/mech" "$DST/modules/mech"
find "$DST" -name __pycache__ -type d -prune -exec rm -rf {} +
(cd "$SRC" && git rev-parse HEAD 2>/dev/null || echo unknown) > "$DST/FRAMEWORK_SHA"
echo "framework $(cat "$DST/FRAMEWORK_SHA") -> $DST"
