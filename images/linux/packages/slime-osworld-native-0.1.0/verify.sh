slime-playwright --version
ffmpeg -version >/dev/null
OMP_NUM_THREADS=1 slime-python - <<'PY'
import ctypes
import easyocr
import numpy
import torch
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright
from pydrive.drive import GoogleDrive
from fastdtw import fastdtw
from borb.pdf import PDF

if 'qnnpack' in torch.backends.quantized.supported_engines:
    torch.backends.quantized.engine = 'qnnpack'
ctypes.CDLL('libchromaprint.so.1')
with sync_playwright() as browser:
    assert browser.chromium.name == 'chromium'
reader = easyocr.Reader(['en'], gpu=False, download_enabled=False, verbose=False)
image = Image.new('RGB', (320, 90), 'white')
font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 48)
ImageDraw.Draw(image).text((12, 9), 'HELLO', fill='black', font=font)
assert 'HELLO' in reader.readtext(numpy.asarray(image), detail=0)
PY
