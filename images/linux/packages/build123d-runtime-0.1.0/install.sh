#!/usr/bin/env bash
set -euo pipefail
apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  libgl1=1.7.0-1build1 \
  libgomp1=14.2.0-4ubuntu2~24.04.2 \
  libfreetype6=2.13.2+dfsg-1ubuntu0.2 \
  libfontconfig1=2.15.0-1.1ubuntu2 \
  libx11-6=2:1.8.7-1ubuntu0.1 \
  libexpat1=2.6.1-2ubuntu0.10
rm -rf /var/lib/apt/lists/*
python3 -m venv /opt/build123d-env
timeout 45 /opt/build123d-env/bin/pip install -q --no-cache-dir --disable-pip-version-check --timeout 15 --retries 1 -i https://pypi.org/simple -r files/requirements.txt \
  || /opt/build123d-env/bin/pip install -q --no-cache-dir --disable-pip-version-check --timeout 60 --retries 3 -i https://pypi.tuna.tsinghua.edu.cn/simple -r files/requirements.txt
mkdir -p /usr/local/lib/python3.12/dist-packages
echo /opt/build123d-env/lib/python3.12/site-packages > /usr/local/lib/python3.12/dist-packages/build123d-runtime.pth
printf '#!/bin/sh\nexec /opt/build123d-env/bin/python "$@"\n' > /usr/local/bin/build123d-python
printf '#!/bin/sh\nexec /opt/build123d-env/bin/pytest "$@"\n' > /usr/local/bin/build123d-pytest
chmod 755 /usr/local/bin/build123d-python /usr/local/bin/build123d-pytest
chmod -R a+rX /opt/build123d-env
