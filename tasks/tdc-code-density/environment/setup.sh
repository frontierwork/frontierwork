#!/bin/sh
set -eu
id agent >/dev/null 2>&1 || useradd -m -s /bin/bash agent
chmod 755 /root
chown -R agent:agent /root/code/tdc
