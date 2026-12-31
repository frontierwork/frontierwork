python3 - <<'PYCODE'
from pathlib import Path
import platform
import sysconfig
import zipfile

arch = platform.machine().lower()
wanted_arch = "x86_64" if arch in ("x86_64", "amd64") else "aarch64"
purelib = Path(sysconfig.get_path("purelib"))
for wheel in sorted(Path("downloads").glob("*.whl")):
    name = wheel.name
    if "none-any.whl" not in name and wanted_arch not in name:
        continue
    with zipfile.ZipFile(wheel) as source:
        source.extractall(purelib)
pytest_bin = Path("/usr/local/bin/pytest")
pytest_bin.write_text("#!/usr/bin/env python3\nimport sys\nfrom pytest import console_main\nsys.exit(console_main())\n", encoding="utf-8")
pytest_bin.chmod(0o755)
vericua_bin = Path("/usr/local/bin/vericua-python")
vericua_bin.write_text("#!/bin/sh\nexec python3 \"$@\"\n", encoding="utf-8")
vericua_bin.chmod(0o755)
PYCODE
