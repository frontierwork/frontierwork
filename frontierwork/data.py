from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

from . import spec

MANIFEST = spec.DATA
IGNORE = spec.DATA_IGNORE
STORE_ENV = "FRONTIERWORK_DATA"
REPO_ENV = "FW_HF_REPO"
DEFAULT_REPO = "frontierwork/frontierwork-data"
HF_ENDPOINT = "https://huggingface.co"
CACHE = Path("cache") / "data"
FORMAT = 1
CHUNK = 1 << 20
TIMEOUT = 60
RUNTIME_PARTS = ("environment/workspace", "tests/data")
FIXED_PARTS = ("environment/workspace", "solution/files", "tests/data")
RUNTIME_ARCHIVE = "runtime.tar.zst"
ADMIT_ARCHIVE = "admit.tar.zst"
ARCHIVE_MANIFEST = "manifest.json"


class _AuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            old_host = urllib.parse.urlsplit(req.full_url).netloc
            new_host = urllib.parse.urlsplit(newurl).netloc
            if old_host != new_host:
                redirected.remove_header("Authorization")
        return redirected


def store_root(root: Path = spec.REPO_ROOT) -> Path:
    value = os.environ.get(STORE_ENV, "")
    return Path(value).expanduser() if value else Path(root) / CACHE


def cache_dir_for(task_id: str, root: Path = spec.REPO_ROOT) -> Path:
    return store_root(root) / task_id


def default_repo() -> str:
    return os.environ.get(REPO_ENV, "").strip() or DEFAULT_REPO


def part_names(task_dir: Path) -> list:
    task_dir = Path(task_dir)
    names = [rel for rel in FIXED_PARTS if (task_dir / rel).is_dir()]
    controls = task_dir / "controls"
    if controls.is_dir():
        names += [f"controls/{c.name}/files" for c in sorted(controls.iterdir()) if (c / "files").is_dir()]
    return names


def split_parts(parts: dict) -> tuple[list[str], list[str]]:
    runtime = [rel for rel in sorted(parts) if rel in RUNTIME_PARTS]
    admit = [rel for rel in sorted(parts) if rel not in RUNTIME_PARTS]
    return runtime, admit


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


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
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
    task_dir = Path(task_dir)
    recorded = manifest(task_dir)
    if recorded is None:
        return []
    missing = []
    for rel in recorded["parts"]:
        pieces = rel.split("/")
        if len(pieces) == 3 and pieces[0] == "controls" and not (task_dir / "controls" / pieces[1]).is_dir():
            continue
        if not (task_dir / rel).is_dir():
            missing.append(rel)
    return missing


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
    body = json.dumps({"format": FORMAT, "canary": spec.CANARY_STRING, "parts": parts}, indent=2, sort_keys=True) + "\n"
    (task_dir / MANIFEST).write_text(body, encoding="utf-8")
    (task_dir / IGNORE).write_text(ignore_text(parts), encoding="utf-8")


def _zstd() -> str:
    found = shutil.which("zstd")
    if not found:
        raise spec.TaskError("zstd is not installed on PATH")
    return found


def write_archive(archive_path: Path, part_sources: list[tuple[str, Path]]) -> tuple[str, int, int]:
    zstd = _zstd()
    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = archive_path.with_name(archive_path.name + ".partial")
    tmp_path.unlink(missing_ok=True)
    file_count = 0
    proc = subprocess.Popen([zstd, "-T0", "-3", "-q", "-o", str(tmp_path)], stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        with tarfile.open(fileobj=proc.stdin, mode="w|") as tar:
            for rel, src_dir in part_sources:
                for rel_file, full_path in tree_files(src_dir):
                    if ".git" in Path(rel_file).parts:
                        raise spec.TaskError(f"refusing to pack .git entry inside {rel}: {rel_file}")
                    st = full_path.stat()
                    info = tarfile.TarInfo(name=f"{rel}/{rel_file}")
                    info.size = st.st_size
                    info.mode = 0o755 if (st.st_mode & 0o111) else 0o644
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    with full_path.open("rb") as handle:
                        tar.addfile(info, handle)
                    file_count += 1
        proc.stdin.close()
        rc = proc.wait()
        if rc != 0:
            raise spec.TaskError(f"zstd exited with status {rc}")
    except BaseException:
        try:
            proc.kill()
        except OSError:
            pass
        tmp_path.unlink(missing_ok=True)
        raise
    tmp_path.replace(archive_path)
    return file_sha256(archive_path), archive_path.stat().st_size, file_count


def extract_archive(archive_path: Path, dest_dir: Path) -> None:
    zstd = _zstd()
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    proc = subprocess.Popen([zstd, "-dc", str(archive_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for member in tar:
                if member.issym() or member.islnk() or not member.isfile():
                    raise spec.TaskError(f"unexpected non-regular entry in archive: {member.name}")
                target = (dest_resolved / member.name).resolve()
                if dest_resolved not in target.parents:
                    raise spec.TaskError(f"path traversal detected in archive entry: {member.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tar.extractfile(member)
                if extracted is None:
                    raise spec.TaskError(f"failed to extract {member.name}")
                with target.open("wb") as out:
                    shutil.copyfileobj(extracted, out, length=CHUNK)
                os.chmod(target, 0o755 if (member.mode & 0o111) else 0o644)
        proc.stdout.close()
        stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        rc = proc.wait()
        if rc != 0:
            raise spec.TaskError(f"zstd decompress failed (exit {rc}): {stderr.strip()}")
    except (tarfile.TarError, OSError) as exc:
        try:
            proc.kill()
        except OSError:
            pass
        raise spec.TaskError(f"cannot extract {archive_path}: {exc}")
    except BaseException:
        try:
            proc.kill()
        except OSError:
            pass
        raise


def pack(task_dir: Path, out_dir: Path, parts: dict | None = None) -> dict:
    task_dir = Path(task_dir)
    if parts is None:
        recorded = manifest(task_dir)
        if recorded is None:
            raise spec.TaskError(f"{task_dir.name} has no {MANIFEST}; run save first")
        parts = recorded["parts"]
    runtime_keys, admit_keys = split_parts(parts)
    task_out = Path(out_dir) / task_dir.name
    task_out.mkdir(parents=True, exist_ok=True)
    archives = {}
    for archive_name, keys in ((RUNTIME_ARCHIVE, runtime_keys), (ADMIT_ARCHIVE, admit_keys)):
        archive_path = task_out / archive_name
        if not keys:
            archive_path.unlink(missing_ok=True)
            continue
        sources = []
        for rel in keys:
            src = task_dir / rel
            if not src.is_dir():
                raise spec.TaskError(f"{rel} is not on disk; run restore before packing")
            if tree_hash(src) != parts[rel]["sha256"]:
                raise spec.TaskError(f"{rel} differs from {MANIFEST}; run save first")
            sources.append((rel, src))
        sha, nbytes, nfiles = write_archive(archive_path, sources)
        archives[archive_name] = {
            "parts": keys,
            "sha256": sha,
            "bytes": nbytes,
            "files": nfiles,
        }
    manifest_obj = {
        "format": FORMAT,
        "canary": spec.CANARY_STRING,
        "task_id": task_dir.name,
        "archives": archives,
        "parts": parts,
    }
    (task_out / ARCHIVE_MANIFEST).write_text(
        json.dumps(manifest_obj, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest_obj


def _hf_token() -> str:
    for key in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    hf_home = os.environ.get("HF_HOME", "").strip()
    token_file = (Path(hf_home).expanduser() if hf_home else Path.home() / ".cache" / "huggingface") / "token"
    if token_file.is_file():
        return token_file.read_text(encoding="utf-8").strip()
    return ""


def _resolve_url(repo_id: str, revision: str, task_id: str, filename: str) -> str:
    endpoint = os.environ.get("HF_ENDPOINT", HF_ENDPOINT).rstrip("/")
    rev = urllib.parse.quote(revision, safe="/")
    return f"{endpoint}/datasets/{repo_id}/resolve/{rev}/{task_id}/{filename}"


def _open(url: str, token: str = ""):
    headers = {"User-Agent": "frontierwork/0.1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_AuthRedirectHandler())
    return opener.open(req, timeout=TIMEOUT)


def _download(url: str, dest: Path, token: str, opener) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".partial")
    tmp.unlink(missing_ok=True)
    try:
        with opener(url, token) as response, tmp.open("wb") as out:
            expected = getattr(response, "headers", {}).get("Content-Length")
            while chunk := response.read(CHUNK):
                out.write(chunk)
        if expected is not None and tmp.stat().st_size != int(expected):
            raise OSError(f"download stopped at {tmp.stat().st_size} of {expected} bytes")
    except (OSError, ValueError) as exc:
        tmp.unlink(missing_ok=True)
        hint = " (set HF_TOKEN or run `hf auth login` if the dataset is private)" if not token else ""
        raise spec.TaskError(f"cannot download {url}: {exc}{hint}")
    tmp.replace(dest)
    return dest


def _read_archive_manifest(directory: Path) -> dict | None:
    path = Path(directory) / ARCHIVE_MANIFEST
    if not path.is_file():
        return None
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        if found.get("format") != FORMAT or not isinstance(found.get("archives"), dict) or not isinstance(found.get("parts"), dict):
            return None
        return found
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _install(source: Path, target: Path, sha256: str) -> None:
    staging = target.with_name(target.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(source, staging, ignore=shutil.ignore_patterns(*spec.IGNORED_NAMES))
        if tree_hash(staging) != sha256:
            raise spec.TaskError(f"the restored {target.name} does not match its sha256")
        if target.exists():
            shutil.rmtree(target)
        staging.replace(target)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise


def save(task_dir: Path) -> dict:
    task_dir = Path(task_dir)
    missing = absent(task_dir)
    if missing:
        raise spec.TaskError(f"{', '.join(missing)} is not on disk; run restore before save")
    parts = describe(task_dir)
    pack(task_dir, store_root(), parts)
    write_manifest(task_dir, parts)
    return parts


def _prepare_archives(task_id: str, needed: list[str], missing: list[str], recorded_parts: dict,
                      revision: str, repo_id: str, opener, work_dir: Path) -> tuple[dict[str, Path], dict]:
    cache_dir = cache_dir_for(task_id)
    if revision == "main":
        cached = _read_archive_manifest(cache_dir)
        if cached is not None and all(
            cached["parts"].get(rel, {}).get("sha256") == recorded_parts[rel]["sha256"] for rel in missing
        ) and all(name in cached["archives"] and (cache_dir / name).is_file() for name in needed):
            paths = {}
            for name in needed:
                arc = cache_dir / name
                if file_sha256(arc) != cached["archives"][name]["sha256"]:
                    raise spec.TaskError(f"{arc} does not match its sha256")
                paths[name] = arc
            return paths, cached

    token = _hf_token()
    target_dir = cache_dir if revision == "main" else work_dir / "dl"
    manifest_tmp = work_dir / ARCHIVE_MANIFEST
    _download(_resolve_url(repo_id, revision, task_id, ARCHIVE_MANIFEST), manifest_tmp, token, opener)
    remote = _read_archive_manifest(work_dir)
    if remote is None:
        raise spec.TaskError(f"remote {task_id}/{ARCHIVE_MANIFEST} cannot be read")
    for rel in missing:
        if remote["parts"].get(rel, {}).get("sha256") != recorded_parts[rel]["sha256"]:
            raise spec.TaskError(f"remote {task_id}/{rel} sha256 does not match {MANIFEST}")
    paths = {}
    for name in needed:
        if name not in remote["archives"]:
            raise spec.TaskError(f"remote {task_id}/{ARCHIVE_MANIFEST} has no {name}")
        expected_sha = remote["archives"][name]["sha256"]
        dest = target_dir / name
        if not (dest.is_file() and file_sha256(dest) == expected_sha):
            _download(_resolve_url(repo_id, revision, task_id, name), dest, token, opener)
            if file_sha256(dest) != expected_sha:
                dest.unlink(missing_ok=True)
                raise spec.TaskError(f"downloaded {task_id}/{name} does not match its sha256")
        paths[name] = dest
    if revision == "main":
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest_tmp, target_dir / ARCHIVE_MANIFEST)
    return paths, remote


def restore(task_dir: Path, *, runtime_only: bool = False, revision: str = "main",
            repo_id: str | None = None, opener=_open) -> list:
    task_dir = Path(task_dir)
    recorded = manifest(task_dir)
    if recorded is None:
        raise spec.TaskError(f"{task_dir.name} has no {MANIFEST}")
    parts = recorded["parts"]
    wanted = [rel for rel in sorted(parts) if (not runtime_only or rel in RUNTIME_PARTS)]
    missing = []
    for rel in wanted:
        directory = task_dir / rel
        if directory.is_dir():
            if tree_hash(directory) != parts[rel]["sha256"]:
                raise spec.TaskError(f"{rel} exists and differs from {MANIFEST}; remove it first")
        else:
            missing.append(rel)
    if not missing:
        return []
    needed = []
    if any(rel in RUNTIME_PARTS for rel in missing):
        needed.append(RUNTIME_ARCHIVE)
    if any(rel not in RUNTIME_PARTS for rel in missing):
        needed.append(ADMIT_ARCHIVE)
    with tempfile.TemporaryDirectory(prefix=f"fw-restore-{task_dir.name}-") as tmp:
        work_dir = Path(tmp)
        archive_paths, _ = _prepare_archives(
            task_dir.name, needed, missing, parts, revision, repo_id or default_repo(), opener, work_dir
        )
        extracted = work_dir / "extracted"
        for name in needed:
            extract_archive(archive_paths[name], extracted)
        for rel in missing:
            src = extracted / rel
            if not src.is_dir():
                raise spec.TaskError(f"{rel} is missing from archive")
            if tree_hash(src) != parts[rel]["sha256"]:
                raise spec.TaskError(f"extracted {rel} does not match its sha256 in {MANIFEST}")
        for rel in missing:
            _install(extracted / rel, task_dir / rel, parts[rel]["sha256"])
    return sorted(missing)


def ensure(task_dir: Path, *, runtime_only: bool = False, revision: str = "main",
           repo_id: str | None = None, opener=_open) -> list:
    if not parts_of(task_dir):
        return []
    return restore(task_dir, runtime_only=runtime_only, revision=revision, repo_id=repo_id, opener=opener)
