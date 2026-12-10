#!/bin/bash
set -e
id agent >/dev/null 2>&1 || useradd -m -s /bin/bash agent
ln -sf /usr/local/bin/lighthermes-python /usr/local/bin/python
chmod 711 /root
chmod 755 /root/code
workspace=$(cat /opt/fw-env/workdir)
chown -R agent:agent "$workspace"
touch /run/workspace-ready
