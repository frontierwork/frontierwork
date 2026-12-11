#!/bin/bash
set -euo pipefail
blender --version | grep -F "Blender 4.2.5"
blender --background --python-exit-code 1 --python-expr "
import addon_utils, bpy
addon_utils.enable('bl_ext.system.bonsai', default_set=False)
import ifcopenshell, bonsai
assert hasattr(bpy.ops, 'bim')
print('Blender Bonsai OK:', ifcopenshell.version, bonsai.__file__)
"
python3 - <<'PY'
import ifcopenshell, ifcopenshell.util.element, numpy, lxml, shapely
assert ifcopenshell.version.startswith("0.8.4")
print("Python verifier stack OK:", ifcopenshell.version, numpy.__version__, lxml.__version__, shapely.__version__)
PY
