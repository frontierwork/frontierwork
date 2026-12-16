python3 - <<'PYCODE'
import platform
import sysconfig
import zipfile
from pathlib import Path

machine = platform.machine()
arch_tag = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}[machine]
purelib = Path(sysconfig.get_path("purelib"))
purelib.mkdir(parents=True, exist_ok=True)
installed = []
for wheel in sorted(Path("downloads").glob("*.whl")):
    name = wheel.name
    if "none-any.whl" in name or arch_tag in name:
        with zipfile.ZipFile(wheel) as source:
            source.extractall(purelib)
        installed.append(name)
if not any(n.startswith("numpy-2.2.6-") for n in installed):
    raise SystemExit(f"missing numpy wheel for {arch_tag}")
if not any(n.startswith("matplotlib-3.10.1-") for n in installed):
    raise SystemExit(f"missing matplotlib wheel for {arch_tag}")
prefix = chr(35) + "!/usr/bin/python3\nimport sys\n"
wrappers = {
    "f2py": prefix + "from numpy.f2py.f2py2e import main\nif __name__ == '__main__':\n    sys.exit(main())\n",
    "numpy-config": prefix + "from numpy._configtool import main\nif __name__ == '__main__':\n    sys.exit(main())\n",
}
for cmd, body in wrappers.items():
    target = Path("/usr/local/bin", cmd)
    target.write_text(body, encoding="utf-8")
    target.chmod(0o755)
PYCODE
chmod -R a+rX,go-w /usr/local/lib/python3.12/dist-packages /usr/local/bin/f2py /usr/local/bin/numpy-config
