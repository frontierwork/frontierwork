#!/bin/bash
set -e
export DISPLAY=:1
if ! xdotool getdisplaygeometry >/dev/null 2>&1; then
    rm -f /tmp/.X1-lock /tmp/.X11-unix/X1
    Xvfb :1 -screen 0 1024x900x24 -nolisten tcp >/dev/null 2>&1 &
    for _ in $(seq 50); do
        if xdotool getdisplaygeometry >/dev/null 2>&1; then
            break
        fi
        sleep 0.2
    done
    xdotool getdisplaygeometry >/dev/null
fi
if [ -x /opt/fw-env/setup.sh ]; then
    /opt/fw-env/setup.sh
fi
(
    while [ "$(cat /proc/1/comm)" = "entrypoint.sh" ]; do
        sleep 0.1
    done
    sleep 1
    ps -eo pid= | tr -d ' ' > /run/fw-baseline
) &
exec "$@"
