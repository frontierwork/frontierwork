python3 -I -c 'import tkinter, matplotlib, numpy, PIL, serial; assert tkinter.TkVersion == 8.6; assert matplotlib.__version__ == "3.6.3"; assert numpy.__version__ == "1.26.4"; assert PIL.__version__ == "10.2.0"; assert serial.__version__ == "3.5"'

command -v pyserial-miniterm >/dev/null
