from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import spec, text


@dataclass(frozen=True)
class Package:
    id: str
    path: Path
    description: str
    platforms: tuple
    provides: tuple
    downloads: tuple


def _strings(value) -> tuple:
    return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()


def load(path: Path) -> Package:
    pkg_dir = Path(path)
    manifest = pkg_dir / "package.toml"
    if pkg_dir.is_symlink() or manifest.is_symlink():
        raise spec.TaskError(f"{pkg_dir}: symlinks are not allowed in package definitions")
    data = spec.read_toml(manifest)
    rows = data.get("download")
    downloads = tuple(
        (str(row.get("url", "")), str(row.get("sha256", "")))
        for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)
    )
    return Package(
        id=Path(path).name,
        path=Path(path),
        description=str(data.get("description", "")),
        platforms=_strings(data.get("platforms")),
        provides=_strings(data.get("provides")),
        downloads=downloads,
    )


def directories(image_dir: Path = spec.IMAGE_DIR) -> list:
    root = Path(image_dir) / "packages"
    if root.is_symlink():
        raise spec.TaskError(f"{root}: symlinks are not allowed in package definitions")
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.name not in spec.IGNORED_NAMES)


def library(image_dir: Path = spec.IMAGE_DIR) -> list:
    return [load(p) for p in directories(image_dir) if p.is_dir()]


def ids(image_dir: Path = spec.IMAGE_DIR) -> list:
    return [p.name for p in directories(image_dir) if p.is_dir() and not p.is_symlink()]


def file_name(url: str) -> str:
    return url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def check_script(report, path: Path) -> None:
    source = text.read(path)
    for word in text.unpinned_apt(source):
        report.add("image-apt-pinned", path, word)
    for word in text.unpinned_pip(source):
        report.add("image-pip-pinned", path, word)
    for word in text.fetches(source):
        report.add("image-no-fetch", path, word)


def _check_manifest(report, manifest: Path) -> tuple:
    try:
        data = spec.read_toml(manifest)
    except spec.TaskError as exc:
        report.add("package-manifest", manifest, str(exc))
        return ()
    if not isinstance(data.get("description"), str) or not data["description"].strip():
        report.add("package-manifest", manifest, "description is empty")
    platforms = data.get("platforms")
    if not isinstance(platforms, list) or not platforms or any(p not in spec.PLATFORMS for p in platforms):
        report.add("package-manifest", manifest, f"platforms is {platforms!r}")
    provides = data.get("provides")
    if not isinstance(provides, list) or not provides \
            or any(not isinstance(c, str) or not spec.COMMAND_RE.match(c) for c in provides):
        report.add("package-manifest", manifest, f"provides is {provides!r}")
        provides = []
    rows = data.get("download", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        report.add("package-download", manifest, "download is written [[download]]")
        rows = []
    names = []
    for row in rows:
        url, digest = row.get("url"), row.get("sha256")
        if not isinstance(url, str) or not url.startswith("https://") or not file_name(url):
            report.add("package-download", manifest, f"url is {url!r}")
            continue
        if not isinstance(digest, str) or not spec.SHA256_RE.match(digest):
            report.add("package-download", manifest, f"sha256 of {file_name(url)} is {digest!r}")
        if file_name(url) in names:
            report.add("package-download", manifest, f"{file_name(url)} is downloaded twice")
        names.append(file_name(url))
    return tuple(provides)


def check(report, image_dir: Path = spec.IMAGE_DIR) -> None:
    provided = {}
    for path in directories(image_dir):
        if not path.is_dir() or not spec.PACKAGE_RE.match(path.name):
            report.add("package-name", path)
        if not path.is_dir():
            continue
        for child in sorted(path.iterdir()):
            if child.name not in spec.PACKAGE_ENTRIES and child.name not in spec.IGNORED_NAMES:
                report.add("package-entries", child)
        for command in _check_manifest(report, path / "package.toml"):
            if command in provided:
                report.add("package-provides-unique", path / "package.toml",
                           f"{command} is also provided by {provided[command]}")
            provided.setdefault(command, path.name)
        for name in ("install.sh", "verify.sh"):
            script = path / name
            if not script.is_file() or not text.read(script).strip():
                report.add("package-install", script)
            else:
                check_script(report, script)
