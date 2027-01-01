#!/bin/bash
set -euo pipefail
freecadcmd --version | grep -F "1.0.0"
freecadcmd -c "
import FreeCAD, Part, Draft, TechDraw
doc = FreeCAD.newDocument('Smoke')
box = doc.addObject('Part::Box', 'Box')
doc.recompute()
assert box.Shape.isValid() and abs(box.Shape.Volume - 1000.0) < 1e-3
print('FreeCAD headless OK:', FreeCAD.Version()[:3])
"
python3 - <<'PY'
import ifcopenshell, pymupdf, numpy, shapely
assert ifcopenshell.version.startswith("0.8.4")
print("Python verifier stack OK:", ifcopenshell.version, pymupdf.__doc__[:20], numpy.__version__, shapely.__version__)
PY
