#!/bin/bash
set -euo pipefail
g++ --version >/dev/null
cmake --version >/dev/null
ninja --version >/dev/null
ccache --version >/dev/null
test -d /opt/z3-ccache
out=$(z3-toolchain)
[[ "$out" == *"z3-toolchain-0.1.0"* ]]
