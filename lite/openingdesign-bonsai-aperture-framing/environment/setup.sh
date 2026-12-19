#!/bin/bash
set -euo pipefail
workspace=$(cat /opt/fw-env/workdir)
chmod -R u+rwX "$workspace"
