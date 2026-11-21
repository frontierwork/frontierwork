from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

from support import (Scratch, append, cli, edit, ideal, rule_ids, stage_result, sub, write)

from frontierwork import image, record, replay, rules, selfcheck, spec, sync, validate

TOML = "task.toml"
CONSTRAINTS = "tests/constraints.toml"
CHECKS = "tests/checks.py"
NEAR = "controls/near-miss-80/expect.toml"
ALT = "controls/alt-notch/expect.toml"
FIRST = "steps/01-request"
SECOND = "steps/02-rig-b"


def renamed(task: Path) -> Path:
    return task.rename(task.with_name("Vib_Clean"))


def move(source: Path, target: Path) -> None:
    source.rename(target)


def only_alternative(task: Path) -> None:
    for control in (task / "controls").iterdir():
        if control.name != "alt-notch":
            shutil.rmtree(control)


TASK = {
    "config-name": lambda t: edit(t / TOML, '"frontierwork/vibclean-hum"', '"frontierwork/other"'),
    "config-directory-name": renamed,
    "config-description": lambda t: sub(t / TOML, r"(?m)^description = .*$", 'description = ""'),
    "config-artifacts": lambda t: edit(t / TOML, 'artifacts = ["/workspace"]', "artifacts = []"),
    "config-reward-strategy": lambda t: edit(t / TOML, '"final"', '"mean"'),
    "config-verifier-separate": lambda t: edit(t / TOML, '"separate"', '"shared"'),
    "config-two-stages": lambda t: edit(t / TOML, '\n[[steps]]\nname = "02-rig-b"\n', ""),
    "config-stage-names": lambda t: edit(t / TOML, 'name = "02-rig-b"', 'name = "2-rig"'),
    "config-no-min-reward": lambda t: edit(t / TOML, 'name = "01-request"',
                                           'name = "01-request"\nmin_reward = 1.0'),
    "config-field": lambda t: edit(t / TOML, 'field = "vibration signal processing"', 'field = ""'),
    "config-origin": lambda t: edit(t / TOML, 'origin = "research"', 'origin = "hobby"'),
    "config-interface": lambda t: edit(t / TOML, 'interface = "shell"', 'interface = "voice"'),
    "config-expert-hours": lambda t: edit(t / TOML, "expert_hours = 3", "expert_hours = 0"),
    "config-toolchain": lambda t: sub(t / TOML, r"(?m)^toolchain = .*$", 'toolchain = ""'),
    "config-release": lambda t: edit(t / TOML, 'release = "format-example"', 'release = "draft"'),
    "config-packages": lambda t: edit(t / TOML, "packages = []", 'packages = ["nosuch-1.0"]'),
    "env-workspace": lambda t: shutil.rmtree(t / "environment/workspace"),
    "env-no-tests-image": lambda t: write(t / "tests/Dockerfile"),
    "env-entries": lambda t: write(t / "environment/notes.txt"),
    "step-directory": lambda t: (t / "steps/03-extra").mkdir(),
    "step-message": lambda t: write(t / FIRST / "instruction.md", ""),
    "step-message-grading": lambda t: append(t / FIRST / "instruction.md", "\nRun /tests/grade.py to check.\n"),
    "step-message-procedure": lambda t: append(t / FIRST / "instruction.md", "\n1. a\n2. b\n3. c\n"),
    "step-tests-only-test-sh": lambda t: write(t / FIRST / "tests/extra.py"),
    "step-reference": lambda t: shutil.rmtree(t / SECOND / "solution/files"),
    "step-no-setup": lambda t: write(t / SECOND / "workdir/setup.sh"),
    "step-first-releases-nothing": lambda t: write(t / FIRST / "workdir/new.txt"),
    "step-released-new-paths": lambda t: write(t / SECOND / "workdir/configs/rig_a.toml"),
    "constraint-file": lambda t: (t / CHECKS).unlink(),
    "constraint-checks-parse": lambda t: append(t / CHECKS, "\ndef (:\n"),
    "constraint-checks-workspace": lambda t: append(t / CHECKS, '\nROOT = "/workspace"\n'),
    "constraint-stages": lambda t: edit(t / CONSTRAINTS, 'stages = ["01-request", "02-rig-b"]',
                                        'stages = ["01-request"]'),
    "constraint-id": lambda t: edit(t / CONSTRAINTS, 'id = "hum-removed"', 'id = "Hum_Removed"'),
    "constraint-group": lambda t: edit(t / CONSTRAINTS, 'group = "goal"', 'group = "aim"'),
    "constraint-source": lambda t: edit(t / CONSTRAINTS, 'source = "request"', 'source = "guess"'),
    "constraint-span": lambda t: edit(t / CONSTRAINTS, 'since = "01-request"', 'since = "00-none"'),
    "constraint-text": lambda t: sub(t / CONSTRAINTS, r"(?m)^statement = .*$", 'statement = ""'),
    "constraint-check-function": lambda t: edit(t / CONSTRAINTS, 'check = "detrend_kept"',
                                                'check = "missing_fn"'),
    "constraint-args": lambda t: edit(t / CONSTRAINTS, 'args = { rig = "rig_a", max_g = 0.02 }',
                                      'args = "rig_a"'),
    "constraint-goal-source": lambda t: edit(t / CONSTRAINTS, 'source = "request"', 'source = "field"'),
    "constraint-stage-goal": lambda t: edit(t / CONSTRAINTS, 'id = "rig-b-hum-removed"\ngroup = "goal"',
                                            'id = "rig-b-hum-removed"\ngroup = "valid"'),
    "constraint-stage-preserve": lambda t: edit(t / CONSTRAINTS, 'group = "preserve"', 'group = "valid"', -1),
    "constraint-valid": lambda t: edit(t / CONSTRAINTS, 'group = "valid"', 'group = "preserve"', -1),
    "control-name": lambda t: move(t / "controls/alt-notch", t / "controls/hold-notch"),
    "control-expect-file": lambda t: (t / NEAR).unlink(),
    "control-kind": lambda t: edit(t / NEAR, 'kind = "near-miss"', 'kind = "guess"'),
    "control-base": lambda t: edit(t / NEAR, 'base = "reference"', 'base = "main"'),
    "control-note": lambda t: sub(t / NEAR, r"(?m)^note = .*$", 'note = ""'),
    "control-submission": lambda t: shutil.rmtree(t / "controls/near-miss-80/01-request/files"),
    "control-expect-stage": lambda t: edit(t / NEAR, '[stage."01-request"]', '[stage."09-none"]'),
    "control-expect-active": lambda t: edit(t / NEAR, '"hum-removed"', '"no-such-id"'),
    "control-alternative-complete": lambda t: edit(t / ALT, 'base = "none"', 'base = "reference"'),
    "control-wrong-fails": lambda t: edit(t / NEAR, 'fails = ["hum-removed"]', "fails = []"),
    "control-alternative": lambda t: shutil.rmtree(t / "controls/alt-notch"),
    "control-wrong": only_alternative,
    "layout-readme": lambda t: edit(t / "README.md", "## Origin", "## Source"),
    "layout-no-symlinks": lambda t: (t / "tests/link.py").symlink_to(t / CHECKS),
    "layout-no-bytecode": lambda t: write(t / "tests/checks.pyc"),
    "layout-placeholders": lambda t: append(t / "README.md", "\n__TODO__\n"),
    "layout-entries": lambda t: write(t / "notes.txt"),
    "layout-generated": lambda t: append(t / "tests/grade.py", "\nEXTRA = 1\n"),
    "layout-readable": lambda t: write(t / TOML, "[task\n"),
    "layout-no-comments": lambda t: write(t / TOML, "# note\n" + (t / TOML).read_text(encoding="utf-8")),
}

DOCKERFILE = "Dockerfile"
PACKAGE = "packages/mousepad-0.6.1"
END = "WORKDIR /workspace\n"

IMAGE = {
    "image-from-digest": lambda d: sub(d / DOCKERFILE, r"@sha256:[0-9a-f]{64}", ""),
    "image-apt-snapshot": lambda d: sub(d / DOCKERFILE, r"(?m)^ENV APT_SNAPSHOT=.*\n", ""),
    "image-apt-pinned": lambda d: edit(d / DOCKERFILE, END, "RUN apt-get install -y vim\n\n" + END),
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
    "repo-agent-pointer": lambda r: write(r / "CLAUDE.md", "Read the code.\n"),
    "repo-packages-used": lambda r: (r / "images/linux/packages/tool-1.0").mkdir(parents=True),
    "repo-ci-check": lambda r: append(r / ".github/workflows/check.yml", "  - run: pytest\n"),
    "repo-no-secrets": lambda r: write(r / "frontierwork/key.txt", "AKIA" + "A" * 16 + "\n"),
    "repo-tests": lambda r: write(r / "tests/test_bad.py",
                                  "import unittest\n\n\nclass Bad(unittest.TestCase):\n"
                                  "    def test_bad(self):\n        self.fail()\n"),
}


def fail(results: dict, stage: str, failing: list, task: spec.Task) -> None:
    results[stage] = stage_result(task, stage, failing)


def crash(results: dict, stage: str) -> None:
    row = results[stage]["constraints"][0]
    row.update(passed=False, crashed=True, error="boom")


ADMIT = {
    "admit-check-crashed": ("reference", lambda task, results: crash(results, "01-request")),
    "admit-idle-passes": ("nop", lambda task, results: fail(results, "02-rig-b", [], task)),
    "admit-goal-holds-early": ("nop", lambda task, results: fail(results, "01-request", ["detrend-kept"], task)),
    "admit-preserve-fails-early": (
        "nop", lambda task, results: fail(results, "01-request", ["hum-removed", "detrend-kept"], task)),
    "admit-reference-fails": ("reference", lambda task, results: fail(results, "02-rig-b", ["hum-removed"], task)),
    "admit-control-verdict": ("near-miss-80", lambda task, results: fail(results, "01-request", [], task)),
    "admit-constraint-never-fails": (
        "no-detrend", lambda task, results: fail(results, "01-request", ["existing-tests-pass"], task)),
}


def refuse(task, results):
    raise replay.ReplayError("cannot replay")


ADMIT["admit-replay-failed"] = ("reference", refuse)
ADMIT_OTHER = ("admit-validate-first", "admit-package-missing")
RECORD = ("record-present", "record-current", "record-admitted")


class TaskRules(Scratch):
    def test_the_example_breaks_no_rule(self):
        self.assertEqual(validate.validate(self.copy_task()).lines(), [])

    def test_each_rule_refuses_its_mutation(self):
        for rule_id, mutate in TASK.items():
            with self.subTest(rule=rule_id):
                task = self.copy_task(rule_id)
                task = mutate(task) or task
                self.assertIn(rule_id, validate.validate(task).ids())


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
        write(root / "tests/test_ok.py",
              "import unittest\n\n\nclass Ok(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        return root

    def found(self, root: Path) -> set:
        report = rules.Report(root, ".")
        selfcheck.check(report, root, ("check",))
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
        reference["stages"][0]["constraints"][0]["passed"] = False
        self.save(runs=runs)
        self.assertEqual(self.found(), {"record-admitted"})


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
