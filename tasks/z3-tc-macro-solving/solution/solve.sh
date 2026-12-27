#!/bin/bash
set -euo pipefail
here="${FW_SUBMISSION:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
workspace="${FW_WORKSPACE:-$(cat /opt/fw-env/workdir)}"
if [ -f "$here/remove.txt" ]; then
  while IFS= read -r rel || [ -n "$rel" ]; do
    [ -z "$rel" ] && continue
    rm -rf -- "$workspace/$rel"
  done < "$here/remove.txt"
fi
if [ -d "$here/files" ]; then
  cp -R "$here/files/." "$workspace/"
fi
