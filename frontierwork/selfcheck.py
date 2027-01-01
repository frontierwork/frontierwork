from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from . import agents, credits, data, packages, rules, spec, sync, text

ENTRIES = (
    ".git", ".github", ".gitignore", ".claude", ".gemini", "AGENTS.md", "CITATION.cff",
    "CLAUDE.md", "CONTRIBUTING.md", "CONTRIBUTORS.md", "LICENSE", "README.md", "REVIEWING.md",
    "SECURITY.md", "TASK_REVIEW_AUTOMATION.md", "WHAT_WE_ARE_LOOKING_FOR.md", "contributors.toml", "doc", "examples",
    "frontierwork", "images", "lite", "pyproject.toml", "rubrics", "scripts", "skills", "tasks", "tests",
)
LOCAL = (".venv", ".pytest_cache", ".env", "jobs", "outputs", "exports", "raw_tasks", "cache")
IGNORE = ".gitignore"
LOCAL_SUFFIX = ".egg-info"
SKIPPED = (".git", ".claude", *spec.IGNORED_NAMES, *LOCAL)
DOCUMENTS = (
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "CONTRIBUTORS.md",
    "REVIEWING.md",
    "SECURITY.md",
    "TASK_REVIEW_AUTOMATION.md",
    "WHAT_WE_ARE_LOOKING_FOR.md",
    ".gemini/styleguide.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "doc/positioning.md",
    "doc/admission-sheet.md",
    "doc/contribution-guide.md",
    "doc/data-storage-spec.md",
    "doc/gdrive-intake-setup.md",
    "doc/reference-access.md",
    "doc/ale-trajectory-analysis.md",
    "images/README.md",
    "rubrics/task-proposal.md",
    "rubrics/cheat-trial.md",
    "rubrics/task-hint-template.md",
    "tasks/README.md",
    "lite/README.md",
    "skills/cheat-audit/SKILL.md",
    "skills/cheat-audit/references/operating-loop.md",
    "skills/cheat-audit/references/shortcut-taxonomy.md",
    "skills/cheat-audit/references/domain-playbooks.md",
    "skills/package-task/SKILL.md",
    "skills/package-task/task-form.md",
    "skills/package-task/constraints.md",
    "skills/package-task/admission.md",
    "skills/package-task/harbor.md",
    "skills/package-task/scaffold/README.md",
    "skills/package-task/scaffold/instruction.md",
    "skills/review-grader/SKILL.md",
    "skills/review-grader/pitfalls.md",
    "skills/review-task/SKILL.md",
    "skills/review-trajectory/SKILL.md",
    "skills/run-tasks/SKILL.md",
    "skills/sync-data/SKILL.md",
    "skills/taste-task/SKILL.md",
)
STDLIB_ONLY = ("frontierwork/*.py", "tests/*.py", "scripts/*.py", "scripts/ci/*.py", "skills/package-task/scaffold/tests/grade.py", "skills/review-trajectory/*.py")
POINTER = "@AGENTS.md"
WORKFLOWS = ".github/workflows"
ALLOWED_WORKFLOWS = frozenset({
    "check.yml",
    "proposal-gate.yml",
    "land-gate.yml",
    "proposal-review.yml",
    "task-pr-overview.yml",
    "review-labels.yml",
    "pr-rubric-review.yml",
    "pr-confirm.yml",
    "pr-land.yml",
    "pr-decline.yml",
    "publish-linux-base.yml",
    "canary.yml",
})

FENCE_RE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.M | re.S)
INLINE_RE = re.compile(r"`([^`\n]+)`")
PATH_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")
COMMAND_RE = re.compile(r"-m frontierwork ([a-z][a-z-]*)")
RULE_RE = re.compile(r"^(%s)-[a-z0-9-]+$" % "|".join(sorted({i.split("-")[0] for i in rules.RULES})))
SECRET_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}"
    r"|\bhf_[A-Za-z0-9]{20,}\b|\bsk-[A-Za-z0-9_-]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{35}\b|/Users/[A-Za-z0-9._-]+/"
)


def _local(name: str) -> bool:
    return name in SKIPPED or name.endswith(LOCAL_SUFFIX)


def _files(root: Path):
    for path in sorted(root.iterdir()):
        if _local(path.name):
            continue
        if path.is_dir() and not path.is_symlink():
            yield from _files(path)
        elif path.is_file():
            yield path


def _material(rel: Path) -> bool:
    parts = rel.parts
    in_task = parts[0] in spec.TASK_ROOTS and len(parts) > 2
    in_package_files = parts[:3] == ("images", "linux", "packages") and len(parts) > 5 and parts[4] == "files"
    return in_task or in_package_files


def _own(root: Path):
    for path in _files(root):
        rel = path.relative_to(root)
        if not _material(rel):
            yield path, rel


def check_comments(report, root: Path) -> None:
    for path, _ in _own(root):
        found = text.comments(path)
        if found:
            report.add("repo-no-comments", path, "line " + ", ".join(map(str, found)))


def _imports(source: str) -> set:
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def check_stdlib(report, root: Path) -> None:
    allowed = set(sys.stdlib_module_names) | {spec.ORG}
    for pattern in STDLIB_ONLY:
        for path in sorted(root.glob(pattern)):
            siblings = {p.stem for p in path.parent.glob("*.py")}
            try:
                outside = sorted(_imports(text.read(path)) - allowed - siblings)
            except SyntaxError as exc:
                report.add("repo-stdlib-only", path, f"{exc.msg}, line {exc.lineno}")
                continue
            if outside:
                report.add("repo-stdlib-only", path, ", ".join(outside))


def check_documents(report, root: Path) -> None:
    for path, rel in _own(root):
        if path.suffix == ".md" and rel.as_posix() not in DOCUMENTS:
            report.add("repo-documents", path)


def check_entries(report, root: Path) -> None:
    for path in sorted(root.iterdir()):
        if path.name not in ENTRIES and not _local(path.name):
            report.add("repo-entries", path)


def check_ignored(report, root: Path) -> None:
    path = root / IGNORE
    ignored = {line.strip().strip("/") for line in text.read(path).splitlines()} if path.is_file() else set()
    for name in LOCAL:
        if name not in ignored:
            report.add("repo-local-ignored", path, name)


def check_pointer(report, root: Path) -> None:
    path = root / "CLAUDE.md"
    if not path.is_file() or text.read(path).strip() != POINTER:
        report.add("repo-agent-pointer", path)


def _path_roots(root: Path) -> list:
    scaffold = root / spec.SCAFFOLD.relative_to(spec.REPO_ROOT)
    return [root, scaffold] + spec.all_tasks(root)


def _names_path(token: str, firsts: set) -> bool:
    if not PATH_RE.match(token) or "/" not in token.strip("/") or token.startswith("/"):
        return False
    parts = token.strip("/").split("/")
    return parts[0] in firsts and (token.endswith("/") or "." in parts[-1])


def _external_parts(base: Path) -> tuple:
    try:
        return tuple(data.parts_of(base))
    except spec.TaskError:
        return ()


def _tracked_exists(roots: list, external: dict, token: str) -> bool:
    if any(part in spec.IGNORED_NAMES for part in Path(token).parts):
        return False
    rel = token.rstrip("/")
    for base in roots:
        if any(rel == part or rel.startswith(part + "/") for part in external.get(base, ())):
            continue
        if (base / token).exists():
            return True
    return False


def check_references(report, root: Path, commands) -> None:
    roots = _path_roots(root)
    external = {base: _external_parts(base) for base in roots[2:]}
    firsts = set(ENTRIES)
    if roots[1].is_dir():
        firsts.update(p.name for p in roots[1].iterdir())
    skills = {p.name for p in (root / "skills").iterdir()} if (root / "skills").is_dir() else set()
    for name in DOCUMENTS:
        path = root / name
        if not path.is_file():
            continue
        source = text.read(path)
        for sub in sorted(set(COMMAND_RE.findall(source))):
            if sub not in commands:
                report.add("repo-doc-commands", path, sub)
        for token in sorted(set(INLINE_RE.findall(FENCE_RE.sub("", source)))):
            if RULE_RE.match(token) and token not in rules.RULES and token not in skills:
                report.add("repo-doc-rules", path, token)
            if _names_path(token, firsts) and not _tracked_exists(roots, external, token):
                report.add("repo-doc-paths", path, token)


def check_unique_task_ids(report, root: Path) -> None:
    seen: dict[str, Path] = {}
    for task_dir in spec.all_tasks(root):
        previous = seen.get(task_dir.name)
        if previous is not None:
            report.add(
                "repo-unique-task-ids",
                task_dir,
                f"also exists at {previous.relative_to(root).as_posix()}",
            )
        else:
            seen[task_dir.name] = task_dir


def check_packages(report, root: Path) -> None:
    used = set()
    for task_dir in spec.all_tasks(root):
        try:
            named = spec.read_toml(task_dir / "task.toml").get("metadata", {}).get("packages", [])
        except spec.TaskError:
            continue
        if isinstance(named, list):
            used.update(str(name) for name in named)
    for path in packages.directories(root / spec.IMAGE_DIR.relative_to(spec.REPO_ROOT)):
        if path.is_dir() and path.name not in used:
            report.add("repo-packages-used", path)


def check_ci(report, root: Path) -> None:
    wanted = root / sync.WORKFLOW
    for path in sorted((root / WORKFLOWS).glob("*.y*ml")):
        if path.name not in ALLOWED_WORKFLOWS:
            report.add("repo-ci-check", path, "workflow not in allowlist")
    if not wanted.is_file() or text.read(wanted) != sync.WORKFLOW_TEXT:
        report.add("repo-ci-check", wanted, "differs from what `sync` writes")


def check_rubrics(report, root: Path) -> None:
    rubrics_dir = root / "rubrics"
    if not rubrics_dir.is_dir():
        return
    for path in sorted(rubrics_dir.glob("*.toml")):
        try:
            parsed = tomllib.loads(text.read(path))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            report.add("repo-rubrics-valid", path, str(exc))
            continue
        criteria = parsed.get("criteria")
        if not isinstance(criteria, list) or not criteria:
            report.add("repo-rubrics-valid", path, "missing non-empty [[criteria]]")
            continue
        seen = set()
        for item in criteria:
            if not isinstance(item, dict):
                report.add("repo-rubrics-valid", path, "criterion is not a table")
                break
            name = str(item.get("name") or "").strip()
            desc = str(item.get("description") or "").strip()
            guidance = str(item.get("guidance") or "").strip()
            if not name or not desc or not guidance or name in seen:
                report.add("repo-rubrics-valid", path, f"invalid or duplicate criterion {name!r}")
                break
            seen.add(name)


def check_secrets(report, root: Path) -> None:
    for path in _files(root):
        source = path.read_bytes().decode("utf-8", "ignore")
        lines = sorted({source.count("\n", 0, m.start()) + 1 for m in SECRET_RE.finditer(source)})
        if lines:
            report.add("repo-no-secrets", path, "line " + ", ".join(map(str, lines)))


def check_tests(report, root: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=root, capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    if done.returncode != 0:
        report.add("repo-tests", root / "tests", (done.stderr or done.stdout).strip()[-1500:])


def _check_git_tracked_data(report, root: Path) -> None:
    if not (root / ".git").exists():
        return
    done = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "tasks", "lite"],
        capture_output=True,
    )
    if done.returncode != 0:
        report.add("data-ignore", root, "git ls-files failed while verifying tracked payloads")
        return
    for raw in done.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", "replace")
        pieces = rel.split("/")
        if len(pieces) < 4 or pieces[0] not in ("tasks", "lite"):
            continue
        sub = "/".join(pieces[2:])
        if sub.startswith(("environment/workspace/", "solution/files/", "tests/data/")):
            report.add("data-ignore", root / rel, "externalized payload must not be tracked in Git")
        elif len(pieces) >= 5 and pieces[2] == "controls" and pieces[4] == "files":
            report.add("data-ignore", root / rel, "externalized control payload must not be tracked in Git")


def check(report, root: Path, commands) -> None:
    _check_git_tracked_data(report, root)
    for run in (check_comments, check_stdlib, check_documents, check_entries, check_ignored, check_pointer,
                check_unique_task_ids, check_packages, agents.check, check_ci, check_rubrics, credits.check, check_secrets):
        run(report, root)
    check_references(report, root, commands)
