#!/bin/bash
set -e
test -f /run/fw-workspace-ready
test -x /opt/slime-env/bin/python
id agent >/dev/null
test -w /root/code/slime
for mode in c lc; do
    runuser -u agent -- /bin/bash "-$mode" '
        set -e
        for command in python python3; do
            "$command" -c "import sys; assert sys.prefix == '\''/opt/slime-env'\'', sys.prefix; import numpy, PIL, requests, torch, ray, scipy, cv2"
        done
        for command in pip pip3; do
            "$command" --version | /usr/bin/grep -F /opt/slime-env/lib/python3.12/site-packages/pip
        done
    '
done
