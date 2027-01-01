from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import EXAMPLE, IGNORE, Scratch, append, cli, edit, graded, ideal, rule_ids, sub, write

from frontierwork import agents, credits, data, image, record, replay, rules, selfcheck, spec, sync, validate

TOML = "task.toml"
CONSTRAINTS = "tests/constraints.toml"
CHECKS = "tests/checks.py"
MESSAGE = "instruction.md"
NEAR = "controls/near-miss-80/expect.toml"
ALT = "controls/alt-notch/expect.toml"


def renamed(task: Path) -> Path:
    return task.rename(task.with_name("Vib_Clean"))


def under_tasks(task: Path) -> Path:
    home = task.parent / "tasks"
    home.mkdir()
    return task.rename(home / task.name)


def move(source: Path, target: Path) -> None:
    source.rename(target)


def only_alternative(task: Path) -> None:
    for control in (task / "controls").iterdir():
        if control.name != "alt-notch":
            shutil.rmtree(control)


def hook(task: Path, name: str, body: str = "#!/bin/bash\nexit 0\n", mode: int = 0o755) -> None:
    path = task / "environment" / name
    write(path, body)
    path.chmod(mode)


def lone_hook(task: Path) -> None:
    hook(task, "setup.sh")


def loose_hook(task: Path) -> None:
    hook(task, "setup.sh", mode=0o644)
    hook(task, "ready.sh")


def grading_hook(task: Path) -> None:
    hook(task, "setup.sh", "#!/bin/bash\ncp /tests/constraints.toml /root/code/vibclean/x\n")
    hook(task, "ready.sh")


def evaluation_hook(task: Path) -> None:
    hook(task, "setup.sh", "#!/bin/bash\nstart-simulated-service\n")
    hook(task, "ready.sh")


def undeclared_ready(task: Path) -> None:
    hook(task, "setup.sh")
    hook(task, "ready.sh")


def manifested(task: Path) -> None:
    data.write_manifest(task, data.describe(task))


def data_drift(task: Path) -> None:
    manifested(task)
    write(task / "environment/workspace/notes.txt", "added\n")


def data_unignored(task: Path) -> None:
    manifested(task)
    (task / spec.DATA_IGNORE).unlink()


TASK = {
    "config-name": lambda t: edit(t / TOML, '"frontierwork/vibclean-hum"', '"frontierwork/other"'),
    "config-directory-name": renamed,
    "config-description": lambda t: sub(t / TOML, r"(?m)^description = .*$", 'description = ""'),
    "config-no-artifacts": lambda t: edit(t / TOML, 'schema_version = "1.4"',
                                          'schema_version = "1.4"\nartifacts = ["/root/code/vibclean"]'),
    "config-single-step": lambda t: append(t / TOML, '\n[[steps]]\nname = "extra"\n'),
    "config-verifier-shared": lambda t: edit(t / TOML, 'environment_mode = "shared"', 'environment_mode = "separate"'),
    "config-workdir": lambda t: edit(t / TOML, 'workdir = "code/vibclean"', 'workdir = "/home/ann/vibclean"'),
    "config-field": lambda t: edit(t / TOML, 'field = "vibration signal processing"', 'field = ""'),
    "config-origin": lambda t: edit(t / TOML, 'origin = "research"', 'origin = "hobby"'),
    "config-interface": lambda t: edit(t / TOML, 'interface = "shell"', 'interface = "voice"'),
    "config-difficulty": lambda t: edit(t / TOML, 'difficulty = "hours"', 'difficulty = "months"'),
    "config-toolchain": lambda t: sub(t / TOML, r"(?m)^toolchain = .*$", 'toolchain = ""'),
    "config-release": lambda t: edit(t / TOML, 'release = "format-example"', 'release = "draft"'),
    "config-release-directory": under_tasks,
    "config-packages": lambda t: edit(t / TOML, "packages = []", 'packages = ["nosuch-1.0"]'),
    "env-workspace": lambda t: shutil.rmtree(t / "environment/workspace"),
    "env-no-tests-image": lambda t: write(t / "tests/Dockerfile"),
    "env-entries": lambda t: write(t / "environment/notes.txt"),
    "env-hooks-pair": lone_hook,
    "env-hooks-executable": loose_hook,
    "env-hooks-no-grading": grading_hook,
    "env-hooks-neutral-names": evaluation_hook,
    "config-healthcheck": undeclared_ready,
    "config-credits": lambda t: append(t / TOML, '\n[metadata.credits]\ntrack = "invalid"\n'),
    "config-agent-user": lambda t: edit(t / TOML, "[agent]\n", '[agent]\nuser = "agent"\n'),
    "request-message": lambda t: write(t / MESSAGE, ""),
    "request-message-grading": lambda t: append(t / MESSAGE, "\nRun /tests/grade.py to check.\n"),
    "request-message-procedure": lambda t: append(t / MESSAGE, "\n1. a\n2. b\n3. c\n"),
    "request-reference": lambda t: shutil.rmtree(t / "solution/files"),
    "constraint-file": lambda t: (t / CHECKS).unlink(),
    "constraint-checks-parse": lambda t: append(t / CHECKS, "\ndef (:\n"),
    "constraint-checks-workspace": lambda t: append(t / CHECKS, '\nROOT = "/root/code/vibclean"\n'),
    "constraint-goal": lambda t: edit(t / CONSTRAINTS, 'group = "goal"', 'group = "valid"', -1),
    "constraint-id": lambda t: edit(t / CONSTRAINTS, 'id = "hum-removed"', 'id = "Hum_Removed"'),
    "constraint-group": lambda t: edit(t / CONSTRAINTS, 'group = "goal"', 'group = "aim"'),
    "constraint-source": lambda t: edit(t / CONSTRAINTS, 'source = "request"', 'source = "guess"'),
    "constraint-text": lambda t: sub(t / CONSTRAINTS, r"(?m)^statement = .*$", 'statement = ""'),
    "constraint-evidence-visible": lambda t: edit(t / CONSTRAINTS, 'normally read to."',
                                                  'normally read to; controls/alt-notch stays within 1 %."'),
    "constraint-check-function": lambda t: edit(t / CONSTRAINTS, 'check = "detrend_kept"',
                                                'check = "missing_fn"'),
    "constraint-args": lambda t: edit(t / CONSTRAINTS, "args = { max_g = 0.02 }", 'args = "max_g"'),
    "constraint-goal-source": lambda t: edit(t / CONSTRAINTS, 'source = "request"', 'source = "field"'),
    "constraint-preserve": lambda t: edit(t / CONSTRAINTS, 'group = "preserve"', 'group = "valid"', -1),
    "constraint-valid": lambda t: edit(t / CONSTRAINTS, 'group = "valid"', 'group = "preserve"', -1),
    "control-name": lambda t: move(t / "controls/alt-notch", t / "controls/nop"),
    "control-expect-file": lambda t: (t / NEAR).unlink(),
    "control-kind": lambda t: edit(t / NEAR, 'kind = "near-miss"', 'kind = "guess"'),
    "control-base": lambda t: edit(t / NEAR, 'base = "reference"', 'base = "main"'),
    "control-note": lambda t: sub(t / NEAR, r"(?m)^note = .*$", 'note = ""'),
    "control-submission": lambda t: shutil.rmtree(t / "controls/near-miss-80/files"),
    "control-expect-fails": lambda t: edit(t / NEAR, 'fails = ["hum-removed"]', 'fails = ["no-such-id"]'),
    "control-alternative-complete": lambda t: edit(t / ALT, 'base = "none"', 'base = "reference"'),
    "control-wrong-fails": lambda t: edit(t / NEAR, 'fails = ["hum-removed"]', "fails = []"),
    "control-kind-group": lambda t: edit(t / NEAR, 'kind = "near-miss"', 'kind = "degenerate"'),
    "control-alternative": lambda t: shutil.rmtree(t / "controls/alt-notch"),
    "control-wrong": only_alternative,
    "layout-readme": lambda t: edit(t / "README.md", "## Origin", "## Source"),
    "layout-no-symlinks": lambda t: (t / "tests/link.py").symlink_to(t / CHECKS),
    "layout-no-bytecode": lambda t: write(t / "tests/checks.pyc"),
    "layout-placeholders": lambda t: append(t / "README.md", "\n__TODO__\n"),
    "layout-entries": lambda t: write(t / "notes.txt"),
    "layout-generated": lambda t: append(t / "tests/grade.py", "\nEXTRA = 1\n"),
    "layout-card-tables": lambda t: edit(t / "README.md", "| `hum-removed` | goal |", "| `hum-removed` | valid |"),
    "layout-readable": lambda t: write(t / TOML, "[task\n"),
    "data-manifest": lambda t: write(t / spec.DATA, "{"),
    "data-current": data_drift,
    "data-ignore": data_unignored,
    "layout-no-comments": lambda t: write(t / TOML, "# note\n" + (t / TOML).read_text(encoding="utf-8")),
}

DOCKERFILE = "Dockerfile"
PACKAGE = "packages/mousepad-0.6.1"
END = "WORKDIR /root\n"

IMAGE = {
    "image-from-digest": lambda d: sub(d / DOCKERFILE, r"@sha256:[0-9a-f]{64}", ""),
    "image-apt-snapshot": lambda d: sub(d / DOCKERFILE, r"(?m)^ARG APT_SNAPSHOT=.*\n", ""),
    "image-apt-mirror": lambda d: edit(d / DOCKERFILE, "ARG APT_MIRROR=\n", "ARG APT_MIRROR=mirrors.example.org\n"),
    "image-apt-pinned": lambda d: append(d / PACKAGE / "install.sh", "\napt-get install -y vim\n"),
    "image-pip-pinned": lambda d: edit(d / DOCKERFILE, END, "RUN pip install requests\n\n" + END),
    "image-no-fetch": lambda d: edit(d / DOCKERFILE, END, "RUN curl -O https://example.org/x\n\n" + END),
    "image-workdir": lambda d: append(d / DOCKERFILE, "RUN true\n"),
    "package-name": lambda d: move(d / PACKAGE, d / "packages/Mousepad"),
    "package-manifest": lambda d: sub(d / PACKAGE / "package.toml", r"(?m)^description = .*$",
                                      'description = ""'),
    "package-install": lambda d: (d / PACKAGE / "verify.sh").unlink(),
    "package-download": lambda d: append(d / PACKAGE / "package.toml",
                                         '\n[[download]]\nurl = "http://example.org/y"\nsha256 = "zz"\n'),
    "package-provides-unique": lambda d: shutil.copytree(d / PACKAGE, d / "packages/mousepad-0.6.2"),
    "package-entries": lambda d: write(d / PACKAGE / "notes.txt"),
}

REPO = {
    "repo-no-comments": lambda r: write(r / "frontierwork/tool.py", "# c\nVALUE = 1\n"),
    "repo-stdlib-only": lambda r: write(r / "frontierwork/tool.py", "import numpy\n"),
    "repo-documents": lambda r: write(r / "NOTES.md"),
    "repo-doc-paths": lambda r: append(r / "README.md", "\nSee `frontierwork/missing.py`.\n"),
    "repo-doc-commands": lambda r: append(r / "README.md", "\nRun `python3 -m frontierwork base`.\n"),
    "repo-doc-rules": lambda r: append(r / "README.md", "\nSee `config-nonexistent`.\n"),
    "repo-entries": lambda r: (r / "scratch").mkdir(),
    "repo-local-ignored": lambda r: edit(r / selfcheck.IGNORE, "/cache/\n", ""),
    "repo-agent-pointer": lambda r: write(r / "CLAUDE.md", "Read the code.\n"),
    "repo-packages-used": lambda r: (r / "images/linux/packages/tool-1.0").mkdir(parents=True),
    "repo-agents-described": lambda r: sub(r / agents.SOURCES, r"\{version\}", "1.2.3"),
    "repo-ci-check": lambda r: append(r / ".github/workflows/check.yml", "  - run: pytest\n"),
    "repo-rubrics-valid": lambda r: write(r / "rubrics/bad.toml", '[[criteria]]\nname = ""\n'),
    "repo-contributors": lambda r: write(r / credits.REGISTRY, 'schema_version = 1\nproject = "Demo"\nfreeze_date = "2027-01-31"\n[people.a]\nname = "A"\naffiliations = ["none"]\n'),
    "repo-contributors-doc": lambda r: append(r / credits.DOC, "\nedited\n"),
    "repo-unique-task-ids": lambda r: (
        shutil.copytree(EXAMPLE, r / "tasks" / EXAMPLE.name, ignore=IGNORE),
        shutil.copytree(EXAMPLE, r / "lite" / EXAMPLE.name, ignore=IGNORE),
    ),
    "repo-no-secrets": lambda r: write(r / "frontierwork/key.txt", "AKIA" + "A" * 16 + "\n"),
    "repo-tests": lambda r: write(r / "tests/test_bad.py",
                                  "import unittest\n\n\nclass Bad(unittest.TestCase):\n"
                                  "    def test_bad(self):\n        self.fail()\n"),
}


def fail(results: dict, failing: list, task: spec.Task) -> None:
    results.clear()
    results.update(graded(task, failing))


def crash(results: dict) -> None:
    row = results["constraints"][0]
    row.update(passed=False, crashed=True, error="boom")


ADMIT = {
    "admit-check-crashed": ("reference", lambda task, results: crash(results)),
    "admit-idle-passes": ("nop", lambda task, results: fail(results, [], task)),
    "admit-goal-holds-idle": ("nop", lambda task, results: fail(results, ["detrend-kept"], task)),
    "admit-preserve-fails-idle": (
        "nop", lambda task, results: fail(results, ["hum-removed", "detrend-kept"], task)),
    "admit-reference-fails": ("reference", lambda task, results: fail(results, ["hum-removed"], task)),
    "admit-control-verdict": ("near-miss-80", lambda task, results: fail(results, [], task)),
    "admit-constraint-never-fails": (
        "no-detrend", lambda task, results: fail(results, ["existing-tests-pass"], task)),
}


def refuse(task, results):
    raise replay.ReplayError("cannot replay")


ADMIT["admit-replay-failed"] = ("reference", refuse)
ADMIT_OTHER = ("admit-validate-first", "admit-package-missing", "admit-hooks-replay")
RECORD = ("record-present", "record-current", "record-admitted")


class TaskRules(Scratch):
    def test_the_example_breaks_no_rule(self):
        self.assertEqual(validate.validate(self.copy_task()).errors, [])

    def test_each_rule_refuses_its_mutation(self):
        for rule_id, mutate in TASK.items():
            with self.subTest(rule=rule_id):
                task = self.copy_task(rule_id)
                task = mutate(task) or task
                self.assertIn(rule_id, validate.validate(task).ids())

    def test_the_card_headings_keep_their_order(self):
        task = self.copy_task()
        for old, new in (("## Origin", "## Held"), ("## Request", "## Origin"), ("## Held", "## Request")):
            edit(task / "README.md", old, new)
        self.assertEqual(validate.validate(task).ids(), {"layout-readme"})

    def test_evidence_may_name_a_directory_the_working_directory_holds(self):
        task = self.copy_task()
        write(task / "environment/workspace/controls/pid.py", "GAIN = 1.0\n")
        edit(task / CONSTRAINTS, 'normally read to."', 'normally read to; see controls/pid.py."')
        self.assertNotIn("constraint-evidence-visible", validate.validate(task).ids())

    def test_a_control_adds_no_comment_of_its_own(self):
        task = self.copy_task()
        changed = task / "controls/near-miss-80/files/vibclean/hum.py"
        append(changed, "\n# eighty percent\n")
        self.assertEqual(validate.validate(task).ids(at=changed), {"layout-no-comments"})

    def test_an_agent_user_needs_the_account_it_names(self):
        task = self.copy_task()
        edit(task / TOML, "[agent]\n", '[agent]\nuser = "agent"\n')
        hook(task, "setup.sh", "#!/bin/bash\nid agent >/dev/null 2>&1 || useradd -m -s /bin/bash agent\n")
        self.assertNotIn("config-agent-user", validate.validate(task).ids())
        edit(task / TOML, 'user = "agent"', 'user = "ann"')
        self.assertIn("config-agent-user", validate.validate(task).ids())

    def test_lite_directory_release_rules_and_hash_invariance(self):
        task = self.copy_task("lite-check")
        tasks_dir = task.parent / "tasks"
        lite_dir = task.parent / "lite"
        tasks_dir.mkdir()
        lite_dir.mkdir()
        in_tasks = task.rename(tasks_dir / task.name)
        edit(in_tasks / TOML, 'release = "format-example"', 'release = "candidate"')
        self.assertEqual(validate.validate(in_tasks).errors, [])
        before_hash = record.content_hash(in_tasks)

        edit(in_tasks / TOML, 'release = "candidate"', 'release = "lite"')
        self.assertEqual(validate.validate(in_tasks).ids(), {"config-release-directory"})

        in_lite = in_tasks.rename(lite_dir / in_tasks.name)
        self.assertEqual(validate.validate(in_lite).errors, [])
        self.assertEqual(record.content_hash(in_lite), before_hash)

        edit(in_lite / TOML, 'release = "lite"', 'release = "admitted"')
        self.assertEqual(validate.validate(in_lite).ids(), {"config-release-directory"})


class ImageRules(Scratch):
    def found(self, image_dir: Path) -> set:
        report = rules.Report(image_dir, ".")
        image.check(report, image_dir)
        return report.ids()

    def test_the_image_breaks_no_rule(self):
        self.assertEqual(self.found(self.copy_image()), set())

    def test_each_rule_refuses_its_mutation(self):
        for rule_id, mutate in IMAGE.items():
            with self.subTest(rule=rule_id):
                image_dir = self.copy_image(rule_id)
                mutate(image_dir)
                self.assertIn(rule_id, self.found(image_dir))


class RepoRules(Scratch):
    def root(self, name: str) -> Path:
        root = self.tmp / name
        write(root / "CLAUDE.md", "@AGENTS.md\n")
        write(root / "AGENTS.md", "Run `python3 -m frontierwork check`.\n")
        write(root / "README.md", "The tooling is `frontierwork/tool.py`; see `config-name`.\n")
        write(root / "frontierwork/tool.py", "import json\n")
        write(root / sync.WORKFLOW, sync.WORKFLOW_TEXT)
        write(root / selfcheck.IGNORE, "".join(f"/{name}/\n" for name in selfcheck.LOCAL))
        write(root / agents.SOURCES, (spec.REPO_ROOT / agents.SOURCES).read_text(encoding="utf-8"))
        write(
            root / credits.REGISTRY,
            'schema_version = 1\nproject = "Demo"\nfreeze_date = "2027-01-31"\n\n'
            '[people.lead]\nname = "Lead One"\ngithub = "lead-one"\n'
            'affiliations = ["Demo University"]\ntier_override = "lead"\nroles = ["maintainer"]\n',
        )
        sync.sync_contributors(root)
        write(root / "tests/test_ok.py",
              "import unittest\n\n\nclass Ok(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        return root

    def found(self, root: Path) -> set:
        report = rules.Report(root, ".")
        selfcheck.check(report, root, ("check", "sync", "credits"))
        selfcheck.check_tests(report, root)
        return report.ids()

    def test_a_small_repository_breaks_no_rule(self):
        self.assertEqual(self.found(self.root("clean")), set())

    def test_each_rule_refuses_its_mutation(self):
        for rule_id, mutate in REPO.items():
            with self.subTest(rule=rule_id):
                root = self.root(rule_id)
                mutate(root)
                self.assertIn(rule_id, self.found(root))

    def test_the_workflow_is_compared_whole(self):
        for name, change in (
            ("continue", lambda r: edit(r / sync.WORKFLOW, "      - run:", "      - continue-on-error: true\n        run:")),
            ("skipped", lambda r: edit(r / sync.WORKFLOW, "      - run:", "      - if: false\n        run:")),
            ("second", lambda r: write(r / ".github/workflows/other.yml", "name: other\n")),
            ("missing", lambda r: (r / sync.WORKFLOW).unlink()),
        ):
            with self.subTest(change=name):
                root = self.root("ci-" + name)
                change(root)
                self.assertIn("repo-ci-check", self.found(root))

    def test_sync_rewrites_the_workflow(self):
        root = self.root("ci-sync")
        write(root / sync.WORKFLOW, "name: edited\n")
        self.assertTrue(sync.sync_workflow(root))
        self.assertFalse(sync.sync_workflow(root))
        self.assertEqual(self.found(root), set())

    def test_no_secrets_catches_hf_token(self):
        root = self.root("hf-secret")
        write(root / "frontierwork/token.txt", "hf_" + "A" * 24 + "\n")
        self.assertIn("repo-no-secrets", self.found(root))

    def test_doc_paths_ignores_pycache_and_external_data(self):
        root = self.root("doc-untracked")
        write(root / "tests/__pycache__/x.pyc", "")
        append(root / "README.md", "\nSee `tests/__pycache__/`.\n")
        self.assertIn("repo-doc-paths", self.found(root))

        root2 = self.root("doc-external")
        task = root2 / "tasks/demo"
        shutil.copytree(spec.REPO_ROOT / "examples/vibclean-hum", task)
        write(task / "tests/data/fixture_only_in_hf.py", "X = 1\n")
        data.write_manifest(task, data.describe(task))
        append(root2 / "README.md", "\nSee `tests/data/fixture_only_in_hf.py`.\n")
        self.assertIn("repo-doc-paths", self.found(root2))


class AdmitRules(Scratch):
    def setUp(self):
        super().setUp()
        self.path = self.copy_task()
        self.task = spec.load_task(self.path)

    def report(self, target: str = "", change=None) -> dict:
        def results_of(run):
            results = ideal(self.task, run)
            if run.name == target:
                change(self.task, results)
            return results
        return replay.admit_results(self.task, results_of)

    def test_expected_results_are_admitted(self):
        report = self.report()
        self.assertEqual(report["problems"], [])
        self.assertTrue(report["admitted"])

    def test_each_rule_refuses_its_mutation(self):
        for rule_id, (target, change) in ADMIT.items():
            with self.subTest(rule=rule_id):
                report = self.report(target, change)
                self.assertIn(rule_id, rule_ids(report["problems"]))
                self.assertEqual(report["admitted"], not report["problems"])

    def test_admit_validates_first(self):
        shutil.rmtree(self.path / "controls")
        done = cli("admit", "--json", self.path)
        self.assertEqual(done.returncode, 1, done.stderr)
        report = json.loads(done.stdout)[0]
        self.assertIn("admit-validate-first", rule_ids(report["problems"]))
        self.assertIn("control-alternative", rule_ids(report["problems"]))
        self.assertEqual(report["runs"], [])

    def test_a_missing_package_refuses_the_task(self):
        report = replay.without_packages(self.report(), [])
        self.assertTrue(report["admitted"])
        report = replay.without_packages(report, ["x-1"])
        self.assertIn("admit-package-missing", rule_ids(report["problems"]))
        self.assertFalse(report["admitted"])

    def test_failing_hooks_refuse_the_task(self):
        report = replay.with_hooks(self.report(), "")
        self.assertTrue(report["admitted"])
        report = replay.with_hooks(report, "ready.sh did not succeed (exit 97): ")
        self.assertIn("admit-hooks-replay", rule_ids(report["problems"]))
        self.assertFalse(report["admitted"])

    def test_blocked_constraint_does_not_satisfy_never_fails(self):
        def block_detrend(_task, results):
            for row in results["constraints"]:
                if row["id"] == "detrend-kept":
                    row["status"] = "blocked"

        report = self.report("no-detrend", block_detrend)
        self.assertIn("admit-constraint-never-fails", rule_ids(report["problems"]))
        self.assertFalse(report["admitted"])
        record.write(self.path, record.build(self.path, "docker", "img", "linux/arm64", {**report, "admitted": True, "problems": []}))
        checked = rules.Report(self.path.parent, self.path.name)
        record.check(checked, self.path, "img")
        self.assertIn("record-admitted", checked.ids())

    def test_grading_replay_catches_an_early_baseline(self):
        if shutil.which("docker") is None:
            self.skipTest("docker is not available")
        entry = self.path / "environment" / "entrypoint.sh"
        base = (entry.parent / "Dockerfile").read_text().split()[1]
        if subprocess.run(["docker", "image", "inspect", base], capture_output=True).returncode != 0:
            self.skipTest("the shared image is not built; run python3 -m frontierwork image")
        sound = entry.read_text()
        start = sound.index("(\n    while")
        end = sound.index('exec "$@"')
        early = sound[:start] + "ps -eo pid= | tr -d ' ' > /run/fw-baseline\n" + sound[end:]
        for name, body, passes in (("sound", sound, True), ("early", early, False)):
            with self.subTest(entrypoint=name):
                entry.write_text(body)
                tag = f"fw-test-grading-{name}"
                built = subprocess.run(["docker", "build", "-q", "-t", tag, str(entry.parent)],
                                       capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                try:
                    failure = replay.grading_failure(tag, self.path / "tests")
                finally:
                    subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)
                self.assertEqual(failure == "", passes, failure)


class RecordRules(Scratch):
    def setUp(self):
        super().setUp()
        self.task = self.copy_task()
        task = spec.load_task(self.task)
        self.result = replay.admit_results(task, lambda run: ideal(task, run))
        self.save()

    def save(self, mode: str = "docker", **changes) -> None:
        record.write(self.task, record.build(self.task, mode, "img", "linux/arm64", {**self.result, **changes}))

    def found(self, image_name: str = "img") -> set:
        report = rules.Report(self.task.parent, self.task.name)
        record.check(report, self.task, image_name)
        return report.ids()

    def test_a_fresh_record_breaks_no_rule(self):
        self.assertEqual(self.found(), set())

    def test_record_present(self):
        (self.task / spec.RECORD).unlink()
        self.assertEqual(self.found(), {"record-present"})

    def test_record_current(self):
        self.assertEqual(self.found("other"), {"record-current"})
        append(self.task / "README.md", "\nmore\n")
        edit(self.task / TOML, 'difficulty = "hours"', 'difficulty = "days"')
        self.assertEqual(self.found(), set())
        append(self.task / "instruction.md", "\nmore\n")
        self.assertEqual(self.found(), {"record-current"})
        write(self.task / spec.RECORD, "{")
        self.assertEqual(self.found(), {"record-current"})

    def test_record_admitted(self):
        self.save(admitted=False)
        self.assertEqual(self.found(), {"record-admitted"})
        self.save(mode="host")
        self.assertEqual(self.found(), {"record-admitted"})

    def test_record_admitted_reads_the_recorded_runs(self):
        self.assertEqual(self.found(), set())
        self.save(runs=[])
        self.assertEqual(self.found(), {"record-admitted"})
        self.save(runs=self.result["runs"][:-1])
        self.assertEqual(self.found(), {"record-admitted"})
        runs = json.loads(json.dumps(self.result["runs"]))
        reference = next(row for row in runs if row["run"] == "reference")
        reference["constraints"][0]["passed"] = False
        self.save(runs=runs)
        self.assertEqual(self.found(), {"record-admitted"})

    def test_legacy_image_pair_passes_until_task_changes(self):
        legacy = sorted(image.LEGACY_IMAGES)[0]
        dockerfile = self.task / "environment/Dockerfile"
        current_from = image.dockerfile_image(self.task)
        edit(dockerfile, current_from, legacy)
        record.write(self.task, record.build(self.task, "docker", legacy, "linux/arm64", self.result))
        self.assertTrue(record.is_legacy_admitted(self.task))
        self.assertEqual(sync.stale(self.task), [])
        self.assertEqual(validate.validate(self.task).errors, [])
        self.assertEqual(self.found(image.for_task(self.task)), set())
        self.assertEqual(sync.sync(self.task), [])

        append(self.task / "README.md", "\nnote\n")
        self.assertTrue(record.is_legacy_admitted(self.task))
        self.assertEqual(self.found(image.for_task(self.task)), set())

        edit(self.task / "instruction.md", "\n", "\nextra\n")
        self.assertFalse(record.is_legacy_admitted(self.task))
        self.assertIn("environment/Dockerfile", sync.stale(self.task))
        self.assertEqual(self.found(image.for_task(self.task)), {"record-current"})

        self.task = self.copy_task("legacy-upgrade")
        edit(self.task / "environment/Dockerfile", image.dockerfile_image(self.task), legacy)
        record.write(self.task, record.build(self.task, "docker", legacy, "linux/arm64", self.result))
        self.assertEqual(sync.sync(self.task, upgrade_legacy=True), ["environment/Dockerfile"])
        self.assertEqual(image.dockerfile_image(self.task), image.for_task(self.task))
        self.assertEqual(self.found(image.for_task(self.task)), {"record-current"})

        self.task = self.copy_task("legacy-unknown")
        unknown = "localhost/frontierwork/linux:24.04-000000000000"
        edit(self.task / "environment/Dockerfile", image.dockerfile_image(self.task), unknown)
        record.write(self.task, record.build(self.task, "docker", unknown, "linux/arm64", self.result))
        self.assertFalse(record.is_legacy_admitted(self.task))
        self.assertIn("environment/Dockerfile", sync.stale(self.task))
        self.assertEqual(self.found(image.for_task(self.task)), {"record-current"})

    def test_sibling_image_packages_validate_and_reject_symlinks(self):
        clone = self.tmp / "pr-clone"
        clone_image = clone / "images" / "linux"
        shutil.copytree(spec.IMAGE_DIR, clone_image, ignore=IGNORE)
        pkg_dir = clone_image / "packages" / "pr-only-pkg-1.0.0"
        pkg_dir.mkdir(parents=True)
        write(
            pkg_dir / "package.toml",
            'description = "PR-only test package"\nplatforms = ["linux/amd64", "linux/arm64"]\nprovides = ["pr-only-tool"]\n',
        )
        write(pkg_dir / "install.sh", "#!/usr/bin/env bash\nset -euo pipefail\necho ok\n")
        write(pkg_dir / "verify.sh", "#!/usr/bin/env bash\nset -euo pipefail\necho ok\n")

        task = clone / "tasks" / EXAMPLE.name
        shutil.copytree(EXAMPLE, task, ignore=IGNORE)
        edit(task / "task.toml", 'release = "format-example"', 'release = "admitted"')
        edit(task / "task.toml", "packages = []", 'packages = ["pr-only-pkg-1.0.0"]')
        sync.sync(task)

        self.assertEqual(image.image_dir_for_task(task), clone_image.resolve())
        expected_img = image.for_task(task)
        self.assertNotEqual(expected_img, image.name(spec.IMAGE_DIR, ["pr-only-pkg-1.0.0"]))
        self.assertEqual(image.dockerfile_image(task), expected_img)
        self.assertEqual(validate.validate(task).errors, [])
        done = cli("validate", task)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        img_cmd = cli("image", "--task", task, "--name")
        self.assertEqual(img_cmd.returncode, 0, img_cmd.stderr)
        self.assertEqual(img_cmd.stdout.strip(), expected_img)

        outside = self.tmp / "outside-secret.txt"
        write(outside, "do-not-read\n")
        (pkg_dir / "leak.txt").symlink_to(outside)
        self.assertIn("layout-generated", validate.validate(task).ids())


class DataRules(Scratch):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {data.STORE_ENV: str(self.tmp / "store")})
        patch.start()
        self.addCleanup(patch.stop)
        self.path = self.copy_task()

    def remove(self) -> dict:
        kept = {rel: data.tree_hash(self.path / rel) for rel in data.parts_of(self.path)}
        for rel in kept:
            shutil.rmtree(self.path / rel)
        return kept

    def test_a_manifest_breaks_no_rule(self):
        manifested(self.path)
        self.assertEqual(validate.validate(self.path).errors, [])

    def test_a_task_without_its_data_breaks_no_rule(self):
        data.save(self.path)
        self.remove()
        self.assertEqual(validate.validate(self.path).errors, [])

    def test_the_content_hash_does_not_depend_on_the_data_being_present(self):
        data.save(self.path)
        present = record.content_hash(self.path)
        self.remove()
        self.assertEqual(record.content_hash(self.path), present)

    def test_restore_returns_what_save_stored(self):
        data.save(self.path)
        kept = self.remove()
        self.assertEqual(sorted(data.restore(self.path)), sorted(kept))
        self.assertEqual({rel: data.tree_hash(self.path / rel) for rel in kept}, kept)
        self.assertEqual(data.restore(self.path), [])

    def test_restore_runtime_only_skips_solutions_and_controls(self):
        data.save(self.path)
        kept = self.remove()
        restored = data.restore(self.path, runtime_only=True)
        self.assertEqual(restored, ["environment/workspace", "tests/data"])
        self.assertFalse((self.path / "solution/files").exists())
        self.assertEqual({rel: data.tree_hash(self.path / rel) for rel in restored},
                         {rel: kept[rel] for rel in restored})
        full = data.restore(self.path)
        self.assertIn("solution/files", full)
        self.assertEqual({rel: data.tree_hash(self.path / rel) for rel in kept}, kept)

    def test_save_removes_deleted_controls_from_archive(self):
        data.save(self.path)
        shutil.rmtree(self.path / "controls/stub-zeros")
        data.save(self.path)
        cached = json.loads((data.cache_dir_for(self.path.name) / data.ARCHIVE_MANIFEST).read_text(encoding="utf-8"))
        self.assertNotIn("controls/stub-zeros/files", cached["parts"])
        extracted = self.tmp / "unpacked"
        data.extract_archive(data.cache_dir_for(self.path.name) / data.ADMIT_ARCHIVE, extracted)
        self.assertFalse((extracted / "controls/stub-zeros").exists())

    def test_restore_fetches_from_remote_when_cache_missing(self):
        data.save(self.path)
        cache_dir = data.cache_dir_for(self.path.name)
        blobs = {p.name: p.read_bytes() for p in cache_dir.iterdir() if p.is_file()}
        full_manifest = json.loads(blobs[data.ARCHIVE_MANIFEST].decode("utf-8"))
        rt_manifest = json.dumps(data.split_manifest(full_manifest, data.RUNTIME_ARCHIVE)).encode("utf-8")
        ad_manifest = json.dumps(data.split_manifest(full_manifest, data.ADMIT_ARCHIVE)).encode("utf-8")
        shutil.rmtree(cache_dir)
        kept = self.remove()
        opened = []

        def opener(url, _token=""):
            opened.append(url)
            name = url.rsplit("/", 1)[1]
            if name == data.ARCHIVE_MANIFEST:
                if data.DEFAULT_ADMIT_REPO in url:
                    return io.BytesIO(ad_manifest)
                return io.BytesIO(rt_manifest)
            if name not in blobs:
                raise OSError("missing")
            return io.BytesIO(blobs[name])

        restored = data.restore(self.path, runtime_only=True, opener=opener)
        self.assertEqual(restored, ["environment/workspace", "tests/data"])
        self.assertTrue(any(u.endswith(f"/resolve/main/{self.path.name}/{data.RUNTIME_ARCHIVE}") for u in opened))
        self.assertFalse(any(u.endswith(data.ADMIT_ARCHIVE) for u in opened))
        self.assertTrue((cache_dir / data.RUNTIME_ARCHIVE).is_file())
        self.assertFalse((cache_dir / data.ADMIT_ARCHIVE).is_file())

        opened.clear()
        for rel in restored:
            shutil.rmtree(self.path / rel)
        restored_pr = data.restore(self.path, revision="refs/pr/23", admit_revision="refs/pr/7", opener=opener)
        self.assertEqual(sorted(restored_pr), sorted(kept))
        self.assertTrue(any(u.endswith(f"/resolve/refs%2Fpr%2F23/{self.path.name}/{data.RUNTIME_ARCHIVE}") for u in opened))
        self.assertTrue(any(u.endswith(f"/resolve/refs%2Fpr%2F7/{self.path.name}/{data.ADMIT_ARCHIVE}") for u in opened))
        self.assertFalse((cache_dir / data.ADMIT_ARCHIVE).is_file())

    def test_restore_refuses_a_directory_that_differs(self):
        data.save(self.path)
        write(self.path / "environment/workspace/notes.txt", "x\n")
        with self.assertRaises(spec.TaskError):
            data.restore(self.path)

    def test_restore_refuses_a_tampered_copy(self):
        data.save(self.path)
        self.remove()
        arc = data.cache_dir_for(self.path.name) / data.RUNTIME_ARCHIVE
        arc.write_bytes(arc.read_bytes() + b"tampered")
        with self.assertRaises(spec.TaskError):
            data.restore(self.path)
        self.assertFalse((self.path / "environment/workspace").exists())
        self.assertEqual(list((self.path / "environment").glob("*.partial")), [])


class Coverage(unittest.TestCase):
    def test_every_rule_has_a_test(self):
        tested = set(TASK) | set(IMAGE) | set(REPO) | set(ADMIT) | set(ADMIT_OTHER) | set(RECORD)
        self.assertEqual(tested, set(rules.RULES))

    def test_every_rule_is_tested_in_its_scope(self):
        scopes = {"task": TASK, "image": IMAGE, "repo": REPO, "record": RECORD,
                  "admit": set(ADMIT) | set(ADMIT_OTHER)}
        for scope, tested in scopes.items():
            wanted = {rule.id for rule in rules.RULES.values() if rule.scope == scope}
            self.assertEqual(set(tested), wanted, scope)


if __name__ == "__main__":
    unittest.main()
