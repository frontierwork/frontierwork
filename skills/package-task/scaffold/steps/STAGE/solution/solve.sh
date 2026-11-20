#!/bin/bash
# FrontierWork submission for one stage: delete the paths listed in remove.txt,
# then lay files/ over the working directory. Identical in every step.
set -euo pipefail
here="${FW_SUBMISSION:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
workspace="${FW_WORKSPACE:-/workspace}"
if [ -f "$here/remove.txt" ]; then
  while IFS= read -r rel || [ -n "$rel" ]; do
    [ -z "$rel" ] && continue
    rm -rf -- "$workspace/$rel"
  done < "$here/remove.txt"
fi
if [ -d "$here/files" ]; then
  cp -R "$here/files/." "$workspace/"
fi
