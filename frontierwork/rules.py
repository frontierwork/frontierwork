from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SCOPES = ("task", "image", "repo", "admit", "record")


@dataclass(frozen=True)
class Rule:
    id: str
    scope: str
    statement: str


def _table(scope: str, rows: dict) -> list:
    return [Rule(i, scope, s) for i, s in rows.items()]


_TASK = {
    "config-name": '[task].name is "frontierwork/<directory name>"',
    "config-directory-name": "the task directory name is lowercase words joined by hyphens",
    "config-description": "[task].description says in one sentence what the task is",
    "config-artifacts": 'top-level artifacts contains "/workspace"; that is how the working directory reaches the verifier',
    "config-reward-strategy": 'multi_step_reward_strategy is "final"',
    "config-verifier-separate": '[verifier].environment_mode is "separate" and no step overrides it',
    "config-two-stages": "a task has at least two [[steps]]: the request and one event",
    "config-stage-names": "step names look like 02-short-name, are unique, are listed in order and start at 01",
    "config-no-min-reward": "no step sets min_reward; every stage runs whatever the previous verdict was",
    "config-field": "[metadata].field names the field of work",
    "config-origin": "[metadata].origin is industry or research",
    "config-interface": "[metadata].interface is shell or desktop",
    "config-expert-hours": "[metadata].expert_hours is the positive number of hours the work took the person",
    "config-toolchain": "[metadata].toolchain names the programs the person used",
    "config-release": "[metadata].release is candidate, admitted or format-example",
    "config-packages": "[metadata].packages lists ids of directories under images/linux/packages/; add the package there first",
    "env-workspace": "environment/workspace/ holds the working directory as it stood when the request arrived",
    "env-no-tests-image": "tests/ has no Dockerfile; constraints are checked in a clean copy of the task environment",
    "env-entries": "environment/ holds only Dockerfile, .dockerignore and workspace/; software goes into images/linux/packages/",
    "step-directory": "every [[steps]] name has a directory under steps/ and every directory there is a listed step",
    "step-message": "instruction.md holds the message as it was sent",
    "step-message-grading": "the message does not mention grading files; write it as the person who sent it would have",
    "step-message-procedure": "a message states the goal and does not dictate the procedure; this one holds a numbered list",
    "step-tests-only-test-sh": "steps/<stage>/tests/ holds only test.sh; shared grading files go in tests/",
    "step-reference": "solution/ holds the reference result: files/ with what it adds or changes, or remove.txt",
    "step-no-setup": "a stage releases plain files under workdir/; setup scripts are not used",
    "step-first-releases-nothing": "the first stage releases nothing; its files belong in environment/workspace/",
    "step-released-new-paths": "a released file uses a new path; the agent may have changed a file that already exists",
    "constraint-file": "tests/constraints.toml and tests/checks.py exist",
    "constraint-checks-parse": "tests/checks.py parses as Python",
    "constraint-stages": "stages in constraints.toml equals the step names in task.toml, in order",
    "constraint-checks-workspace": "a check reads ctx.workspace, its private copy of the submission, never /workspace",
    "constraint-id": "a constraint id is lowercase words joined by hyphens and is used once",
    "constraint-group": "group is goal, preserve or valid",
    "constraint-source": "source is request, workspace or field",
    "constraint-span": "since names a stage, and until names a stage at or after since",
    "constraint-text": "statement and evidence are filled in",
    "constraint-check-function": "check names a top-level function in tests/checks.py",
    "constraint-args": "args is a table",
    "constraint-goal-source": "a goal comes from the request or the working directory, never from the field alone",
    "constraint-stage-goal": "every stage introduces a goal; an event that asks for nothing new is not a stage",
    "constraint-stage-preserve": "every stage has an active preserve constraint",
    "constraint-valid": "one valid constraint states what any acceptable result in this field satisfies",
    "control-name": "a control name is lowercase words joined by hyphens; nop, reference and hold-* are reserved",
    "control-expect-file": "a control has an expect.toml",
    "control-kind": "kind is alternative, near-miss, degenerate, stub or regression",
    "control-base": "base is none or reference",
    "control-note": "note says in one sentence what this result is",
    "control-submission": "a control has one directory per stage it submits at, named after the stage, holding files/ or remove.txt",
    "control-expect-stage": "[stage.<name>] names a stage at or before the control's last submitted stage, and fails is a list",
    "control-expect-active": "fails lists constraints that are active at that stage",
    "control-alternative-complete": 'an alternative stands on its own: base is "none", it submits at every stage and fails nothing',
    "control-wrong-fails": "a wrong result lists the constraints it fails",
    "control-alternative": "one control of kind alternative shows that a different legitimate route also passes",
    "control-wrong": "one control of a wrong kind shows a plausible wrong result and the constraints it fails",
    "layout-readme": "README.md is the reviewer card and keeps the headings of the scaffold README",
    "layout-no-symlinks": "a task holds no symbolic links",
    "layout-no-bytecode": "a task holds no __pycache__ or .pyc; remove it",
    "layout-placeholders": "no __PLACEHOLDER__ of the scaffold is left unfilled",
    "layout-entries": "a task holds only task.toml, README.md, environment/, steps/, tests/, controls/ and admission.json",
    "layout-generated": "this file is generated; run `python3 -m frontierwork sync` and never edit it",
    "layout-readable": "every task file can be read and parsed",
    "layout-no-comments": "task.toml, constraints.toml, checks.py and expect.toml hold no comments or docstrings; say it in statement, evidence or note",
}

_IMAGE = {
    "image-from-digest": "images/linux/Dockerfile has one FROM, written ubuntu:<release>@sha256:<digest>",
    "image-apt-snapshot": "ENV APT_SNAPSHOT=<YYYYMMDD>T<HHMMSS>Z is set and the apt sources point at that snapshot",
    "image-apt-pinned": "every apt package is written name=version",
    "image-pip-pinned": "every pip requirement is written name==version",
    "image-no-fetch": "nothing is fetched with ADD, curl, wget or git clone; declare a [[download]] with its sha256 in a package.toml",
    "image-workdir": "images/linux/Dockerfile ends with WORKDIR /workspace",
    "package-name": "a package directory is named <name>-<version> in lowercase",
    "package-manifest": "package.toml gives description, platforms (linux/amd64, linux/arm64) and provides (the commands it installs)",
    "package-install": "a package has install.sh and verify.sh",
    "package-download": "a [[download]] has an https url and the sha256 of the file, and file names are unique within the package",
    "package-provides-unique": "a command is provided by one package only",
    "package-entries": "a package holds only package.toml, install.sh, verify.sh and files/",
}

_REPO = {
    "repo-no-comments": "code holds no comments or docstrings; turn a constraint into a check and delete the rest",
    "repo-stdlib-only": "the tooling, its tests and grade.py import only the standard library",
    "repo-documents": "every markdown file is listed in DOCUMENTS in frontierwork/selfcheck.py; add no document nobody asked for",
    "repo-doc-paths": "a path named in a document exists",
    "repo-doc-commands": "a frontierwork command named in a document exists",
    "repo-doc-rules": "a rule id named in a document exists; `python3 -m frontierwork rules` prints them",
    "repo-entries": "the top level holds only the entries listed in ENTRIES in frontierwork/selfcheck.py",
    "repo-agent-pointer": "CLAUDE.md holds only @AGENTS.md",
    "repo-packages-used": "every package under images/linux/packages/ is named in [metadata].packages of a task; add a package with the first task that needs it and remove it with the last",
    "repo-ci-check": ".github/workflows/check.yml is exactly what `python3 -m frontierwork sync` writes and no other workflow exists; a new check goes into `python3 -m frontierwork check`, not into CI",
    "repo-no-secrets": "no file holds a private key, an access token, an API key or an absolute path under /Users; remove it and rotate the credential",
    "repo-tests": "`python3 -m unittest discover -s tests` passes",
}

_ADMIT = {
    "admit-validate-first": "validate reports no error before a replay",
    "admit-replay-failed": "every run can be replayed and graded",
    "admit-check-crashed": "a check fails through ctx.require or ctx.fail, whatever the submission looks like",
    "admit-idle-passes": "a stage does not pass when nothing was submitted at it",
    "admit-goal-holds-early": "a goal does not hold before the work of its stage is done",
    "admit-preserve-fails-early": "a preserve constraint holds before the work of its stage is done",
    "admit-reference-fails": "the reference result satisfies every constraint at every stage",
    "admit-control-verdict": "a control fails exactly the constraints its expect.toml lists",
    "admit-constraint-never-fails": "some run fails each constraint; add a control that violates this one",
    "admit-package-missing": "the image holds every package the task declares, on this platform",
}

_RECORD = {
    "record-present": "admission.json exists; run `python3 -m frontierwork admit --docker`",
    "record-current": "admission.json matches the task files and the current image; run `python3 -m frontierwork admit --docker` again",
    "record-admitted": "admission.json records a docker or harbor replay with a result for every planned run and stage, and those results judge as admitted",
}

RULES = {
    rule.id: rule
    for rule in (
        _table("task", _TASK)
        + _table("image", _IMAGE)
        + _table("repo", _REPO)
        + _table("admit", _ADMIT)
        + _table("record", _RECORD)
    )
}


def line(rule_id: str, where: str, detail: str = "") -> str:
    rule = RULES[rule_id]
    text = f"ERROR [{rule.id}] {where}: {rule.statement}"
    return f"{text} ({detail})" if detail else text


@dataclass(frozen=True)
class Finding:
    rule: str
    where: str
    detail: str = ""

    def line(self) -> str:
        return line(self.rule, self.where, self.detail)


class Report:
    def __init__(self, base: Path, label: str):
        self.base = Path(base)
        self.label = label
        self.findings: list = []

    def where(self, path) -> str:
        if path is None:
            return self.label
        try:
            return str(Path(path).relative_to(self.base))
        except ValueError:
            return str(path)

    def add(self, rule_id: str, path=None, detail: str = "") -> None:
        self.findings.append(Finding(rule_id, self.where(path), detail))

    def extend(self, other: "Report") -> None:
        self.findings.extend(other.findings)

    @property
    def errors(self) -> list:
        return [f.line() for f in self.findings]

    def ids(self, at=None) -> set:
        return {f.rule for f in self.findings if at is None or f.where == self.where(at)}

    def lines(self) -> list:
        return self.errors
