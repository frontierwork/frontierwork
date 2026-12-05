#!/bin/bash
set -e
test -f /run/workspace-ready
test -x /opt/lighthermes-env/bin/python
id agent >/dev/null
runuser -u agent -- /bin/bash -c 'test -w "$(cat /opt/fw-env/workdir)" && python -c "import openai, anthropic, yaml, pytest, sqlite3"'
