python3 - <<'PYCODE'
from pathlib import Path
import zipfile
import sysconfig
wheel = next(Path('downloads').glob('eclipse_sumo-*.whl'))
root = Path('/opt/sumo-1.19.0')
with zipfile.ZipFile(wheel) as source:
    source.extractall(root)
for binary in (root / 'sumo/bin').iterdir():
    if binary.is_file():
        binary.chmod(0o755)
for name in ('sumo', 'duarouter', 'netconvert'):
    Path('/usr/local/bin', name).symlink_to(root / 'sumo/bin' / name)
for wheel in Path('downloads').glob('*.whl'):
    if not wheel.name.startswith('eclipse_sumo-'):
        with zipfile.ZipFile(wheel) as source:
            source.extractall(sysconfig.get_path('purelib'))
PYCODE
