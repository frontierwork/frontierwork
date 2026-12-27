#!/bin/bash
set -e
test -f /run/workspace-ready
test -x /opt/biotite-env/bin/python
id agent >/dev/null
runuser -u agent -- /bin/bash -c 'w=$(cat /opt/fw-env/workdir); test -w "$w" && test -f "$w/src/biotite/structure/info/components.bcif" && python -c "import biotite.structure as s; import biotite.rust.structure"'
