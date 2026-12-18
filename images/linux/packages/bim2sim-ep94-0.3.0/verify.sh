#!/bin/bash
set -euo pipefail
energyplus --version | grep -F "9.4.0"
test -x /usr/local/EnergyPlus-9-4-0/energyplus
bim2sim-python - <<'PY'
import OCC.Core.BRepPrimAPI
import ifcopenshell, networkx, geomeppy, eppy, shapely, mako, pint
print("bim2sim runtime OK:", ifcopenshell.version, networkx.__version__)
PY
