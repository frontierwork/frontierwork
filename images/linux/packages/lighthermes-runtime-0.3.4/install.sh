python3 -m venv /opt/lighthermes-env
/opt/lighthermes-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -r files/requirements.txt
mkdir -p /usr/local/lib/python3.12/dist-packages
echo /opt/lighthermes-env/lib/python3.12/site-packages > /usr/local/lib/python3.12/dist-packages/lighthermes-env.pth
printf '#!/bin/sh\nexec /opt/lighthermes-env/bin/python "$@"\n' > /usr/local/bin/lighthermes-python
printf '#!/bin/sh\nexec /opt/lighthermes-env/bin/python -m pytest "$@"\n' > /usr/local/bin/pytest
chmod 755 /usr/local/bin/lighthermes-python /usr/local/bin/pytest
chmod -R a+rX /opt/lighthermes-env
