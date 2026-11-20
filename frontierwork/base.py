"""Build the FrontierWork base images defined in ``bases/``."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from . import spec


class BaseError(Exception):
    """A base image could not be built."""


def referenced(dockerfile: Path) -> list:
    """Names of the FrontierWork bases a Dockerfile starts from."""
    text = dockerfile.read_text(encoding="utf-8", errors="replace")
    images = re.findall(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", text, re.M | re.I)
    return [name for name in spec.BASES if spec.base_image(name) in images]


def present(name: str) -> bool:
    done = subprocess.run(["docker", "image", "inspect", spec.base_image(name)],
                          capture_output=True, text=True)
    return done.returncode == 0


def build(name: str, platform: str | None = None) -> str:
    directory, target = spec.BASES[name]
    command = ["docker", "build", "-q", "--target", target, "-t", spec.base_image(name)]
    if platform:
        command += ["--platform", platform]
    done = subprocess.run(command + [str(spec.BASE_DIR / directory)], capture_output=True, text=True)
    if done.returncode != 0:
        raise BaseError(f"docker build of {spec.base_image(name)} failed: "
                        f"{done.stderr.strip()[-2000:]}")
    return spec.base_image(name)


def ensure(dockerfile: Path) -> list:
    """Build the bases a Dockerfile starts from that this machine does not hold yet."""
    return [build(name) for name in referenced(dockerfile) if not present(name)]
