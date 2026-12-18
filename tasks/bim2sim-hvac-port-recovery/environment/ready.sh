#!/bin/bash
set -euo pipefail
workspace=$(cat /opt/fw-env/workdir)
test -w "$workspace"
command -v bim2sim-python >/dev/null
bim2sim-python -c "import bim2sim, OCC.Core.BRepPrimAPI, ifcopenshell, networkx"
