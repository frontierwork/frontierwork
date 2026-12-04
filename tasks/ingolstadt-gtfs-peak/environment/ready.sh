#!/bin/bash
set -euo pipefail
id agent >/dev/null
workspace=$(cat /opt/fw-env/workdir)
runuser -u agent -- test -w "$workspace"
runuser -u agent -- test ! -w /usr/bin/python3
runuser -u agent -- test ! -w /opt/sumo-1.19.0/sumo/bin/sumo
sumo --version >/dev/null
