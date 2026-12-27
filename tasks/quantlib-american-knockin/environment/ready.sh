#!/bin/bash
set -euo pipefail
id agent >/dev/null
workspace=$(cat /opt/fw-env/workdir)
runuser -u agent -- test -w "$workspace"
runuser -u agent -- test ! -w /usr/bin/g++
runuser -u agent -- test ! -w /usr/bin/cmake
runuser -u agent -- test ! -w /usr/bin/ninja
runuser -u agent -- test ! -w /usr/local/bin/quantlib-toolchain
runuser -u agent -- quantlib-toolchain >/dev/null
runuser -u agent -- cmake --version >/dev/null
runuser -u agent -- ninja --version >/dev/null
