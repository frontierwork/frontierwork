export DEBIAN_FRONTEND=noninteractive
mkdir -p /tmp/apt-sources
cp /etc/apt/sources.list.d/ubuntu.sources /tmp/apt-sources/
apt-get -o Dir::Etc::sourcelist=- -o Dir::Etc::sourceparts=/tmp/apt-sources update
apt-get -o Dir::Etc::sourcelist=- -o Dir::Etc::sourceparts=/tmp/apt-sources install -y --no-install-recommends ffmpeg=7:6.1.1-3ubuntu5 libchromaprint1=1.5.1-5 libatomic1=14.2.0-4ubuntu2~24.04.1
rm -rf /tmp/apt-sources /var/lib/apt/lists/*
python=/opt/slime-env/bin/python
"$python" -m pip install --no-cache-dir --no-deps --no-build-isolation --require-hashes --disable-pip-version-check -i https://pypi.org/simple -r files/requirements.txt
ln -s /opt/slime-env/bin/playwright /usr/local/bin/slime-playwright
"$python" - <<'PY'
from pathlib import Path
import shutil
import sysconfig
import zipfile

root = Path('/opt/easyocr')
(root / 'model').mkdir(parents=True, exist_ok=True)
(root / 'user_network').mkdir(exist_ok=True)
for name in ('craft_mlt_25k', 'english_g2'):
    with zipfile.ZipFile(f'downloads/{name}.zip') as archive:
        with archive.open(name + '.pth') as source, (root / 'model' / (name + '.pth')).open('wb') as dest:
            shutil.copyfileobj(source, dest)
site = Path(sysconfig.get_paths()['purelib'])
(site / 'slime_easyocr.pth').write_text("import os; os.environ.setdefault('EASYOCR_MODULE_PATH', '/opt/easyocr')\n")
PY
