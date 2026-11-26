from __future__ import annotations

import ast
import io
import re
import shlex
import tokenize
import warnings
from pathlib import Path

PUNCTUATION = frozenset("();<>|&")
APT_COMMANDS = ("apt-get", "apt")
APT_VALUE_OPTIONS = frozenset(("-o", "--option", "-t", "--target-release", "-c", "--config-file"))
APT_PINNED_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*(:[a-z0-9-]+)?=[A-Za-z0-9][A-Za-z0-9.+~:-]*$")
PIP_RE = re.compile(r"^pip[0-9.]*$")
PYTHON_RE = re.compile(r"^python[0-9.]*$")
PIP_PINNED_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?==[A-Za-z0-9][A-Za-z0-9.!+_-]*$")
PIP_FILES = (".whl", ".tar.gz", ".zip")
PIP_VALUE_OPTIONS = frozenset((
    "-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url",
    "--extra-index-url", "-f", "--find-links", "-t", "--target", "--prefix", "--root",
    "--python", "--platform", "--python-version", "--implementation", "--abi",
    "--only-binary", "--no-binary", "--cache-dir", "--src", "--upgrade-strategy",
    "-C", "--config-settings", "--progress-bar", "--root-user-action", "--report",
    "--trusted-host", "--cert", "--client-cert", "--proxy", "--retries", "--timeout",
    "--exists-action", "--log", "--use-feature", "--use-deprecated", "--global-option"))
FETCH_COMMANDS = ("curl", "wget")
PREFIX_WORDS = ("!", "sudo", "exec", "time", "then", "do", "else", "{")


def read(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def _python_comments(source: str) -> list:
    found = set()
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT and not (token.start[0] == 1 and token.string.startswith("#!")):
                found.add(token.start[0])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
    except (SyntaxError, tokenize.TokenError, IndentationError):
        return sorted(found)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                found.add(first.lineno)
    return sorted(found)


def _line_comments(source: str, keep) -> list:
    return [n for n, row in enumerate(source.splitlines(), start=1)
            if row.lstrip().startswith("#") and not keep(n, row.lstrip())]


def _toml_comments(source: str) -> list:
    found, quote, at, line = [], "", 0, 1
    while at < len(source):
        char = source[at]
        if quote:
            if source.startswith(quote, at):
                at += len(quote)
                quote = ""
                continue
            if char == "\\" and quote[0] == '"':
                at += 1
            elif char == "\n" and len(quote) == 1:
                quote = ""
        elif char in "\"'":
            quote = char * 3 if source.startswith(char * 3, at) else char
            at += len(quote)
            continue
        elif char == "#":
            found.append(line)
            end = source.find("\n", at)
            at = len(source) if end < 0 else end
            continue
        if source[at:at + 1] == "\n":
            line += 1
        at += 1
    return found


def kind(path: Path) -> str:
    name = Path(path).name
    if name == "Dockerfile" or name.endswith(".Dockerfile"):
        return "dockerfile"
    return {".py": "python", ".sh": "shell", ".toml": "toml", ".yml": "yaml", ".yaml": "yaml"}.get(
        Path(path).suffix, "")


def comments(path: Path) -> list:
    which = kind(path)
    if not which:
        return []
    source = read(path)
    if which == "python":
        return _python_comments(source)
    if which == "toml":
        return _toml_comments(source)
    if which == "shell":
        return _line_comments(source, lambda n, row: n == 1 and row.startswith("#!"))
    if which == "dockerfile":
        return _line_comments(source, lambda n, row: row.startswith("# syntax="))
    return _line_comments(source, lambda n, row: False)


def _joined(source: str) -> list:
    return re.sub(r"\\\r?\n", " ", source).splitlines()


def instructions(dockerfile: str) -> list:
    found = []
    for row in _joined(dockerfile):
        row = row.strip()
        if not row or row.startswith("#"):
            continue
        keyword, _, rest = row.partition(" ")
        found.append((keyword.upper(), rest.strip()))
    return found


def commands(shell: str) -> list:
    found = []
    for row in _joined(shell):
        if row.lstrip().startswith("#"):
            continue
        try:
            lexer = shlex.shlex(row, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            lexer.commenters = ""
            words = list(lexer)
        except ValueError:
            words = row.split()
        current = []
        for word in words + [";"]:
            if word and set(word) <= PUNCTUATION:
                if current:
                    found.append(current)
                current = []
            else:
                current.append(word)
    return found


def _bare(words: list) -> list:
    words = list(words)
    while words and words[0] in PREFIX_WORDS:
        words.pop(0)
    return words


def _name(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def run_text(dockerfile: str) -> str:
    return "\n".join(rest for keyword, rest in instructions(dockerfile) if keyword == "RUN")


def unpinned_apt(shell: str) -> list:
    found = []
    for words in map(_bare, commands(shell)):
        if not words or _name(words[0]) not in APT_COMMANDS:
            continue
        rest = iter(words[1:])
        installing = False
        for word in rest:
            if word in APT_VALUE_OPTIONS:
                next(rest, None)
            elif word.startswith("-"):
                continue
            elif not installing:
                if word != "install":
                    break
                installing = True
            elif word.endswith(".deb") and "/" in word and "$" not in word:
                continue
            elif not APT_PINNED_RE.match(word):
                found.append(word)
    return found


def _pip_arguments(words: list):
    if not words:
        return None
    if PIP_RE.match(_name(words[0])):
        return words[1:]
    if _name(words[0]) == "uv" and len(words) > 1 and words[1] == "pip":
        return words[2:]
    if PYTHON_RE.match(_name(words[0])) and words[1:3] == ["-m", "pip"]:
        return words[3:]
    return None


def unpinned_pip(shell: str) -> list:
    found = []
    for words in map(_bare, commands(shell)):
        rest = _pip_arguments(words)
        if rest is None:
            continue
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        if not rest or rest[0] != "install":
            continue
        arguments = iter(rest[1:])
        for word in arguments:
            if word in PIP_VALUE_OPTIONS:
                next(arguments, None)
            elif word.startswith(("-", ".")) or "/" in word or word.endswith(PIP_FILES):
                continue
            elif not PIP_PINNED_RE.match(word):
                found.append(word)
    return found


def fetches(shell: str) -> list:
    found = []
    for words in map(_bare, commands(shell)):
        if not words:
            continue
        name = _name(words[0])
        if name in FETCH_COMMANDS:
            found.append(name)
        elif name == "git" and "clone" in words[1:]:
            found.append("git clone")
    return found
