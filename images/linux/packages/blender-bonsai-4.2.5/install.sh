#!/bin/bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  libegl1=1.7.0-1build1 \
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
