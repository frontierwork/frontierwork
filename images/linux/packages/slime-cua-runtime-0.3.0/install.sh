python3 -m venv /opt/slime-env
/opt/slime-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://mirrors.ustc.edu.cn/pypi/simple -r files/requirements.txt
mkdir -p /opt/megatron-lm /opt/models /opt/desk-env /var/log/desk-env
tar -xzf downloads/1dcf0dafa884ad52ffb243625717a3471643e087.tar.gz -C /opt/megatron-lm --strip-components=1
echo /opt/megatron-lm > /opt/slime-env/lib/python3.12/site-packages/megatron-lm.pth
cp -r files/qwen3vl /opt/models/qwen3vl
python3 -m venv /opt/desk-env/venv
/opt/desk-env/venv/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://mirrors.ustc.edu.cn/pypi/simple pillow==13.0.0 tokenizers==0.22.2
printf '#!/bin/sh\nexec /opt/slime-env/bin/python "$@"\n' > /usr/local/bin/slime-python
chmod 755 /usr/local/bin/slime-python
chmod -R a+rX /opt/megatron-lm /opt/models
chmod -R go-rwx /opt/desk-env
chmod 700 /var/log/desk-env
