#!/usr/bin/env bash
set -euo pipefail
test -d "$HOME/code/build123d/src/build123d/topology"
build123d-python -c "import build123d, OCP.BRep, scipy, pytest"
