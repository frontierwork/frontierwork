#!/bin/bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  libegl1=1.7.0-1build1 \
  libglu1-mesa=9.0.2-1.1build1 \
  libxkbcommon-x11-0=1.6.0-1build1 \
  libxcb-cursor0=0.1.4-1build1 \
  libxcb-icccm4=0.4.1-1.1build3 \
  libxcb-image0=0.4.0-2build1 \
  libxcb-keysyms1=0.4.0-1build4 \
  libxcb-render-util0=0.3.9-1build4 \
  libxcb-xinerama0=1.15-1ubuntu2 \
  libxcb-xkb1=1.15-1ubuntu2
rm -rf /var/lib/apt/lists/*

APPIMAGE="$(pwd)/downloads/FreeCAD_1.0.0-conda-Linux-x86_64-py311.AppImage"
chmod +x "$APPIMAGE"
rm -rf /opt/freecad-1.0.0
mkdir -p /opt/freecad-1.0.0
(
  cd /opt/freecad-1.0.0
  "$APPIMAGE" --appimage-extract >/dev/null
  mv squashfs-root app
)
rm -f "$APPIMAGE"
chmod -R a+rX,go-w /opt/freecad-1.0.0

printf '%s\n' '#!/bin/bash' 'export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"' 'export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"' 'export MESA_GL_VERSION_OVERRIDE="${MESA_GL_VERSION_OVERRIDE:-3.3}"' 'exec /opt/freecad-1.0.0/app/AppRun "$@"' > /usr/local/bin/freecad
printf '%s\n' '#!/bin/bash' 'export QT_QPA_PLATFORM=offscreen' 'exec /opt/freecad-1.0.0/app/usr/bin/freecadcmd "$@"' > /usr/local/bin/freecadcmd
chmod 0755 /usr/local/bin/freecad /usr/local/bin/freecadcmd

python3 - <<'PYCODE'
from pathlib import Path
import sysconfig, zipfile

purelib = Path(sysconfig.get_path("purelib"))
for wheel in sorted(Path("downloads").glob("*.whl")):
    with zipfile.ZipFile(wheel) as zf:
        zf.extractall(purelib)
    wheel.unlink()
PYCODE
