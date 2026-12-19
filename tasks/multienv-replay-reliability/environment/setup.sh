#!/bin/sh
set -eu
site=$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
printf '%s\n' "$(cat /opt/fw-env/workdir)/third_party/slime/external/pkgs" > "$site/eval_agentplat.pth"
