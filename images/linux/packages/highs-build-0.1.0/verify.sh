#!/usr/bin/env bash
set -euo pipefail

highs-toolchain
tmp="$(mktemp -d)"
trap "rm -rf \"$tmp\"" EXIT
python3 -c "from pathlib import Path; Path(\"$tmp/check.cpp\").write_text(\"#include <zlib.h>\n#include <iostream>\nint main(){std::cout<<zlibVersion()<<\\\"\\\\n\\\";return 0;}\n\")"
g++ -std=c++17 "$tmp/check.cpp" -lz -o "$tmp/check"
"$tmp/check" >/dev/null
