#!/bin/bash
set -euo pipefail
g++ --version >/dev/null
autoconf --version >/dev/null
flex --version >/dev/null
bison --version >/dev/null
help2man --version >/dev/null
ccache --version >/dev/null
iverilog -V >/dev/null
python3 -c "import distro"
test -d /opt/verilator-ccache
out=$(verilator-toolchain)
[[ "$out" == *"verilator-toolchain-0.1.0"* ]]
