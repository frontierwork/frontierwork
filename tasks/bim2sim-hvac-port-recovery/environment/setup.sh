#!/bin/bash
set -euo pipefail
workspace=$(cat /opt/fw-env/workdir)
chmod -R u+rwX "$workspace"
/opt/micromamba/envs/bim2sim/bin/pip install --no-deps --no-build-isolation -e "$workspace" -q
ln -sfn /opt/micromamba/envs/bim2sim "$workspace/.venv"
