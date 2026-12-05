#!/bin/bash
set -euo pipefail
id agent >/dev/null 2>&1 || useradd -m -s /bin/bash agent
for rc in /home/agent/.profile /home/agent/.bashrc; do
  touch "$rc"
  grep -qxF "export SUMO_HOME=/opt/sumo-1.19.0/sumo" "$rc" || printf "\nexport SUMO_HOME=/opt/sumo-1.19.0/sumo\n" >> "$rc"
  chown agent:agent "$rc"
done
chmod 711 /root
workspace=$(cat /opt/fw-env/workdir)
chown -R agent:agent "$workspace"
