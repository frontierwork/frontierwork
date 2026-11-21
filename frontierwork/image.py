from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from . import packages, spec, text

FROM_RE = re.compile(r"^ubuntu:([0-9]+\.[0-9]+)@sha256:[0-9a-f]{64}$")
SNAPSHOT_RE = re.compile(r"^ENV\s+APT_SNAPSHOT=[0-9]{8}T[0-9]{6}Z\s*$", re.M)
SNAPSHOT_SOURCE = "snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/"


class ImageError(spec.TaskError):
    pass


def _base(image_dir: Path) -> str:
    path = Path(image_dir) / "Dockerfile"
    if not path.is_file():
        raise ImageError(f"{path}: the image definition is missing")
    return text.read(path)


def release(image_dir: Path = spec.IMAGE_DIR) -> str:
    for keyword, rest in text.instructions(_base(image_dir)):
        found = FROM_RE.match(rest) if keyword == "FROM" else None
        if found:
            return found.group(1)
    raise ImageError(f"{Path(image_dir) / 'Dockerfile'}: no FROM ubuntu:<release>@sha256:<digest> line")


def dockerfile(platform: str | None = None, image_dir: Path = spec.IMAGE_DIR) -> str:
    parts = [_base(image_dir).rstrip("\n") + "\n"]
    for package in packages.library(image_dir):
        if platform and package.platforms and platform not in package.platforms:
            continue
        home = f"{spec.PACKAGE_ROOT}/{package.id}"
        rows = [f"ADD --checksum=sha256:{digest} {url} {home}/downloads/{packages.file_name(url)}"
                for url, digest in package.downloads]
        rows.append(f"COPY packages/{package.id}/ {home}/")
        steps = ["bash -euo pipefail install.sh"]
        steps += [f"command -v {command} >/dev/null" for command in package.provides]
        steps.append("bash -euo pipefail verify.sh")
        rows.append(f"RUN cd {home} && " + " && ".join(steps))
        parts.append("\n".join(rows) + "\n")
    return "\n".join(parts)


def _files(image_dir: Path) -> list:
    return sorted(
        p for p in Path(image_dir).rglob("*")
        if p.is_file() and not any(part in spec.IGNORED_NAMES for part in p.relative_to(image_dir).parts)
    )


def revision(image_dir: Path = spec.IMAGE_DIR) -> str:
    digest = hashlib.sha256(dockerfile(None, image_dir).encode("utf-8"))
    for path in _files(image_dir):
        digest.update(b"\0" + str(path.relative_to(image_dir)).encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def name(image_dir: Path = spec.IMAGE_DIR) -> str:
    return f"{spec.IMAGE_REPO}:{release(image_dir)}-{revision(image_dir)}"


def _docker(arguments: list, stdin: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *arguments], input=stdin, capture_output=True, text=True)
    except FileNotFoundError:
        raise ImageError("docker is not installed on this machine")


def host_platform() -> str:
    done = _docker(["version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"])
    if done.returncode != 0:
        raise ImageError(f"docker is not running: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()


def platform_of(image_name: str) -> str:
    done = _docker(["image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image_name])
    return done.stdout.strip() if done.returncode == 0 else ""


def present(image_name: str) -> bool:
    return _docker(["image", "inspect", image_name]).returncode == 0


def build(platform: str | None = None, image_dir: Path = spec.IMAGE_DIR) -> str:
    image_name = name(image_dir)
    command = ["build", "-q", "-t", image_name]
    if platform:
        command += ["--platform", platform]
    mirror = os.environ.get("FW_APT_MIRROR")
    if mirror:
        command += ["--build-arg", f"APT_MIRROR={mirror}"]
    done = _docker(command + ["-f", "-", str(image_dir)], dockerfile(platform or host_platform(), image_dir))
    if done.returncode != 0:
        raise ImageError(f"docker build of {image_name} failed: {done.stderr.strip()[-3000:]}")
    return image_name


def ensure(image_dir: Path = spec.IMAGE_DIR) -> str:
    image_name = name(image_dir)
    return image_name if present(image_name) else build(None, image_dir)


def lacks(image_name: str, package_ids: list) -> list:
    if not package_ids:
        return []
    done = _docker(["run", "--rm", "--network", "none", image_name, "sh", "-c",
                    f'for p in "$@"; do test -d "{spec.PACKAGE_ROOT}/$p" || echo "$p"; done',
                    "sh", *package_ids])
    if done.returncode != 0:
        raise ImageError(f"cannot look into {image_name}: {done.stderr.strip()[-500:]}")
    return done.stdout.split()


def check(report, image_dir: Path = spec.IMAGE_DIR) -> None:
    path = Path(image_dir) / "Dockerfile"
    source = text.read(path) if path.is_file() else ""
    rows = text.instructions(source)
    froms = [rest for keyword, rest in rows if keyword == "FROM"]
    if len(froms) != 1 or not FROM_RE.match(froms[0]):
        report.add("image-from-digest", path, ", ".join(froms))
    if not SNAPSHOT_RE.search(source) or SNAPSHOT_SOURCE not in source:
        report.add("image-apt-snapshot", path)
    if ("ARG", "APT_MIRROR=") not in rows:
        report.add("image-apt-mirror", path)
    if not rows or rows[-1] != ("WORKDIR", spec.WORKSPACE):
        report.add("image-workdir", path)
    if any(keyword == "ADD" for keyword, _ in rows):
        report.add("image-no-fetch", path, "ADD")
    shell = text.run_text(source)
    for word in text.unpinned_apt(shell):
        report.add("image-apt-pinned", path, word)
    for word in text.unpinned_pip(shell):
        report.add("image-pip-pinned", path, word)
    for word in text.fetches(shell):
        report.add("image-no-fetch", path, word)
    packages.check(report, image_dir)
