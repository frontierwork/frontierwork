#!/bin/bash
export DISPLAY=:1
xdotool getdisplaygeometry >/dev/null
command -v mousepad >/dev/null
test -w /root/Documents/runsheet
