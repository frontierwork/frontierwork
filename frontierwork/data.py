from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from . import spec

MANIFEST = spec.DATA
IGNORE = spec.DATA_IGNORE
STORE_ENV = "FRONTIERWORK_DATA"
FORMAT = 1
CHUNK = 1 << 20
FIXED_PARTS = ("environment/workspace", "solution/files", "tests/data")


def store_root() -> Path:
    value = os.environ.get(STORE_ENV, "")
    return Path(value).expanduser() if value else spec.REPO_ROOT.parent / "FrontierWork-Data"


def stored_path(task_id: str, rel: str) -> Path:
    return store_root() / task_id / rel


def part_names(task_dir: Path) -> list:
    task_dir = Path(task_dir)
    names = [rel for rel in FIXED_PARTS if (task_dir / rel).is_dir()]
    controls = task_dir / "controls"
    if controls.is_dir():
        names += [f"controls/{c.name}/files" for c in sorted(controls.iterdir()) if (c / "files").is_dir()]
    return names


def tree_files(directory: Path) -> list:
    found = []
    for path in Path(directory).rglob("*"):
        rel = path.relative_to(directory)
        if path.is_file() and not any(part in spec.IGNORED_NAMES for part in rel.parts):
            found.append((rel.as_posix(), path))
    return sorted(found)


def tree_hash(directory: Path) -> str:
    digest = hashlib.sha256()
    for rel, path in tree_files(directory):
        mode = b"\0x\0" if path.stat().st_mode & 0o111 else b"\0-\0"
        digest.update(b"\0" + rel.encode("utf-8") + mode)
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                digest.update(chunk)
    return digest.hexdigest()


def part_ok(rel: str) -> bool:
    pieces = rel.split("/")
    return rel in FIXED_PARTS or (len(pieces) == 3 and pieces[0] == "controls" and pieces[2] == "files" and bool(spec.ID_RE.match(pieces[1])))


def manifest(task_dir: Path) -> dict | None:
    path = Path(task_dir) / MANIFEST
    if not path.is_file():
        return None
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        parts = found["parts"]
        valid = found.get("format") == FORMAT and isinstance(parts, dict) and all(
            part_ok(rel) and isinstance(entry, dict) and bool(spec.SHA256_RE.match(str(entry.get("sha256", ""))))
            for rel, entry in parts.items())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise spec.TaskError(f"{Path(task_dir).name}/{MANIFEST} cannot be read")
    if not valid:
        raise spec.TaskError(f"{Path(task_dir).name}/{MANIFEST} is not a data manifest of format {FORMAT}")
    return found


def parts_of(task_dir: Path) -> list:
    recorded = manifest(task_dir)
    return sorted(recorded["parts"]) if recorded else []


def ignore_text(parts) -> str:
    return "".join(f"/{rel}/\n" for rel in sorted(parts))


def absent(task_dir: Path) -> list:
    recorded = manifest(task_dir)
    if recorded is None:
        return []
    return [rel for rel in recorded["parts"] if not (Path(task_dir) / rel).is_dir()]


def describe(task_dir: Path) -> dict:
    task_dir = Path(task_dir)
    parts = {}
    for rel in part_names(task_dir):
        listed = tree_files(task_dir / rel)
        parts[rel] = {
            "sha256": tree_hash(task_dir / rel),
            "files": len(listed),
            "bytes": sum(path.stat().st_size for _, path in listed),
        }
    return parts


def write_manifest(task_dir: Path, parts: dict) -> None:
    task_dir = Path(task_dir)
    body = json.dumps({"format": FORMAT, "parts": parts}, indent=2, sort_keys=True) + "\n"
    (task_dir / MANIFEST).write_text(body, encoding="utf-8")
    (task_dir / IGNORE).write_text(ignore_text(parts), encoding="utf-8")


def _copy(source: Path, target: Path, sha256: str) -> None:
    staging = target.with_name(target.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, staging, ignore=shutil.ignore_patterns(*spec.IGNORED_NAMES))
    if tree_hash(staging) != sha256:
        shutil.rmtree(staging)
        raise spec.TaskError(f"the copy of {source} does not match its sha256")
    if target.exists():
        shutil.rmtree(target)
    staging.replace(target)


def save(task_dir: Path) -> dict:
    task_dir = Path(task_dir)
    missing = absent(task_dir)
    if missing:
        raise spec.TaskError(f"{', '.join(missing)} is not on disk; run restore before save")
    parts = describe(task_dir)
    for rel, entry in parts.items():
        target = stored_path(task_dir.name, rel)
        if not (target.is_dir() and tree_hash(target) == entry["sha256"]):
            _copy(task_dir / rel, target, entry["sha256"])
    write_manifest(task_dir, parts)
    return parts


def restore(task_dir: Path) -> list:
    task_dir = Path(task_dir)
    recorded = manifest(task_dir)
    if recorded is None:
        raise spec.TaskError(f"{task_dir.name} has no {MANIFEST}")
    restored = []
    for rel, entry in sorted(recorded["parts"].items()):
        directory = task_dir / rel
        if directory.is_dir():
            if tree_hash(directory) != entry["sha256"]:
                raise spec.TaskError(f"{rel} exists and differs from {MANIFEST}; remove it first")
            continue
        source = stored_path(task_dir.name, rel)
        if not source.is_dir():
            raise spec.TaskError(f"{source} is missing")
        if tree_hash(source) != entry["sha256"]:
            raise spec.TaskError(f"{source} does not match its sha256")
        _copy(source, directory, entry["sha256"])
        restored.append(rel)
    return restored
