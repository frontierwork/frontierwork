#!/bin/bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  libegl1=1.7.0-1build1 \
  libgl1=1.7.0-1build1 \
  libglx-mesa0=25.2.8-0ubuntu0.24.04.5 \
  libopengl0=1.7.0-1build1 \
  libxi6=2:1.8.1-1build1 \
  libxxf86vm1=1:1.1.4-1build4 \
  libxfixes3=1:6.0.0-2build1 \
  libxrender1=1:0.9.10-1.1build1 \
  libxkbcommon0=1.6.0-1build1 \
  libsm6=2:1.2.3-1build3 \
  libice6=2:1.0.10-1build3 \
  libfontconfig1=2.15.0-1.1ubuntu2 \
  libdbus-1-3=1.14.10-4ubuntu4.1 \
  libx11-6=2:1.8.7-1ubuntu0.1 \
  xz-utils=5.6.1+really5.4.5-1ubuntu0.4 \
  unzip=6.0-28ubuntu4.1
rm -rf /var/lib/apt/lists/*

rm -rf /opt/blender-4.2.5
mkdir -p /opt/blender-4.2.5
tar -xf downloads/blender-4.2.5-linux-x64.tar.xz --strip-components=1 -C /opt/blender-4.2.5
rm -f downloads/blender-4.2.5-linux-x64.tar.xz

mkdir -p /opt/blender-4.2.5/4.2/extensions/system
unzip -q downloads/bonsai_py311-0.8.5-linux-x64.zip -d /opt/blender-4.2.5/4.2/extensions/system
rm -f downloads/bonsai_py311-0.8.5-linux-x64.zip

python3 - <<'PYWHEELS'
from pathlib import Path
import zipfile
site_dir = Path("/opt/blender-4.2.5/4.2/python/lib/python3.11/site-packages")
wheels_dir = Path("/opt/blender-4.2.5/4.2/extensions/system/bonsai/wheels")
for whl in sorted(wheels_dir.glob("*.whl")):
    with zipfile.ZipFile(whl) as zf:
        zf.extractall(site_dir)
PYWHEELS

/opt/blender-4.2.5/blender --background --python-exit-code 1 --python-expr "
import addon_utils, bpy
addon_utils.enable('bl_ext.system.bonsai', default_set=True, persistent=True)
bpy.ops.wm.save_userpref()
"
chmod +x /opt/blender-4.2.5/4.2/python/lib/python3.11/site-packages/pyradiance/bin/* 2>/dev/null || true
chmod -R a+rX,go-w /opt/blender-4.2.5

printf '%s\n' '#!/bin/bash' 'export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"' 'export MESA_GL_VERSION_OVERRIDE="${MESA_GL_VERSION_OVERRIDE:-3.3}"' 'exec /opt/blender-4.2.5/blender "$@"' > /usr/local/bin/blender
chmod 0755 /usr/local/bin/blender

python3 - <<'PYCODE'
from pathlib import Path
import sysconfig, zipfile

purelib = Path(sysconfig.get_path("purelib"))
for wheel in sorted(Path("downloads").glob("*.whl")):
    with zipfile.ZipFile(wheel) as zf:
        zf.extractall(purelib)
    wheel.unlink()
PYCODE
