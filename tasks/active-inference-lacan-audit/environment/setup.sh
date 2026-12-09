#!/bin/bash
set -euo pipefail
id agent >/dev/null 2>&1 || useradd -m -s /bin/bash agent
chmod 711 /root
workspace=$(cat /opt/fw-env/workdir)
chown -R agent:agent "$workspace"
