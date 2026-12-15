python3 -m venv /opt/slime-env
/opt/slime-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://pypi.org/simple -r files/requirements.txt
case "$(uname -m)" in
    x86_64)
        /opt/slime-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://download.pytorch.org/whl/cpu torch==2.9.1+cpu torchvision==0.24.1+cpu
        ;;
    *)
        /opt/slime-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://pypi.org/simple torch==2.9.1 torchvision==0.24.1
        ;;
esac
mkdir -p /opt/megatron-lm /opt/models /opt/desk-env /var/log/desk-env
tar -xzf downloads/1dcf0dafa884ad52ffb243625717a3471643e087.tar.gz -C /opt/megatron-lm --strip-components=1
echo /opt/megatron-lm > /opt/slime-env/lib/python3.12/site-packages/megatron-lm.pth
cp -r files/qwen3vl /opt/models/qwen3vl
python3 -m venv /opt/desk-env/venv
/opt/desk-env/venv/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://pypi.org/simple pillow==13.0.0 tokenizers==0.22.2
printf '#!/bin/sh\nexec /opt/slime-env/bin/python "$@"\n' > /usr/local/bin/slime-python
chmod 755 /usr/local/bin/slime-python
chmod -R a+rX /opt/megatron-lm /opt/models
chmod -R go-rwx /opt/desk-env
chmod 700 /var/log/desk-env
