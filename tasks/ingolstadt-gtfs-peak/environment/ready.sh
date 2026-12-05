#!/bin/bash
set -euo pipefail
id agent >/dev/null
workspace=$(cat /opt/fw-env/workdir)
runuser -u agent -- test -w "$workspace"
runuser -u agent -- test ! -w /usr/bin/python3
runuser -u agent -- test ! -w /opt/sumo-1.19.0/sumo/bin/sumo
runuser -u agent -- test ! -w /opt/sumo-1.19.0/sumo/tools/traci/__init__.py
runuser -u agent -- test ! -w /usr/local/lib/python3.12/dist-packages
runuser -u agent -- python3 -c "import pyproj, rtree, sumolib, traci"
runuser -u agent -- bash -lc "test \"\${SUMO_HOME:-}\" = \"/opt/sumo-1.19.0/sumo\""
sumo --version >/dev/null
