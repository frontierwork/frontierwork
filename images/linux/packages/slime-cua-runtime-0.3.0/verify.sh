cd /tmp
slime-python -c "import numpy, torch, ray, transformers, sglang, megatron.core, backoff, tenacity, pyregister; assert float(numpy.remainder(2.0, 2.0)) == 0.0"
/opt/slime-env/bin/ray --version | grep -q "2.60.0"
/opt/desk-env/venv/bin/python -I -c "import PIL; from tokenizers import Tokenizer; Tokenizer.from_file('/opt/models/qwen3vl/tokenizer.json')"
for path in /opt/frontierwork/packages/slime-cua-runtime-0.3.0/files/desk-env /opt/desk-env/services.py /opt/desk-env/deskkit.py /opt/desk-env/runtime.json; do
    test ! -e "$path"
done
