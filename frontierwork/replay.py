from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import image, rules, spec

SOLVE_SH = spec.SCAFFOLD / "solution" / "solve.sh"
IGNORE = shutil.ignore_patterns(*spec.IGNORED_NAMES)


class ReplayError(Exception):
    pass


@dataclass
class Run:
    name: str
    kind: str
    submissions: list = field(default_factory=list)
    control: spec.Control | None = None


def plan_runs(task: spec.Task) -> list:
    reference = [task.path / "solution"]
    runs = [Run("nop", "nop"), Run("reference", "reference", list(reference))]
    for control in task.controls:
        under = reference if control.base == "reference" else []
        runs.append(Run(control.name, "control", under + [control.path], control=control))
    return runs


def replay(task: spec.Task, run: Run, python: str = sys.executable) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"fw-replay-{run.name}-"))
    try:
        workspace = tmp / "workspace"
        shutil.copytree(task.path / "environment" / "workspace", workspace, ignore=IGNORE)
        for submission in run.submissions:
            done = subprocess.run(
                ["bash", str(SOLVE_SH)],
                env={**os.environ, "FW_SUBMISSION": str(submission), "FW_WORKSPACE": str(workspace)},
                capture_output=True, text=True,
            )
            if done.returncode != 0:
                raise ReplayError(f"applying {submission.relative_to(task.path)} failed: {done.stderr.strip()}")
        tests = tmp / "tests"
        shutil.copytree(task.path / "tests", tests, ignore=IGNORE)
        log = tmp / "log"
        env = {**os.environ, "FW_WORKSPACE": str(workspace), "FW_TESTS": str(tests),
               "FW_LOG_DIR": str(log), "FW_PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "PYTHONDONTWRITEBYTECODE": "1"}
        graded = subprocess.run([python, "-I", "-S", str(tests / "grade.py")], env=env, capture_output=True, text=True)
        if graded.returncode != 0:
            raise ReplayError(f"the grader itself failed (exit {graded.returncode}): {graded.stderr.strip()}")
        return json.loads((log / "constraints.json").read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def finding(rule_id: str, where: str, detail: str = "") -> dict:
    return {"rule": rule_id, "where": where, "detail": detail}


def _failing(result: dict) -> list:
    return sorted(c["id"] for c in result["constraints"] if not c["passed"])


def _root_failing(result: dict) -> list:
    return sorted(c["id"] for c in result["constraints"] if not c["passed"] and c.get("status") != "blocked")


def judge(task: spec.Task, run: Run, result: dict) -> list:
    problems = []

    def add(rule_id, detail=""):
        problems.append(finding(rule_id, run.name, detail))

    for c in result["constraints"]:
        if c.get("crashed"):
            add("admit-check-crashed", f"{c['id']}: {c['error']}")
    failing = _failing(result)
    if run.kind == "nop":
        if not failing:
            add("admit-idle-passes")
        for c in task.constraints:
            if c.get("group") == "goal" and c.get("id") not in failing:
                add("admit-goal-holds-idle", str(c.get("id")))
            if c.get("group") == "preserve" and c.get("id") in failing:
                add("admit-preserve-fails-idle", str(c.get("id")))
    elif run.kind == "reference":
        if failing:
            add("admit-reference-fails", ", ".join(failing))
    else:
        want = sorted(run.control.fails)
        if want != failing:
            add("admit-control-verdict",
                f"expected {', '.join(want) or 'nothing'}; failed {', '.join(failing) or 'nothing'}")
    return problems


def _row(result: dict) -> dict:
    rows = []
    for c in result["constraints"]:
        item = {"id": c["id"], "passed": c["passed"], "detail": c["measured"] if c["passed"] else c["error"]}
        if c.get("status") == "blocked":
            item["status"] = "blocked"
        rows.append(item)
    return {"reward": result["reward"]["reward"], "constraints": rows}


def admit_results(task: spec.Task, result_of) -> dict:
    report = {"task": task.task_id, "runs": [], "problems": []}
    ever_failed = set()
    incomplete = False
    for run in plan_runs(task):
        try:
            result = result_of(run)
        except ReplayError as exc:
            report["runs"].append({"run": run.name, "kind": run.kind, "reward": None, "constraints": []})
            report["problems"].append(finding("admit-replay-failed", run.name, str(exc)))
            incomplete = True
            continue
        ever_failed.update(_root_failing(result))
        report["runs"].append({"run": run.name, "kind": run.kind, **_row(result)})
        report["problems"].extend(judge(task, run, result))
    for c in ([] if incomplete else task.constraints):
        if c.get("id") not in ever_failed:
            report["problems"].append(finding("admit-constraint-never-fails", task.task_id, str(c.get("id"))))
    report["admitted"] = not report["problems"]
    return report


def refused(task_id: str, problems: list) -> dict:
    return {"task": task_id, "runs": [], "problems": problems, "admitted": False}


def without_packages(report: dict, missing: list) -> dict:
    if missing:
        report["problems"].append(finding("admit-package-missing", report["task"], ", ".join(missing)))
        report["admitted"] = False
    return report


def admit(task_dir: Path, python: str = sys.executable) -> dict:
    task = spec.load_task(Path(task_dir))
    return admit_results(task, lambda run: replay(task, run, python))


READY_WAIT = 90
READY_EXIT = 97


def hooks_failure(tag: str) -> str:
    wait = f"timeout {READY_WAIT} bash -c 'until {spec.READY_COMMAND}; do sleep 1; done' || exit {READY_EXIT}"
    done = subprocess.run(["docker", "run", "--rm", "--network", "none", tag, "bash", "-c", wait],
                          capture_output=True, text=True)
    if done.returncode == 0:
        return ""
    stage = "ready.sh did not succeed" if done.returncode == READY_EXIT else "setup.sh failed"
    return f"{stage} (exit {done.returncode}): {(done.stderr or done.stdout).strip()[-500:]}"


GRADE_SCRIPT = (
    "until [ -s /run/fw-baseline ]; do sleep 0.2; done; "
    "mkdir -p /logs/verifier; "
    "(/tests/test.sh) > /logs/verifier/test-stdout.txt 2>&1; "
    "test -s /logs/verifier/reward.json || exit 98; "
    "kill -0 1 || exit 99"
)


def grading_failure(tag: str, tests_dir: Path) -> str:
    name = f"{tag}-grading"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
    started = subprocess.run(
        ["docker", "run", "-d", "--name", name, "--network", "none", tag, "sh", "-c", "sleep infinity"],
        capture_output=True, text=True)
    if started.returncode != 0:
        return f"grading container did not start: {started.stderr.strip()[-500:]}"
    try:
        copied = subprocess.run(["docker", "cp", str(tests_dir), f"{name}:/tests"], capture_output=True, text=True)
        if copied.returncode != 0:
            return f"tests could not be copied into the grading container: {copied.stderr.strip()[-500:]}"
        done = subprocess.run(["docker", "exec", name, "bash", "-c", GRADE_SCRIPT],
                              capture_output=True, text=True, timeout=READY_WAIT)
    except subprocess.TimeoutExpired:
        return "grading did not finish within 90 seconds"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)
    if done.returncode == 0:
        return ""
    stage = {98: "test.sh wrote no reward", 99: "test.sh stopped the main process", 137: "test.sh stopped the main process"}.get(
        done.returncode, "grading failed")
    return f"{stage} (exit {done.returncode}): {(done.stderr or done.stdout).strip()[-500:]}"


def with_hooks(report: dict, failure: str) -> dict:
    if failure:
        report["problems"].append(finding("admit-hooks-replay", report["task"], failure))
        report["admitted"] = False
    return report


def admit_in_docker(task_dir: Path) -> dict:
    task_dir = Path(task_dir).resolve()
    task = spec.load_task(task_dir)
    tag = f"frontierwork-admit-{task_dir.name}"
    try:
        image_name = image.ensure(package_ids=task.packages)
        missing = image.lacks(image_name, task.packages)
    except image.ImageError as exc:
        raise ReplayError(str(exc))
    from_img = image.dockerfile_image(task_dir)
    if from_img != image_name:
        flag = "--upgrade-image " if from_img in image.LEGACY_IMAGES else ""
        raise ReplayError(f"environment/Dockerfile uses {from_img}; run `python3 -m frontierwork sync {flag}{task_dir}` first")
    build = subprocess.run(["docker", "build", "-q", "-t", tag, str(task_dir / "environment")],
                           capture_output=True, text=True)
    if build.returncode != 0:
        raise ReplayError(f"docker build failed: {build.stderr.strip()[-2000:]}")
    hooked = any((task_dir / "environment" / name).is_file() for name in spec.ENVIRONMENT_HOOKS)
    failure = (hooks_failure(tag) if hooked else "") or grading_failure(tag, task_dir / "tests")
    inside = f"/frontierwork-tasks/{task_dir.name}"
    done = subprocess.run(
        ["docker", "run", "--rm", "--network", "none",
         "-v", f"{spec.REPO_ROOT / 'frontierwork'}:/opt/frontierwork/frontierwork:ro",
         "-v", f"{spec.SCAFFOLD}:/opt/frontierwork/skills/package-task/scaffold:ro",
         "-v", f"{spec.IMAGE_DIR}:/opt/frontierwork/images/linux:ro",
         "-v", f"{task_dir}:{inside}:ro",
         "-e", "PYTHONPATH=/opt/frontierwork",
         "-e", "PYTHONDONTWRITEBYTECODE=1",
         "-e", "FRONTIERWORK_DATA=/tmp/fw-admit-cache",
         "-w", "/",
         tag, "python3", "-m", "frontierwork", "admit", "--json", inside],
        capture_output=True, text=True,
    )
    try:
        report = json.loads(done.stdout)[0]
    except (ValueError, IndexError, KeyError):
        raise ReplayError(f"replay inside the image failed (exit {done.returncode}): "
                          f"{(done.stderr or done.stdout).strip()[-2000:]}")
    return with_hooks(without_packages(report, missing), failure)


def admit_from_harbor(task_dir: Path, job_dirs) -> dict:
    task = spec.load_task(Path(task_dir))
    name = f"{spec.ORG}/{task.task_id}"
    found = {}
    for job in job_dirs:
        for result_file in sorted(Path(job).glob("*/result.json")):
            try:
                result = json.loads(result_file.read_text(encoding="utf-8"))
                task_name = result["task_name"]
                agent = (result.get("agent_info") or {}).get("name")
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if task_name == name and agent in ("nop", "oracle"):
                run_name = "nop" if agent == "nop" else "reference"
            elif task_name.startswith(name + "-as-") and agent == "oracle":
                run_name = task_name[len(name) + 4:]
            else:
                continue
            found[run_name] = (result_file.parent, result)

    def result_of(run):
        if run.name not in found:
            raise ReplayError("no Harbor trial found for this run")
        trial, result = found[run.name]
        if result.get("exception_info"):
            raise ReplayError(f"the Harbor trial raised {result['exception_info']}")
        path = trial / "verifier" / "constraints.json"
        if not path.is_file():
            raise ReplayError("the verifier left no constraints.json")
        return json.loads(path.read_text(encoding="utf-8"))

    return admit_results(task, result_of)


def format_report(report: dict) -> str:
    lines = [report["task"]]
    width = max((len(r["run"]) for r in report["runs"]), default=4)
    for run in report["runs"]:
        verdict = "pass" if run["reward"] == 1 else "fail"
        fails = ", ".join(c["id"] for c in run["constraints"] if not c["passed"]) or "-"
        lines.append(f"  {run['run']:<{width}}  {verdict}  {fails}")
    for found in report["problems"]:
        lines.append(rules.line(found["rule"], found["where"], found["detail"]))
    lines.append("admitted" if report["admitted"] else "NOT admitted")
    return "\n".join(lines)
