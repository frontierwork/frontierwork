from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import unittest
from pathlib import Path
from unittest import mock

from support import Scratch, TaskCopy, append, cli, edit, ideal, rule_ids, write

from frontierwork import agents, image, record, replay, rules, spec, sync, text, validate

NAME = f"{spec.ORG}/vibclean-hum"


def run_named(task: spec.Task, name: str) -> replay.Run:
    return {run.name: run for run in replay.plan_runs(task)}[name]


def reward(report: dict, name: str) -> float:
    return next(run["reward"] for run in report["runs"] if run["run"] == name)


class Validate(TaskCopy):
    def test_the_example_has_no_findings(self):
        report = validate.validate(self.task)
        self.assertEqual(report.errors, [])

    def test_finder_files_are_ignored(self):
        for rel in (".DS_Store", "tests/.DS_Store", "environment/workspace/.DS_Store"):
            write(self.task / rel)
        self.assertEqual(validate.validate(self.task).errors, [])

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
        self.assertEqual(reward(report, "reference"), 1.0)
        self.assertEqual(reward(report, "nop"), 0.0)
        self.assertEqual(reward(report, "alt-notch"), 1.0)
        self.assertEqual(reward(report, "near-miss-80"), 0.0)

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
        rows = replay.replay(task, run_named(task, "reference"))["constraints"]
        self.assertIn("read workspace/README.md into out-3", [row["measured"] for row in rows])

    def test_a_weaker_threshold_lets_the_near_miss_through(self):
        edit(self.task / "tests/constraints.toml", "freqs = [50.0], min_db = 20.0", "freqs = [50.0], min_db = 10.0")
        problems = self.judged("near-miss-80")
        self.assertEqual(rule_ids(problems), {"admit-control-verdict"})
        self.assertEqual(problems[0]["where"], "near-miss-80")

    def test_a_broken_reference_is_refused(self):
        (self.task / "solution/files/vibclean/pipeline.py").unlink()
        problems = self.judged("reference")
        self.assertEqual(rule_ids(problems), {"admit-reference-fails"})
        self.assertEqual(problems[0]["where"], "reference")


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
            write(trial / "verifier/constraints.json", json.dumps(ideal(task, run)))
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
        done = cli("new", "demo-task", "--dir", self.tmp)
        self.assertEqual(done.returncode, 0, done.stderr)
        task = self.tmp / "demo-task"
        for rel in ("task.toml", "README.md", "environment/Dockerfile", "environment/workspace",
                    "tests/grade.py", "tests/constraints.toml", "tests/checks.py", "controls",
                    "instruction.md", "tests/test.sh", "solution/solve.sh", "environment/entrypoint.sh"):
            self.assertTrue((task / rel).exists(), rel)
        self.assertIn('name = "frontierwork/demo-task"', (task / "task.toml").read_text(encoding="utf-8"))
        found = validate.validate(task).ids()
        self.assertIn("layout-placeholders", found)
        self.assertNotIn("layout-generated", found)
        self.assertNotIn("layout-card-tables", found)
        self.assertNotIn("layout-readable", found)

    def test_new_refuses_bad_names(self):
        self.assertEqual(cli("new", "Demo_Task", "--dir", self.tmp).returncode, 2)
        self.assertEqual(cli("new", "vibclean-hum", "--dir", self.task.parent).returncode, 2)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["copy"])

    def test_export_lists_and_writes_runs(self):
        names = cli("export", self.task, "--list").stdout.split()
        self.assertEqual(names[:2], ["nop", "reference"])
        out = self.tmp / "out"
        done = cli("export", self.task, "--run", "all", "-o", out)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         sorted(f"vibclean-hum-as-{name}" for name in names if name != "nop"))

        near = out / "vibclean-hum-as-near-miss-80"
        self.assertIn(f'name = "{NAME}-as-near-miss-80"', (near / "task.toml").read_text(encoding="utf-8"))
        self.assertFalse((near / "controls").exists())
        self.assertFalse((near / spec.RECORD).exists())
        self.assertTrue((near / "solution/solve.sh").is_file())
        self.assertEqual((near / "solution/files/vibclean/hum.py").read_bytes(),
                         (self.task / "controls/near-miss-80/files/vibclean/hum.py").read_bytes())

    def test_export_refuses_an_unknown_run(self):
        done = cli("export", self.task, "--run", "no-such-run", "-o", self.tmp / "out")
        self.assertEqual(done.returncode, 2)
        self.assertIn("no run", done.stderr)

    def test_image_prints_its_name_and_dockerfile(self):
        self.assertEqual(cli("image", "--name").stdout.strip(), image.name())
        self.assertEqual(cli("image", "--base", "--name").stdout.strip(), image.base_name())
        self.assertEqual(cli("image", "--task", self.task, "--name").stdout.strip(), image.for_task(self.task))
        self.assertEqual(cli("image", "--base", "--task", self.task, "--name").returncode, 2)
        printed = cli("image", "--dockerfile").stdout
        self.assertEqual(printed, image.dockerfile())
        self.assertIn("FROM ubuntu:24.04@sha256:", printed)
        self.assertIn("COPY packages/mousepad-0.6.1/ /opt/frontierwork/packages/mousepad-0.6.1/", printed)
        task_printed = cli("image", "--task", self.task, "--dockerfile").stdout
        self.assertEqual(task_printed, image.dockerfile(package_ids=spec.load_task(self.task).packages))
        self.assertNotIn("mousepad-0.6.1", task_printed)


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

    def test_per_task_image_isolates_unrelated_packages(self):
        image_dir = self.copy_image()
        base_only = image.name(image_dir, [])
        with_mousepad = image.name(image_dir, ["mousepad-0.6.1"])
        all_before = image.name(image_dir)
        self.assertNotEqual(base_only, with_mousepad)
        self.assertNotIn("mousepad-0.6.1", image.dockerfile(None, image_dir, []))
        self.assertIn("mousepad-0.6.1", image.dockerfile(None, image_dir, ["mousepad-0.6.1"]))
        self.assertNotIn("sumo-1.19.0", image.dockerfile(None, image_dir, ["mousepad-0.6.1"]))
        append(image_dir / "packages/sumo-1.19.0/verify.sh", "true\n")
        self.assertEqual(image.name(image_dir, []), base_only)
        self.assertEqual(image.name(image_dir, ["mousepad-0.6.1"]), with_mousepad)
        self.assertNotEqual(image.name(image_dir), all_before)

    def test_base_name_and_resolve_base(self):
        image_dir = self.copy_image()
        base_before = image.base_name(image_dir)
        self.assertRegex(base_before, r"^ghcr\.io/frontierwork/linux-base:24\.04-[0-9a-f]{12}$")
        append(image_dir / "packages/mousepad-0.6.1/verify.sh", "true\n")
        self.assertEqual(image.base_name(image_dir), base_before)
        append(image_dir / "Dockerfile", "\n")
        self.assertNotEqual(image.base_name(image_dir), base_before)

        layered = image.dockerfile(None, image_dir, ["mousepad-0.6.1"], base_image=base_before)
        self.assertTrue(layered.startswith(f"FROM {base_before}\nWORKDIR /root\n"))
        self.assertIn("mousepad-0.6.1", layered)
        self.assertNotIn("sumo-1.19.0", layered)

        with mock.patch.dict(os.environ, {image.BASE_IMAGE_ENV: "custom/base:1"}, clear=False):
            self.assertEqual(image.resolve_base("linux/arm64", image_dir), "custom/base:1")
        with mock.patch.dict(os.environ, {image.BASE_IMAGE_ENV: "", image.NO_BASE_CACHE_ENV: "1"}, clear=False):
            self.assertIsNone(image.resolve_base("linux/arm64", image_dir))
        with mock.patch.dict(os.environ, {image.BASE_IMAGE_ENV: "", image.NO_BASE_CACHE_ENV: ""}, clear=False), \
                mock.patch.object(image, "present", return_value=True), \
                mock.patch.object(image, "platform_of", return_value="linux/arm64"), \
                mock.patch.object(image, "_docker") as docker_mock:
            self.assertEqual(image.resolve_base("linux/arm64", image_dir), image.base_name(image_dir))
            docker_mock.assert_not_called()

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
        self.assertEqual(report.errors, [])


def archive(member: str, content: bytes) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as out:
        entry = tarfile.TarInfo(member)
        entry.size = len(content)
        out.addfile(entry, io.BytesIO(content))
    return packed.getvalue()


class Served(io.BytesIO):
    def __init__(self, content: bytes = b"", url: str = "", length: int | None = None):
        super().__init__(content)
        self.url = url
        self.headers = {} if length is None else {"Content-Length": str(length)}


class Agents(Scratch):
    PROGRAM = b"program\n"
    HELPER = b"helper\n"
    PLATFORM = "linux/arm64"
    HOME = "cache/agents/tool"

    def source(self, names=("tool",), member: str = "") -> agents.Source:
        rows = ['[tool]', 'version = "1.2.3"', 'command = "tool"', 'target = "/usr/local/bin"', 'latest = "https://example.org/latest"',
                '[tool.env]', 'QUIET = "1"']
        for platform in spec.PLATFORMS:
            for name in names:
                rows += [f'[tool.platforms."{platform}".{name}]', f'url = "https://example.org/{{version}}/{name}"']
                rows += [f'member = "{member}"'] if member else []
        write(self.tmp / agents.SOURCES, "\n".join(rows) + "\n")
        return agents.load(self.tmp)["tool"]

    def opener(self, served: dict):
        self.opened = []

        def opener(url):
            self.opened.append(url)
            name = url.rsplit("/", 1)[1]
            if name not in served:
                raise OSError("unreachable")
            return served[name] if isinstance(served[name], Served) else Served(served[name])
        return opener

    def home(self, version: str = "1.2.3") -> Path:
        return self.tmp / self.HOME / version / "linux-arm64"

    def names(self, version: str = "1.2.3") -> list:
        return sorted(path.name for path in self.home(version).iterdir())

    def mounts(self, version: str, names=("tool",)) -> list:
        return [{"type": "bind", "source": str(self.home(version) / name), "target": f"/usr/local/bin/{name}",
                 "read_only": True} for name in names]

    def arguments(self, arguments: list, served: dict) -> tuple:
        return agents.harbor_arguments("tool", arguments, self.tmp, lambda: self.PLATFORM, self.opener(served))

    def test_the_agents_of_this_repository_load(self):
        sources = agents.load()
        self.assertEqual(sorted(sources), ["antigravity-cli", "claude-code", "codex"])
        self.assertEqual(list(sources["antigravity-cli"].platforms[self.PLATFORM]), ["agy"])
        self.assertEqual(list(sources["codex"].platforms[self.PLATFORM]), ["codex", "codex-code-mode-host"])
        for source in sources.values():
            self.assertTrue(agents.VERSION_RE.fullmatch(source.version))

    def test_the_latest_version_is_read_from_the_answer_or_its_address(self):
        source = self.source()
        self.assertEqual(agents.latest(source, self.opener({"latest": b"2.10.3\n"})), "2.10.3")
        moved = Served(b"<html>9.9.9</html>", url="https://example.org/releases/tag/rust-v0.171.0")
        self.assertEqual(agents.latest(source, self.opener({"latest": moved})), "0.171.0")
        for served in ({"latest": b"no number"}, {}):
            with self.assertRaises(agents.AgentError):
                agents.latest(source, self.opener(served))

    def test_a_download_is_cached_and_reused(self):
        source = self.source()
        self.assertFalse(agents.cached(source, "1.2.3", self.PLATFORM, self.tmp))
        program = agents.fetch(source, "1.2.3", self.PLATFORM, self.tmp, self.opener({"tool": self.PROGRAM}))["tool"]
        self.assertEqual(self.opened, ["https://example.org/1.2.3/tool"])
        self.assertEqual(program, self.home() / "tool")
        self.assertEqual(program.read_bytes(), self.PROGRAM)
        self.assertEqual(program.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.names(), ["tool", "tool" + agents.STAMP])
        self.assertEqual((self.home() / ("tool" + agents.STAMP)).read_text(encoding="utf-8").strip(),
                         hashlib.sha256(self.PROGRAM).hexdigest())
        self.assertTrue(agents.cached(source, "1.2.3", self.PLATFORM, self.tmp))
        agents.fetch(source, "1.2.3", self.PLATFORM, self.tmp, self.opener({"tool": b"other"}))
        self.assertEqual(self.opened, [])

    def test_a_download_that_stops_early_is_refused(self):
        source = self.source()
        short = Served(self.PROGRAM, length=len(self.PROGRAM) + 1)
        with self.assertRaises(agents.AgentError):
            agents.fetch(source, "1.2.3", self.PLATFORM, self.tmp, self.opener({"tool": short}))
        self.assertEqual(self.names(), [])
        whole = Served(self.PROGRAM, length=len(self.PROGRAM))
        agents.fetch(source, "1.2.3", self.PLATFORM, self.tmp, self.opener({"tool": whole}))
        self.assertTrue(agents.cached(source, "1.2.3", self.PLATFORM, self.tmp))

    def test_versions_are_kept_side_by_side(self):
        source = self.source()
        self.assertIsNone(agents.newest(source, self.PLATFORM, self.tmp))
        for version in ("1.9.0", "1.10.0"):
            agents.fetch(source, version, self.PLATFORM, self.tmp, self.opener({"tool": version.encode()}))
        self.assertEqual((self.home("1.9.0") / "tool").read_bytes(), b"1.9.0")
        self.assertEqual(agents.newest(source, self.PLATFORM, self.tmp), "1.10.0")
        with self.assertRaises(agents.AgentError):
            agents.fetch(source, "../1.9.0", self.PLATFORM, self.tmp, self.opener({}))

    def test_a_program_is_taken_out_of_an_archive(self):
        packed = archive("tool-1.2.3-arm64", self.PROGRAM)
        source = self.source(member="tool-{version}-arm64")
        program = agents.fetch(source, "1.2.3", self.PLATFORM, self.tmp, self.opener({"tool": packed}))["tool"]
        self.assertEqual(program.read_bytes(), self.PROGRAM)
        self.assertEqual(self.names(), ["tool", "tool" + agents.STAMP])
        with self.assertRaises(agents.AgentError):
            agents.fetch(source, "1.2.4", self.PLATFORM, self.tmp, self.opener({"tool": packed}))
        self.assertEqual(self.names("1.2.4"), [])

    def test_an_agent_of_several_files_downloads_only_the_missing_one(self):
        served = {"tool": self.PROGRAM, "tool-helper": self.HELPER}
        agents.fetch(self.source(), "1.2.3", self.PLATFORM, self.tmp, self.opener(served))
        source = self.source(tuple(served))
        self.assertFalse(agents.cached(source, "1.2.3", self.PLATFORM, self.tmp))
        fetched = agents.fetch(source, "1.2.3", self.PLATFORM, self.tmp, self.opener(served))
        self.assertEqual(self.opened, ["https://example.org/1.2.3/tool-helper"])
        self.assertEqual(fetched["tool-helper"].read_bytes(), self.HELPER)
        self.assertTrue(agents.cached(source, "1.2.3", self.PLATFORM, self.tmp))

    def test_an_agent_without_its_command_is_refused(self):
        with self.assertRaises(agents.AgentError):
            self.source(("tool-helper",))

    def test_run_mounts_the_default_version_read_only(self):
        served = {"tool": self.PROGRAM, "tool-helper": self.HELPER}
        self.source(("tool", "tool-helper"))
        command, note = self.arguments(["-p", "tasks", "--env-file", "x"], served)
        self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", "--ak", "version=1.2.3", "--mounts",
                                   json.dumps(self.mounts("1.2.3", ("tool", "tool-helper"))),
                                   "-p", "tasks", "--env-file", "x"])
        self.assertIn("tool 1.2.3 (the default)", note)
        self.assertEqual(sorted(self.opened), ["https://example.org/1.2.3/tool", "https://example.org/1.2.3/tool-helper"])

    def test_run_takes_the_version_and_the_mounts_it_is_given(self):
        self.source()
        own = {"type": "bind", "source": "/data", "target": "/data"}
        for asked in (["--ak", "version=1.5.0"], ["--agent-kwarg=version=1.5.0"]):
            for given in (["--mounts", json.dumps([own])], ["--mounts-json=" + json.dumps([own])]):
                command, note = self.arguments([*asked, *given, "-p", "tasks"], {"tool": self.PROGRAM})
                self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", "--mounts",
                                           json.dumps([own, *self.mounts("1.5.0")]), *asked, "-p", "tasks"])
                self.assertIn("tool 1.5.0:", note)
        self.assertEqual(self.opened, [])
        with self.assertRaises(agents.AgentError):
            self.arguments(["--mounts", "{}"], {"tool": self.PROGRAM})

    def test_run_mounts_the_latest_version_when_asked(self):
        self.source()
        served = {"latest": b"2.0.0", "tool": self.PROGRAM}
        for asked, passed in ((["--ak", "version=latest"], ["--ak", "version=2.0.0"]),
                              (["--agent-kwarg=version=latest"], ["--agent-kwarg=version=2.0.0"])):
            command, note = self.arguments([*asked, "-p", "tasks"], served)
            self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", "--mounts",
                                       json.dumps(self.mounts("2.0.0")), *passed, "-p", "tasks"])
            self.assertIn("tool 2.0.0 (the latest)", note)

    def test_run_uses_the_newest_cached_version_when_the_latest_is_out_of_reach(self):
        source = self.source()
        arguments = ["--ak", "version=latest", "-p", "tasks"]
        command, note = self.arguments(arguments, {})
        self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", *arguments])
        self.assertIn("Harbor installs it", note)
        agents.fetch(source, "1.4.0", self.PLATFORM, self.tmp, self.opener({"tool": self.PROGRAM}))
        for served in ({}, {"latest": b"1.5.0"}):
            command, note = self.arguments(arguments, served)
            self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", "--mounts",
                                       json.dumps(self.mounts("1.4.0")), "--ak", "version=1.4.0", "-p", "tasks"])
            self.assertIn("tool 1.4.0 (the newest in", note)

    def test_run_leaves_what_it_cannot_mount_to_harbor(self):
        self.source()
        for arguments in (["-e", "daytona"], ["--env=modal"], ["-p", "tasks"]):
            command, note = self.arguments(arguments, {})
            self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", "--ak", "version=1.2.3", *arguments])
            self.assertIn("Harbor installs it", note)
        command, note = self.arguments(["--ak", "version=7.7.7"], {})
        self.assertEqual(command, ["run", "-a", "tool", "--ae", "QUIET=1", "--ak", "version=7.7.7"])
        self.assertIn("Harbor installs it", note)
        command, note = agents.harbor_arguments("oracle", ["-p", "tasks"], self.tmp)
        self.assertEqual(command, ["run", "-a", "oracle", "-p", "tasks"])

    def test_an_agent_without_a_default_version_is_refused(self):
        self.source()
        path = self.tmp / agents.SOURCES
        for version in ('version = "latest"', ""):
            write(path, path.read_text(encoding="utf-8").replace('version = "1.2.3"', version))
            with self.assertRaises(agents.AgentError):
                agents.load(self.tmp)
            self.source()

    def test_task_paths_extracts_harbor_path_arguments(self):
        self.assertEqual(
            agents.task_paths(["-p", "tasks", "--path=examples/vibclean-hum", "-m", "gpt"]),
            ["tasks", "examples/vibclean-hum"],
        )


class Record(TaskCopy):
    def test_the_hash_covers_task_files_only(self):
        before = record.content_hash(self.task)
        write(self.task / spec.RECORD, "{}\n")
        write(self.task / "tests/.DS_Store")
        write(self.task / "tests/__pycache__/checks.cpython-312.pyc")
        append(self.task / "README.md", "\nmore\n")
        edit(self.task / "task.toml", 'difficulty = "hours"', 'difficulty = "days"')
        edit(self.task / "task.toml", 'release = "format-example"', 'release = "admitted"')
        self.assertEqual(record.content_hash(self.task), before)
        edit(self.task / "task.toml", "timeout_sec = 600.0", "timeout_sec = 900.0")
        self.assertNotEqual(record.content_hash(self.task), before)
        after_timeout = record.content_hash(self.task)
        append(self.task / "instruction.md", "\nmore\n")
        self.assertNotEqual(record.content_hash(self.task), after_timeout)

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
        self.assertEqual(report.errors, [])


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
        source = "FROM a\nRUN one \\\n    && two\n\nWORKDIR /root\n"
        found = text.instructions(source)
        self.assertEqual([keyword for keyword, _ in found], ["FROM", "RUN", "WORKDIR"])
        self.assertEqual(found[-1], ("WORKDIR", "/root"))


class GraderScaffold(Scratch):
    def _load_grade_module(self):
        import importlib.util
        path = spec.SCAFFOLD / "tests" / "grade.py"
        mod_spec = importlib.util.spec_from_file_location("fw_scaffold_grade_test", path)
        mod = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(mod)
        return mod

    def test_prepare_constraint_failure_records_root_cause_and_blocks_downstream(self):
        grade_mod = self._load_grade_module()
        ws = self.tmp / "ws"
        tests_dir = self.tmp / "tests"
        log_dir = self.tmp / "logs"
        ws.mkdir()
        tests_dir.mkdir()
        write(
            tests_dir / "constraints.toml",
            '[[constraint]]\nid = "c1"\ngroup = "goal"\nsource = "request"\nstatement = "first"\nevidence = "e1"\ncheck = "check_a"\n\n'
            '[[constraint]]\nid = "c2"\ngroup = "preserve"\nsource = "workspace"\nstatement = "second"\nevidence = "e2"\ncheck = "check_b"\n',
        )
        write(
            tests_dir / "checks.py",
            "def prepare(ctx):\n    ctx.fail('build timed out after 420 s')\n\n"
            "def check_a(ctx):\n    return 'ok'\n\n"
            "def check_b(ctx):\n    return 'ok'\n",
        )
        reward, records = grade_mod.grade(workspace=ws, tests_dir=tests_dir, log_dir=log_dir)
        self.assertEqual(reward["reward"], 0.0)
        self.assertEqual(reward["failed"], 1.0)
        self.assertEqual(reward["blocked"], 1.0)
        self.assertEqual(records[0]["status"], "failed")
        self.assertTrue(records[0]["root_cause"])
        self.assertEqual(records[1]["status"], "blocked")
        self.assertEqual(records[1]["blocked_by"], ["c1"])
        self.assertTrue((log_dir / "reward.json").is_file())
        self.assertTrue((log_dir / "constraints.json").is_file())

    def test_scratch_and_infra_binary_errors_raise_grader_error(self):
        import errno as _errno
        from unittest import mock

        grade_mod = self._load_grade_module()
        ctx = grade_mod.Context(tests_dir=self.tmp, workspace=self.tmp, scratch_root=self.tmp, drop=False)
        with mock.patch("pathlib.Path.mkdir", side_effect=OSError(_errno.ENOSPC, "No space left on device")):
            with self.assertRaises(grade_mod.GraderError):
                ctx.scratch("full")
        with self.assertRaises(grade_mod.GraderError):
            ctx.run(["definitely-missing-runtime-tool-xyz"], infra_binary=True)
        with self.assertRaises(grade_mod.ConstraintFailed):
            ctx.run(["definitely-missing-candidate-bin-xyz"], infra_binary=False)

    def test_sync_keeps_legacy_grade_until_explicit_upgrade(self):
        import hashlib
        from unittest import mock
        from frontierwork import record

        task = self.copy_task()
        legacy_bytes = b"# legacy grade.py stub\n"
        (task / "tests/grade.py").write_bytes(legacy_bytes)
        legacy_hash = hashlib.sha256(legacy_bytes).hexdigest()
        existing = record.load(task)
        existing["content_sha256"] = record.content_hash(task)
        record.write(task, existing)
        with mock.patch.object(sync, "LEGACY_GRADE_SHA256S", frozenset({legacy_hash})):
            self.assertEqual(sync.stale(task), [])
            self.assertEqual(sync.sync(task), [])
            self.assertEqual(sync.sync(task, upgrade_legacy=True), ["tests/grade.py"])
            self.assertEqual(sync.stale(task), [])


if __name__ == "__main__":
    unittest.main()
