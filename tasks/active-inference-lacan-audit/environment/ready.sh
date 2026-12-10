#!/bin/bash
set -euo pipefail
id agent >/dev/null
workspace=$(cat /opt/fw-env/workdir)
runuser -u agent -- test -w "$workspace"
runuser -u agent -- test ! -w /usr/bin/python3
runuser -u agent -- test ! -w /usr/local/lib/python3.12/dist-packages
runuser -u agent -- test ! -w /usr/local/bin/f2py
runuser -u agent -- test ! -w /usr/local/bin/numpy-config
runuser -u agent -- python3 -c "import matplotlib, numpy as np; assert np.__version__ == '2.2.6'"
