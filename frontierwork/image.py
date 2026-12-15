from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from . import packages, spec, text

FROM_RE = re.compile(r"^ubuntu:([0-9]+\.[0-9]+)@sha256:[0-9a-f]{64}$")
SNAPSHOT_SOURCE = "snapshot.ubuntu.com/ubuntu/${APT_SNAPSHOT}/"
BASE_REPO = "ghcr.io/frontierwork/linux-base"
BASE_IMAGE_ENV = "FW_BASE_IMAGE"
NO_BASE_CACHE_ENV = "FW_NO_BASE_CACHE"
APT_MIRROR_ENV = "FW_APT_MIRROR"
APT_SNAPSHOT_ENV = "FW_APT_SNAPSHOT"
LEGACY_IMAGES = frozenset({
    "localhost/frontierwork/linux:24.04-4ef59e492bf3",
    "localhost/frontierwork/linux:24.04-9674ae663367",
    "localhost/frontierwork/linux:24.04-e9ae7ce5ca62",
    "localhost/frontierwork/linux:24.04-047c65dc806e",
    "localhost/frontierwork/linux:24.04-35a72318a370",
})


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


def _selected_packages(package_ids, image_dir: Path) -> list:
    all_pkgs = packages.library(image_dir)
    if package_ids is None:
        return all_pkgs
    wanted = set(package_ids)
    return [pkg for pkg in all_pkgs if pkg.id in wanted]


def base_revision(image_dir: Path = spec.IMAGE_DIR) -> str:
    return hashlib.sha256(_base(image_dir).encode("utf-8")).hexdigest()[:12]


def base_name(image_dir: Path = spec.IMAGE_DIR) -> str:
    return f"{BASE_REPO}:{release(image_dir)}-{base_revision(image_dir)}"


def dockerfile(
    platform: str | None = None,
    image_dir: Path = spec.IMAGE_DIR,
    package_ids=None,
    base_image: str | None = None,
) -> str:
    header = f"FROM {base_image}\nWORKDIR {spec.HOME}\n" if base_image else _base(image_dir).rstrip("\n") + "\n"
    parts = [header]
    for package in _selected_packages(package_ids, image_dir):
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


def _files(image_dir: Path, package_ids=None) -> list:
    root = Path(image_dir)
    if root.is_symlink():
        raise ImageError(f"{root}: symlinks are not allowed in image directory")
    if package_ids is None:
        found = []
        for p in sorted(root.rglob("*")):
            if any(part in spec.IGNORED_NAMES for part in p.relative_to(root).parts):
                continue
            if p.is_symlink():
                raise ImageError(f"{p}: symlinks are not allowed in image directory")
            if p.is_file():
                found.append(p)
        return found
    wanted = set(package_ids)
    found = []
    base_file = root / "Dockerfile"
    if base_file.is_symlink():
        raise ImageError(f"{base_file}: symlinks are not allowed in image directory")
    if base_file.is_file():
        found.append(base_file)
    packages_dir = root / "packages"
    if packages_dir.is_symlink():
        raise ImageError(f"{packages_dir}: symlinks are not allowed in image directory")
    for pkg_id in sorted(wanted):
        pkg_dir = packages_dir / pkg_id
        if pkg_dir.is_symlink():
            raise ImageError(f"{pkg_dir}: symlinks are not allowed in image directory")
        if pkg_dir.is_dir():
            for p in sorted(pkg_dir.rglob("*")):
                if any(part in spec.IGNORED_NAMES for part in p.relative_to(root).parts):
                    continue
                if p.is_symlink():
                    raise ImageError(f"{p}: symlinks are not allowed in image directory")
                if p.is_file():
                    found.append(p)
    return sorted(found)


def revision(image_dir: Path = spec.IMAGE_DIR, package_ids=None) -> str:
    digest = hashlib.sha256(dockerfile(None, image_dir, package_ids).encode("utf-8"))
    for path in _files(image_dir, package_ids):
        digest.update(b"\0" + str(path.relative_to(image_dir)).encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def name(image_dir: Path = spec.IMAGE_DIR, package_ids=None) -> str:
    return f"{spec.IMAGE_REPO}:{release(image_dir)}-{revision(image_dir, package_ids)}"


def image_dir_for_task(task_dir: Path) -> Path:
    repo_root = Path(task_dir).resolve().parent.parent
    images_root = repo_root / "images"
    candidate = images_root / "linux"
    dockerfile_path = candidate / "Dockerfile"
    if (
        images_root.is_dir()
        and not images_root.is_symlink()
        and candidate.is_dir()
        and not candidate.is_symlink()
        and dockerfile_path.is_file()
        and not dockerfile_path.is_symlink()
    ):
        return candidate
    return spec.IMAGE_DIR


def for_task(task_dir: Path, image_dir: Path | None = None) -> str:
    target_dir = Path(image_dir) if image_dir is not None else image_dir_for_task(task_dir)
    return name(target_dir, spec.load_task(task_dir).packages)


def dockerfile_image(task_dir: Path) -> str:
    path = Path(task_dir) / "environment" / "Dockerfile"
    if not path.is_file():
        return ""
    for keyword, rest in text.instructions(text.read(path)):
        if keyword == "FROM":
            return rest.split()[0] if rest else ""
    return ""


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


def _build_args() -> list:
    args = []
    mirror = os.environ.get(APT_MIRROR_ENV)
    if mirror:
        args += ["--build-arg", f"APT_MIRROR={mirror}"]
    snapshot = os.environ.get(APT_SNAPSHOT_ENV)
    if snapshot:
        args += ["--build-arg", f"APT_SNAPSHOT={snapshot}"]
    return args


def resolve_base(platform: str | None = None, image_dir: Path = spec.IMAGE_DIR) -> str | None:
    override = (os.environ.get(BASE_IMAGE_ENV) or "").strip()
    if override:
        return override
    if os.environ.get(NO_BASE_CACHE_ENV):
        return None
    ref = base_name(image_dir)
    wanted_platform = platform or host_platform()
    if present(ref) and platform_of(ref) == wanted_platform:
        return ref
    pull_cmd = ["pull"]
    if platform:
        pull_cmd += ["--platform", platform]
    pull_cmd.append(ref)
    if _docker(pull_cmd).returncode == 0 and platform_of(ref) == wanted_platform:
        return ref
    return None


def build_base(platform: str | None = None, image_dir: Path = spec.IMAGE_DIR, tag: str | None = None) -> str:
    image_name = tag or base_name(image_dir)
    command = ["build", "-q", "-t", image_name]
    if platform:
        command += ["--platform", platform]
    command += _build_args()
    done = _docker(command + ["-f", "-", str(image_dir)], _base(image_dir))
    if done.returncode != 0:
        raise ImageError(f"docker build of {image_name} failed: {done.stderr.strip()[-3000:]}")
    return image_name


def build(platform: str | None = None, image_dir: Path = spec.IMAGE_DIR, package_ids=None) -> str:
    image_name = name(image_dir, package_ids)
    base_ref = resolve_base(platform, image_dir)
    command = ["build", "-q", "-t", image_name]
    if platform:
        command += ["--platform", platform]
    if base_ref is None:
        command += _build_args()
    body = dockerfile(platform or host_platform(), image_dir, package_ids, base_image=base_ref)
    done = _docker(command + ["-f", "-", str(image_dir)], body)
    if done.returncode != 0:
        raise ImageError(f"docker build of {image_name} failed: {done.stderr.strip()[-3000:]}")
    return image_name


def ensure(image_dir: Path = spec.IMAGE_DIR, package_ids=None) -> str:
    image_name = name(image_dir, package_ids)
    return image_name if present(image_name) else build(None, image_dir, package_ids)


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
    if ("ARG", "APT_SNAPSHOT=") not in rows or SNAPSHOT_SOURCE not in source:
        report.add("image-apt-snapshot", path)
    if ("ARG", "APT_MIRROR=") not in rows:
        report.add("image-apt-mirror", path)
    if not rows or rows[-1] != ("WORKDIR", spec.HOME):
        report.add("image-workdir", path)
    if any(keyword == "ADD" for keyword, _ in rows):
        report.add("image-no-fetch", path, "ADD")
    shell = text.run_text(source)
    for word in text.unpinned_pip(shell):
        report.add("image-pip-pinned", path, word)
    for word in text.fetches(shell):
        report.add("image-no-fetch", path, word)
    packages.check(report, image_dir)
