python3 - <<'PYCODE'
from pathlib import Path
import sysconfig
import zipfile

wheel = next(Path("downloads").glob("eclipse_sumo-*.whl"))
root = Path("/opt/sumo-1.19.0")
with zipfile.ZipFile(wheel) as source:
    source.extractall(root)
for binary in (root / "sumo/bin").iterdir():
    if binary.is_file():
        binary.chmod(0o755)
for name in ("sumo", "duarouter", "netconvert"):
    link = Path("/usr/local/bin", name)
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(root / "sumo/bin" / name)
purelib = Path(sysconfig.get_path("purelib"))
for wheel in Path("downloads").glob("*.whl"):
    if not wheel.name.startswith("eclipse_sumo-"):
        with zipfile.ZipFile(wheel) as source:
            source.extractall(purelib)
pth = purelib / "sumo_tools.pth"
pth.write_text("/opt/sumo-1.19.0/sumo/tools\n", encoding="utf-8")
pth.chmod(0o644)
profile = Path("/etc/profile.d/sumo.sh")
profile.write_text("export SUMO_HOME=/opt/sumo-1.19.0/sumo\n", encoding="utf-8")
profile.chmod(0o644)
env_file = Path("/etc/environment")
existing = env_file.read_text(encoding="utf-8") if env_file.is_file() else ""
line = "SUMO_HOME=/opt/sumo-1.19.0/sumo"
if line not in existing.splitlines():
    env_file.write_text(existing.rstrip("\n") + ("\n" if existing.strip() else "") + line + "\n", encoding="utf-8")
env_file.chmod(0o644)
PYCODE
chmod -R a+rX,go-w /opt/sumo-1.19.0
