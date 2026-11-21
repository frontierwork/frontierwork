from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

from support import Scratch, TaskCopy, append, cli, edit, ideal, rule_ids, write

from frontierwork import image, record, replay, rules, spec, sync, text, validate

NAME = f"{spec.ORG}/vibclean-hum"


def run_named(task: spec.Task, name: str) -> replay.Run:
    return {run.name: run for run in replay.plan_runs(task)}[name]


def rewards(report: dict, name: str) -> list:
    stages = next(run["stages"] for run in report["runs"] if run["run"] == name)
    return [row["reward"] for row in stages]


class Validate(TaskCopy):
    def test_the_example_has_no_findings(self):
        report = validate.validate(self.task)
        self.assertEqual(report.errors, [])

    def test_finder_files_are_ignored(self):
        for rel in (".DS_Store", "tests/.DS_Store", "environment/workspace/.DS_Store"):
            write(self.task / rel)
        self.assertEqual(validate.validate(self.task).lines(), [])

    def test_exit_code_follows_the_errors(self):
        self.assertEqual(cli("validate", self.task).returncode, 0)
        shutil.rmtree(self.task / "controls")
        done = cli("validate", self.task)
        self.assertEqual(done.returncode, 1)
        self.assertIn("[control-alternative]", done.stdout)


class Replay(TaskCopy):
    def test_the_example_is_admitted(self):
        report = replay.admit(self.task)
        self.assertEqual(report["problems"], [])
        self.assertTrue(report["admitted"])
        self.assertEqual(rewards(report, "reference"), [1.0, 1.0])
        self.assertEqual(rewards(report, "nop"), [0.0, 0.0])
        self.assertEqual(rewards(report, "alt-notch"), [1.0, 1.0])
        self.assertEqual(rewards(report, "hold-02-rig-b"), [1.0, 0.0])

    def judged(self, name: str) -> list:
        task = spec.load_task(self.task)
        run = run_named(task, name)
        return replay.judge(task, run, replay.replay(task, run))

    def test_a_detail_names_no_temporary_path(self):
        append(self.task / "tests/checks.py",
               "\n\n_cli_unchanged = cli_unchanged\n\n\ndef cli_unchanged(ctx):\n"
               "    _cli_unchanged(ctx)\n"
               "    return f\"read {ctx.workspace / 'README.md'} into {ctx.scratch('out')}\"\n")
        task = spec.load_task(self.task)
        rows = replay.replay(task, run_named(task, "reference"))["01-request"]["constraints"]
        self.assertIn("read workspace/README.md into out-3", [row["measured"] for row in rows])

    def test_a_weaker_threshold_lets_the_near_miss_through(self):
        edit(self.task / "tests/constraints.toml", "freqs = [50.0], min_db = 20.0", "freqs = [50.0], min_db = 10.0")
        problems = self.judged("near-miss-80")
        self.assertEqual(rule_ids(problems), {"admit-control-verdict"})
        self.assertEqual(problems[0]["where"], "near-miss-80/01-request")

    def test_a_broken_reference_is_refused(self):
        (self.task / "steps/02-rig-b/solution/files/vibclean/pipeline.py").unlink()
        problems = self.judged("reference")
        self.assertEqual(rule_ids(problems), {"admit-reference-fails"})
        self.assertEqual(problems[0]["where"], "reference/02-rig-b")


class Harbor(TaskCopy):
    def job(self, skip: str = "") -> Path:
        task = spec.load_task(self.task)
        job = self.tmp / "job"
        for run in replay.plan_runs(task):
            if run.name == skip:
                continue
            trial = job / f"trial-{run.name}"
            own = run.name in spec.RESERVED_RUNS
            result = {"task_name": NAME if own else f"{NAME}-as-{run.name}",
                      "agent_info": {"name": "nop" if run.name == "nop" else "oracle"}}
            write(trial / "result.json", json.dumps(result))
            for stage, graded in ideal(task, run).items():
                write(trial / "steps" / stage / "verifier/constraints.json", json.dumps(graded))
        return job

    def test_harbor_jobs_are_judged_like_a_replay(self):
        report = replay.admit_from_harbor(self.task, [self.job()])
        self.assertEqual(report["problems"], [])
        self.assertTrue(report["admitted"])
        self.assertEqual(len(report["runs"]), len(replay.plan_runs(spec.load_task(self.task))))

    def test_a_missing_trial_is_refused(self):
        report = replay.admit_from_harbor(self.task, [self.job(skip="stub-zeros")])
        self.assertFalse(report["admitted"])
        self.assertEqual([(found["rule"], found["where"]) for found in report["problems"]],
                         [("admit-replay-failed", "stub-zeros")])


class Commands(TaskCopy):
    def test_rules_prints_every_rule(self):
        done = cli("rules")
        self.assertEqual(done.returncode, 0)
        printed = {line.split()[0] for line in done.stdout.splitlines() if line.startswith("  ")}
        self.assertEqual(printed, set(rules.RULES))
        self.assertEqual([line for line in done.stdout.splitlines() if not line.startswith(" ")],
                         list(rules.SCOPES))

    def test_sync_repairs_a_generated_file(self):
        append(self.task / "tests/grade.py", "\nEXTRA = 1\n")
        self.assertEqual(sync.stale(self.task), ["tests/grade.py"])
        done = cli("sync", self.task)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("tests/grade.py", done.stdout)
        self.assertEqual(sync.stale(self.task), [])
        self.assertIn("up to date", cli("sync", self.task).stdout)

    def test_new_creates_a_synced_task(self):
        done = cli("new", "demo-task", "--stages", "01-request", "02-data", "03-review", "--dir", self.tmp)
        self.assertEqual(done.returncode, 0, done.stderr)
        task = self.tmp / "demo-task"
        for rel in ("task.toml", "README.md", "environment/Dockerfile", "environment/workspace",
                    "tests/grade.py", "tests/constraints.toml", "tests/checks.py", "controls",
                    "steps/03-review/instruction.md", "steps/03-review/tests/test.sh",
                    "steps/03-review/solution/solve.sh"):
            self.assertTrue((task / rel).exists(), rel)
        self.assertIn('name = "frontierwork/demo-task"', (task / "task.toml").read_text(encoding="utf-8"))
        self.assertIn('--stage "03-review"', (task / "steps/03-review/tests/test.sh").read_text(encoding="utf-8"))
        self.assertEqual(spec.load_task(task).stages, ["01-request", "02-data", "03-review"])
        found = validate.validate(task).ids()
        self.assertIn("layout-placeholders", found)
        self.assertNotIn("layout-generated", found)
        self.assertNotIn("layout-readable", found)

    def test_new_refuses_bad_names(self):
        self.assertEqual(cli("new", "Demo_Task", "--dir", self.tmp).returncode, 2)
        self.assertEqual(cli("new", "late-task", "--stages", "02-late", "--dir", self.tmp).returncode, 2)
        self.assertEqual(cli("new", "vibclean-hum", "--dir", self.task.parent).returncode, 2)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["copy"])

    def test_export_lists_and_writes_runs(self):
        names = cli("export", self.task, "--list").stdout.split()
        self.assertEqual(names[:3], ["nop", "reference", "hold-02-rig-b"])
        out = self.tmp / "out"
        done = cli("export", self.task, "--run", "all", "-o", out)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         sorted(f"vibclean-hum-as-{name}" for name in names if name != "nop"))

        near = out / "vibclean-hum-as-near-miss-80"
        self.assertIn(f'name = "{NAME}-as-near-miss-80"', (near / "task.toml").read_text(encoding="utf-8"))
        self.assertFalse((near / "controls").exists())
        self.assertFalse((near / spec.RECORD).exists())
        self.assertTrue((near / "steps/01-request/solution/files/vibclean/hum.py").is_file())
        self.assertFalse((near / "steps/02-rig-b/solution/files").exists())
        self.assertEqual((near / "steps/01-request/solution/files/vibclean/hum.py").read_bytes(),
                         (self.task / "controls/near-miss-80/01-request/files/vibclean/hum.py").read_bytes())

        hold = out / "vibclean-hum-as-hold-02-rig-b"
        self.assertTrue((hold / "steps/01-request/solution/files").is_dir())
        self.assertFalse((hold / "steps/02-rig-b/solution/files").exists())
        self.assertTrue((hold / "steps/02-rig-b/solution/solve.sh").is_file())

    def test_export_refuses_an_unknown_run(self):
        done = cli("export", self.task, "--run", "no-such-run", "-o", self.tmp / "out")
        self.assertEqual(done.returncode, 2)
        self.assertIn("no run", done.stderr)

    def test_image_prints_its_name_and_dockerfile(self):
        self.assertEqual(cli("image", "--name").stdout.strip(), image.name())
        printed = cli("image", "--dockerfile").stdout
        self.assertEqual(printed, image.dockerfile())
        self.assertIn("FROM ubuntu:24.04@sha256:", printed)
        self.assertIn("COPY packages/mousepad-0.6.1/ /opt/frontierwork/packages/mousepad-0.6.1/", printed)


class Image(Scratch):
    def test_the_name_follows_every_file(self):
        image_dir = self.copy_image()
        before = image.name(image_dir)
        self.assertEqual(before, image.name())
        self.assertRegex(before, r"^localhost/frontierwork/linux:24\.04-[0-9a-f]{12}$")
        append(image_dir / "packages/mousepad-0.6.1/verify.sh", "true\n")
        after = image.name(image_dir)
        self.assertNotEqual(after, before)
        write(image_dir / "packages/mousepad-0.6.1/.DS_Store")
        self.assertEqual(image.name(image_dir), after)

    def test_a_package_is_left_out_of_other_platforms(self):
        image_dir = self.copy_image()
        edit(image_dir / "packages/mousepad-0.6.1/package.toml",
             'platforms = ["linux/amd64", "linux/arm64"]', 'platforms = ["linux/amd64"]')
        self.assertIn("mousepad-0.6.1", image.dockerfile("linux/amd64", image_dir))
        self.assertNotIn("mousepad-0.6.1", image.dockerfile("linux/arm64", image_dir))
        self.assertIn("mousepad-0.6.1", image.dockerfile(None, image_dir))

    def test_a_download_is_added_with_its_checksum(self):
        image_dir = self.copy_image()
        digest = "ab" * 32
        append(image_dir / "packages/mousepad-0.6.1/package.toml",
               f'\n[[download]]\nurl = "https://example.org/files/tool.tar.gz"\nsha256 = "{digest}"\n')
        self.assertIn(f"ADD --checksum=sha256:{digest} https://example.org/files/tool.tar.gz "
                      "/opt/frontierwork/packages/mousepad-0.6.1/downloads/tool.tar.gz",
                      image.dockerfile(None, image_dir))
        report = rules.Report(image_dir, ".")
        image.check(report, image_dir)
        self.assertEqual(report.lines(), [])


class Record(TaskCopy):
    def test_the_hash_covers_task_files_only(self):
        before = record.content_hash(self.task)
        write(self.task / spec.RECORD, "{}\n")
        write(self.task / "tests/.DS_Store")
        write(self.task / "tests/__pycache__/checks.cpython-312.pyc")
        self.assertEqual(record.content_hash(self.task), before)
        append(self.task / "steps/01-request/instruction.md", "\nmore\n")
        self.assertNotEqual(record.content_hash(self.task), before)

    def test_writing_twice_gives_the_same_bytes(self):
        result = {"task": self.task.name, "admitted": True, "problems": [], "runs": []}
        path = record.write(self.task, record.build(self.task, "docker", "img", "linux/arm64", result))
        first = path.read_bytes()
        record.write(self.task, record.build(self.task, "docker", "img", "linux/arm64", dict(reversed(result.items()))))
        self.assertEqual(path.read_bytes(), first)
        self.assertEqual(record.load(self.task)["format"], spec.RECORD_FORMAT)

    def test_the_committed_record_is_current(self):
        report = rules.Report(self.task.parent, self.task.name)
        record.check(report, self.task)
        self.assertEqual(report.lines(), [])


class Text(Scratch):
    def lines(self, name: str, content: str) -> list:
        write(self.tmp / name, content)
        return text.comments(self.tmp / name)

    def test_python_comments_and_docstrings(self):
        self.assertEqual(self.lines("a.py", '#!/usr/bin/env python3\nX = "# no"\n# yes\n'), [3])
        self.assertEqual(self.lines("b.py", 'def f():\n    """Doc."""\n    return "text"\n'), [2])
        self.assertEqual(self.lines("c.py", 'X = 1\n\n\nclass C:\n    Y = """kept"""\n'), [])

    def test_toml_comments(self):
        self.assertEqual(self.lines("a.toml", 'a = "x # y"\nb = 1 # c\n# d\n'), [2, 3])
        self.assertEqual(self.lines("b.toml", "a = '''\n# inside\n'''\n"), [])

    def test_shell_and_dockerfile_comments(self):
        self.assertEqual(self.lines("a.sh", "#!/bin/bash\n# note\necho '# no'\n"), [2])
        self.assertEqual(self.lines("Dockerfile", "# syntax=docker/dockerfile:1\nFROM x\n# note\n"), [3])

    def test_unpinned_pip(self):
        self.assertEqual(text.unpinned_pip("uv pip install d e==1 ; pip install f"), ["d", "f"])
        dockerfile = ("RUN pip3 install -r /tmp/requirements.txt --index-url https://example.org/simple "
                      "./wheels/a.whl b-1.0-py3-none-any.whl 'c[extra]==1.0' \\\n"
                      " && python3 -m pip --no-cache-dir install -e . && apt-get install -y pip\n")
        self.assertEqual(text.unpinned_pip(text.run_text(dockerfile)), [])

    def test_unpinned_apt_and_fetches(self):
        self.assertEqual(text.unpinned_apt("apt-get install -y --no-install-recommends a=1 b && apt-get clean"), ["b"])
        self.assertEqual(text.unpinned_apt("apt-get update"), [])
        self.assertTrue(text.fetches("cd /tmp && curl -fsSL https://example.org/x -o x"))
        self.assertTrue(text.fetches("git clone https://example.org/x.git"))
        self.assertEqual(text.fetches("git status && echo curl"), [])

    def test_dockerfile_instructions(self):
        source = "FROM a\nRUN one \\\n    && two\n\nWORKDIR /workspace\n"
        found = text.instructions(source)
        self.assertEqual([keyword for keyword, _ in found], ["FROM", "RUN", "WORKDIR"])
        self.assertEqual(found[-1], ("WORKDIR", "/workspace"))


if __name__ == "__main__":
    unittest.main()
