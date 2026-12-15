#!/bin/bash
set -e
id agent >/dev/null 2>&1 || useradd -m -s /bin/bash agent
for command in python python3 pip pip3; do
    printf '#!/bin/sh\nexec /opt/slime-env/bin/%s "$@"\n' "$command" > "/usr/local/bin/$command"
    chmod 755 "/usr/local/bin/$command"
done
printf 'export PATH=/opt/slime-env/bin:$PATH\n' > /etc/profile.d/slime-env.sh
chmod 711 /root
chown -R agent:agent /root/code/slime
workspace=$(cat /opt/fw-env/workdir)
chown root:agent "$workspace"
chmod 1775 "$workspace"
chown -R root:root "$workspace/.claude"
chmod -R a-w "$workspace/.claude"
mkdir -p "$workspace/.agents"
if [ ! -e "$workspace/.agents/skills" ] && [ ! -L "$workspace/.agents/skills" ]; then
    ln -s ../.claude/skills "$workspace/.agents/skills"
fi
chown -h root:root "$workspace/.agents" "$workspace/.agents/skills"
chmod a-w "$workspace/.agents"
assets="$workspace/data/cua768/assets"
for path in code/cuagym-screen-20261028 data/cua_native_runtime_cache data/cua_setup_assets_20261026 migrated_from_obs/raw/data/ubuntu_osworld_file_cache; do
    mkdir -p "/user/owner/$(dirname "$path")"
    if [ ! -e "/user/owner/$path" ]; then
        ln -s "$assets/$path" "/user/owner/$path"
    fi
done
python3 - "$workspace/data/cua768/external_assets.json" <<'PYTHON'
import hashlib
import json
import sys
from pathlib import Path

index = json.loads(Path(sys.argv[1]).read_text())
for name, expected in index.items():
    path = Path("/user/owner") / name
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != expected:
            raise ValueError(f"CUA asset checksum mismatch: {path}")
PYTHON
touch /run/fw-workspace-ready
