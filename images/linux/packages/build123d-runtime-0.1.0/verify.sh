#!/usr/bin/env bash
set -euo pipefail
build123d-python -c "import OCP.BRep, OCP.BRepOffsetAPI, numpy, scipy, ezdxf, svgpathtools, ocpsvg, ocp_gordon, trianglesolver, anytree, webcolors, pytest; print('OCP OK', numpy.__version__, scipy.__version__)"
python3 -c "import OCP.BRep, numpy, scipy, pytest"
