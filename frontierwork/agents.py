from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import image, spec

SOURCES = Path("images") / "agents.toml"
CACHE = Path("cache") / "agents"
STAMP = ".sha256"
DOWNLOAD = ".download"
CHUNK = 1 << 20
TIMEOUT = 20
VERSION = "{version}"
VERSION_RE = re.compile(r"(?<![\d.])\d+\.\d+\.\d+(?![\d.])")
ENVIRONMENT = ("-e", "--env")
PATHS = ("-p", "--path")
MOUNTS = ("--mounts", "--mounts-json")
KWARG = ("--ak", "--agent-kwarg")
AGENT_ENV = ("--ae", "--agent-env")
MODEL_FLAGS = ("-m", "--model")
MCP_CONFIG = ("--mcp-config",)
DESKTOP_MCP_BIN = Path("images") / "desktop" / "fw-desktop-mcp"
DESKTOP_MCP_CONFIG = Path("images") / "desktop" / "mcp.json"
DESKTOP_MCP_NORMALIZED_CONFIG = Path("images") / "desktop" / "mcp-normalized.json"
DESKTOP_MCP_TARGET = "/usr/local/bin/fw-desktop-mcp"
NO_DESKTOP_MCP_ENV = "FW_NO_DESKTOP_MCP"
DESKTOP_MCP_FORWARD_ENVS = (
    "FW_DESKTOP_COORDS",
    "FW_DESKTOP_SCREENSHOT_FORMAT",
    "FW_DESKTOP_MAX_IMAGE_DIM",
    "FW_DESKTOP_TEXT_ONLY",
    "FW_DESKTOP_MINIMAL",
)
DEFAULT_DISPLAY = ":1"
ASKED = "version="
LATEST = "latest"


class AgentError(spec.TaskError):
    pass


@dataclass(frozen=True)
class Source:
    agent: str
    version: str
    command: str
    target: str
    latest: str
    env: dict
    platforms: dict


def _problems(table) -> list:
    if not isinstance(table, dict):
        return ["not a table"]
    found = []
    version, command, target, latest_url = (table.get(key) for key in ("version", "command", "target", "latest"))
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        found.append("version")
    if not isinstance(command, str) or not spec.COMMAND_RE.match(command):
        found.append("command")
    if not isinstance(target, str) or not target.startswith("/"):
        found.append("target")
    if not isinstance(latest_url, str) or not latest_url.startswith("https://"):
        found.append("latest")
    env = table.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(value, str) for value in env.values()):
        found.append("env")
    platforms = table.get("platforms")
    for platform in spec.PLATFORMS:
        files = platforms.get(platform) if isinstance(platforms, dict) else None
        files = files if isinstance(files, dict) else {}
        if command not in files:
            found.append(f"{platform} {command}")
        for name, source in files.items():
            source = source if isinstance(source, dict) else {}
            url, member = source.get("url"), source.get("member")
            if not spec.COMMAND_RE.match(name):
                found.append(f"{platform} {name} name")
            if not isinstance(url, str) or not url.startswith("https://") or VERSION not in url:
                found.append(f"{platform} {name} url")
            if member is not None and not isinstance(member, str):
                found.append(f"{platform} {name} member")
    return found


def check(report, root: Path) -> None:
    path = Path(root) / SOURCES
    try:
        tables = spec.read_toml(path)
    except spec.TaskError as exc:
        report.add("repo-agents-described", path, str(exc))
        return
    for agent, table in tables.items():
        found = _problems(table)
        if found:
            report.add("repo-agents-described", path, f"{agent}: " + ", ".join(found))


def load(root: Path = spec.REPO_ROOT) -> dict:
    sources = {}
    for agent, table in spec.read_toml(Path(root) / SOURCES).items():
        found = _problems(table)
        if found:
            raise AgentError(f"{SOURCES}: {agent}: " + ", ".join(found))
        sources[agent] = Source(agent, table["version"], table["command"], table["target"], table["latest"],
                                dict(table.get("env", {})), table["platforms"])
    return sources


def _open(url: str):
    print(f"reading {url}", file=sys.stderr, flush=True)
    return urllib.request.urlopen(url, timeout=TIMEOUT)


def latest(source: Source, opener=_open) -> str:
    try:
        with opener(source.latest) as response:
            found = (VERSION_RE.search(getattr(response, "url", ""))
                     or VERSION_RE.search(response.read(CHUNK).decode("utf-8", "replace")))
    except OSError as exc:
        raise AgentError(f"{source.latest}: {exc}")
    if not found:
        raise AgentError(f"{source.latest}: names no version")
    return found.group()


def _files(source: Source, platform: str) -> dict:
    if platform not in source.platforms:
        raise AgentError(f"{SOURCES}: {source.agent} has no download for {platform}")
    return source.platforms[platform]


def directory(source: Source, version: str, platform: str, root: Path = spec.REPO_ROOT) -> Path:
    if not VERSION_RE.fullmatch(version):
        raise AgentError(f"{source.agent}: version {version} is not three numbers")
    return Path(root) / CACHE / source.agent / version / platform.replace("/", "-")


def _kept(home: Path, name: str) -> bool:
    return (home / name).is_file() and (home / (name + STAMP)).is_file()


def cached(source: Source, version: str, platform: str, root: Path = spec.REPO_ROOT) -> bool:
    home = directory(source, version, platform, root)
    return all(_kept(home, name) for name in _files(source, platform))


def newest(source: Source, platform: str, root: Path = spec.REPO_ROOT) -> str | None:
    home = Path(root) / CACHE / source.agent
    versions = [path.name for path in home.iterdir()] if home.is_dir() else []
    versions = [version for version in versions
                if VERSION_RE.fullmatch(version) and cached(source, version, platform, root)]
    return max(versions, key=lambda version: tuple(int(part) for part in version.split(".")), default=None)


def _fetch(home: Path, name: str, url: str, member: str, opener) -> Path:
    program, stamp, download = home / name, home / (name + STAMP), home / (name + DOWNLOAD)
    if _kept(home, name):
        return program
    home.mkdir(parents=True, exist_ok=True)
    for path in (program, stamp, download):
        path.unlink(missing_ok=True)
    digest = hashlib.sha256()
    try:
        with opener(url) as response, download.open("wb") as out:
            expected = getattr(response, "headers", {}).get("Content-Length")
            while chunk := response.read(CHUNK):
                digest.update(chunk)
                out.write(chunk)
        size = download.stat().st_size
        if expected is not None and int(expected) != size:
            raise OSError(f"the download stopped at {size} of {expected} bytes")
        if member:
            with tarfile.open(download) as archive, program.open("wb") as out:
                shutil.copyfileobj(archive.extractfile(member), out)
        else:
            download.replace(program)
    except (OSError, KeyError, TypeError, tarfile.TarError) as exc:
        program.unlink(missing_ok=True)
        raise AgentError(f"{url}: {exc}")
    finally:
        download.unlink(missing_ok=True)
    program.chmod(0o755)
    stamp.write_text(digest.hexdigest() + "\n", encoding="utf-8")
    return program


def fetch(source: Source, version: str, platform: str, root: Path = spec.REPO_ROOT, opener=_open) -> dict:
    home = directory(source, version, platform, root)
    return {name: _fetch(home, name, file["url"].replace(VERSION, version),
                         file.get("member", "").replace(VERSION, version), opener)
            for name, file in _files(source, platform).items()}


def image_platform() -> str:
    return image.platform_of(image.base_name()) or image.platform_of(image.name()) or image.host_platform()


def _environment(arguments: list) -> str:
    for index, word in enumerate(arguments):
        name, equals, value = word.partition("=")
        if name in ENVIRONMENT:
            return value if equals else "".join(arguments[index + 1:index + 2])
    return "docker"


def task_paths(arguments: list) -> list:
    found, index = [], 0
    while index < len(arguments):
        name, equals, value = arguments[index].partition("=")
        if name in PATHS:
            raw = value if equals else "".join(arguments[index + 1:index + 2])
            if raw:
                found.append(raw)
            index += 1 if equals else 2
        else:
            index += 1
    return found


def _mounts(arguments: list) -> tuple:
    rest, given, index = [], [], 0
    while index < len(arguments):
        name, equals, value = arguments[index].partition("=")
        if name not in MOUNTS:
            rest.append(arguments[index])
            index += 1
            continue
        value = value if equals else "".join(arguments[index + 1:index + 2])
        index += 1 if equals else 2
        try:
            mounts = json.loads(value)
        except ValueError:
            mounts = None
        if not isinstance(mounts, list):
            raise AgentError(f"{name}: {value} is not a JSON array")
        given += mounts
    return rest, given


def _asked(arguments: list) -> str | None:
    words = [word.partition("=")[2] if word.partition("=")[0] in KWARG else word for word in arguments]
    asked = [word[len(ASKED):] for word in words if word.startswith(ASKED)]
    return asked[-1] if asked else None


def _programs(source: Source, asked: str | None, platform: str, root: Path, opener) -> tuple:
    version = asked or source.version
    try:
        if version != LATEST:
            return version, fetch(source, version, platform, root, opener), "" if asked else " (the default)"
        version = latest(source, opener)
        return version, fetch(source, version, platform, root, opener), " (the latest)"
    except AgentError as exc:
        kept = newest(source, platform, root) if asked == LATEST else None
        if kept is None:
            return None, {}, str(exc)
        return kept, fetch(source, kept, platform, root, opener), f" (the newest in {CACHE}; {exc})"


def _has_flag(arguments: list, flags: tuple) -> bool:
    return any(word.partition("=")[0] in flags for word in arguments)


def _has_agent_env(arguments: list, key: str) -> bool:
    prefix = f"{key}="
    index = 0
    while index < len(arguments):
        name, equals, value = arguments[index].partition("=")
        if name in AGENT_ENV:
            entry = value if equals else "".join(arguments[index + 1:index + 2])
            if entry.startswith(prefix):
                return True
            index += 1 if equals else 2
        else:
            index += 1
    return False


def _has_desktop_tasks(arguments: list, root: Path) -> bool:
    for raw in task_paths(arguments):
        candidate = Path(raw) if Path(raw).is_absolute() else root / raw
        if not candidate.exists():
            continue
        try:
            task_dirs = spec.find_tasks([str(candidate)])
        except spec.TaskError:
            continue
        for task_dir in task_dirs:
            try:
                if spec.load_task(task_dir).metadata.get("interface") == "desktop":
                    return True
            except spec.TaskError:
                continue
    return False


def _model_name(arguments: list) -> str:
    index = 0
    found = ""
    while index < len(arguments):
        name, equals, value = arguments[index].partition("=")
        if name in MODEL_FLAGS:
            found = value if equals else "".join(arguments[index + 1:index + 2])
            index += 1 if equals else 2
        else:
            index += 1
    return found


def _wants_normalized_coords(arguments: list) -> bool:
    explicit = os.environ.get("FW_DESKTOP_COORDS", "").strip().lower()
    if explicit == "normalized":
        return True
    if explicit == "pixel":
        return False
    return "gemini" in _model_name(arguments).lower()


def _desktop_mcp_wiring(arguments: list, root: Path) -> tuple[list, list, str]:
    if os.environ.get(NO_DESKTOP_MCP_ENV) or _has_flag(arguments, MCP_CONFIG):
        return [], [], ""
    binary = root / DESKTOP_MCP_BIN
    normalized = _wants_normalized_coords(arguments)
    norm_config = root / DESKTOP_MCP_NORMALIZED_CONFIG
    config = norm_config if (normalized and norm_config.is_file()) else (root / DESKTOP_MCP_CONFIG)
    if not (binary.is_file() and config.is_file()) or not _has_desktop_tasks(arguments, root):
        return [], [], ""
    extra_args = [MCP_CONFIG[0], str(config.resolve())]
    if not _has_agent_env(arguments, "DISPLAY"):
        extra_args += [AGENT_ENV[0], f"DISPLAY={DEFAULT_DISPLAY}"]
    for env_key in DESKTOP_MCP_FORWARD_ENVS:
        env_val = os.environ.get(env_key)
        if env_val and not _has_agent_env(arguments, env_key):
            extra_args += [AGENT_ENV[0], f"{env_key}={env_val}"]
    mount = [{"type": "bind", "source": str(binary.resolve()), "target": DESKTOP_MCP_TARGET, "read_only": True}]
    coord_note = " (normalized [0, 1000] coords)" if config == norm_config else ""
    return extra_args, mount, f"; desktop MCP mounted{coord_note}"


def harbor_arguments(agent: str, arguments: list, root: Path = spec.REPO_ROOT, platform=image_platform,
                     opener=_open) -> tuple:
    head = ["run", "-a", agent]
    source = load(root).get(agent)
    if source is None:
        return head + list(arguments), f"{agent}: not described in {SOURCES}; Harbor installs it"
    for key, value in source.env.items():
        head += ["--ae", f"{key}={value}"]
    asked = _asked(arguments)
    if asked is None:
        head += [KWARG[0], ASKED + source.version]
    if _environment(arguments) != "docker":
        return head + list(arguments), f"{agent}: Harbor installs it; the cache serves docker only"
    mcp_args, mcp_mounts, mcp_note = _desktop_mcp_wiring(arguments, root)
    head += mcp_args
    version, programs, note = _programs(source, asked, platform(), root, opener)
    if version is None:
        if mcp_mounts:
            rest, given = _mounts(list(arguments))
            head += ["--mounts", json.dumps(given + mcp_mounts)]
            return head + rest, f"{agent}: {note}; Harbor installs it{mcp_note}"
        return head + list(arguments), f"{agent}: {note}; Harbor installs it"
    rest, given = _mounts(list(arguments))
    if asked == LATEST:
        rest = [word[:-len(LATEST)] + version if word.endswith(ASKED + LATEST) else word for word in rest]
    mounts = [{"type": "bind", "source": str(program.resolve()), "target": f"{source.target.rstrip('/')}/{name}",
               "read_only": True} for name, program in programs.items()]
    head += ["--mounts", json.dumps(given + mounts + mcp_mounts)]
    return head + rest, f"{agent} {version}{note}: {', '.join(programs)} mounted read-only in {source.target}{mcp_note}"


def run(agent: str, arguments: list) -> int:
    harbor = shutil.which("harbor")
    if not harbor:
        raise AgentError("harbor is not on PATH")
    command, note = harbor_arguments(agent, arguments)
    print(note, flush=True)
    return subprocess.call([harbor, *command])
