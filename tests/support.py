from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from frontierwork import replay, spec

EXAMPLE = REPO / "examples" / "vibclean-hum"
IGNORE = shutil.ignore_patterns(*spec.IGNORED_NAMES)


def cli(*args) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-m", "frontierwork", *map(str, args)],
                          cwd=REPO, env=env, capture_output=True, text=True)


def edit(path: Path, old: str, new: str, count: int = 1) -> None:
    source = path.read_text(encoding="utf-8")
    if old not in source:
        raise AssertionError(f"{path.name} does not contain {old!r}")
    path.write_text(source.replace(old, new, count), encoding="utf-8")


def sub(path: Path, pattern: str, new: str, count: int = 1) -> None:
    source, done = re.subn(pattern, new, path.read_text(encoding="utf-8"), count=count)
    if not done:
        raise AssertionError(f"{path.name} has nothing matching {pattern!r}")
    path.write_text(source, encoding="utf-8")


def append(path: Path, tail: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + tail, encoding="utf-8")


def write(path: Path, content: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fw-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def copy_task(self, name: str = "copy") -> Path:
        dest = self.tmp / name / EXAMPLE.name
        shutil.copytree(EXAMPLE, dest, ignore=IGNORE)
        return dest

    def copy_image(self, name: str = "image") -> Path:
        dest = self.tmp / name
        shutil.copytree(spec.IMAGE_DIR, dest, ignore=IGNORE)
        return dest


class TaskCopy(Scratch):
    def setUp(self):
        super().setUp()
        self.task = self.copy_task()


def expected_failures(task: spec.Task, run: replay.Run, stage: str) -> list:
    if run.kind == "nop":
        return [c["id"] for c in task.active(stage) if c["group"] == "goal"]
    if run.kind == "hold":
        return task.introduced(stage, "goal") if stage == run.hold else []
    if run.kind == "control":
        return list(run.control.expect.get(stage) or [])
    return []


def stage_result(task: spec.Task, stage: str, failing) -> dict:
    rows = [
        {"id": c["id"], "passed": c["id"] not in failing, "measured": "ok",
         "error": "" if c["id"] not in failing else "failed", "crashed": False}
        for c in task.active(stage)
    ]
    return {"reward": {"reward": 0.0 if failing else 1.0}, "constraints": rows}


def ideal(task: spec.Task, run: replay.Run) -> dict:
    return {stage: stage_result(task, stage, expected_failures(task, run, stage))
            for stage in task.stages[: run.last + 1]}


def rule_ids(findings: list) -> set:
    return {found["rule"] for found in findings}
