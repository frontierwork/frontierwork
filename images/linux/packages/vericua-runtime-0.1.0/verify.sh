python3 - <<'PY'
from importlib.metadata import version

import backoff
import dashscope
from google.api_core.exceptions import BadRequest
from loguru import logger
from pyregister import Registrable
import requests
import httpx
import openai
import PIL
import pydantic
import pytest
import tenacity
import yaml

assert version("pyregister") == "0.0.5"
assert version("dashscope") == "1.25.2"
assert version("google-api-core") == "2.28.1"
assert openai.__version__ == "2.48.0"
assert httpx.__version__ == "0.28.1"
assert pydantic.__version__ == "2.13.4"
assert version("tenacity") == "9.2.1"
assert pytest.__version__ == "9.2.0"
assert PIL.__version__ == "13.0.0"
assert yaml.safe_load("ok: true") == {"ok": True}
PY
