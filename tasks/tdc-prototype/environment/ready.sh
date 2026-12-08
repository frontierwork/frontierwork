#!/bin/sh
set -eu
id agent >/dev/null
test -d /root/code/tdc
test -x /usr/bin/iverilog
test -x /usr/bin/vvp
DISPLAY=:1 runuser -u agent -- /usr/bin/python3 -I -c 'import tkinter, matplotlib, numpy, PIL, serial; root = tkinter.Tk(); root.withdraw(); root.update(); root.destroy()'
