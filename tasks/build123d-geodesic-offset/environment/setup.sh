#!/usr/bin/env bash
set -euo pipefail
mkdir -p /opt/build123d-env/lib/python3.12/site-packages
echo "$HOME/code/build123d/src" > /opt/build123d-env/lib/python3.12/site-packages/build123d_workspace.pth
