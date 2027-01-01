#!/bin/bash
set -euo pipefail
export DISPLAY=:1
xdotool getdisplaygeometry >/dev/null
command -v freecad >/dev/null
command -v freecadcmd >/dev/null
workspace=$(cat /opt/fw-env/workdir)
test -w "$workspace"
test -f "$workspace/Models/FreeCAD/Residential_V2.FCStd"
