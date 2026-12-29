from __future__ import annotations

import csv
import io
import json
import subprocess
import unittest
from pathlib import Path

from support import Scratch, append, cli, write

from frontierwork import credits, record, rules, spec, sync, validate

BASE_REGISTRY = """schema_version = 1
project = "FrontierWork Test"
freeze_date = "2027-01-31"

[rules]
track_a_points = 1.5
track_b_provider_points = 1.0
track_b_packager_points = 0.5
review_points = 0.25
review_cap = 0.0
bonus_min = 0.5
bonus_max = 0.5
core_threshold = 4.0
contributor_threshold = 1.0

[people.lead-a]
name = "Alice Lead"
github = "alice-lead"
affiliations = ["Alpha Univ", "Beta Lab"]
tier_override = "lead"
roles = ["maintainer", "reviewer"]

[people.lead-b]
name = "Bob Lead"
github = "bob-lead"
affiliations = ["Beta Lab"]
tier_override = "lead"
roles = ["maintainer", "reviewer"]

[people.alice]
name = "Alice Contributor"
github = "alice-dev"
affiliations = ["Gamma Inst"]
roles = ["contributor", "paired_engineer", "reviewer"]

[people.bob]
name = "Bob Contributor"
github = "bob-dev"
affiliations = ["Independent Researcher"]
roles = ["contributor", "senior_reviewer"]

[people.carol]
name = "Carol Expert"
github = "carol-exp"
affiliations = ["Delta Univ", "Gamma Inst"]
orcid = "0009-0001-2345-6789"
profile = "https://orcid.org/0009-0001-2345-6789"
roles = ["contributor"]

[people.dave]
name = "Dave Reviewer"
github = "dave-rev"
affiliations = ["Epsilon Lab"]
roles = ["reviewer"]

[people.eve]
name = "Eve OptOut"
github = "eve-opt"
affiliations = ["Alpha Univ"]
opt_out_authorship = true
roles = ["contributor"]
"""


def make_task(
    root: Path,
    task_id: str,
    credits_toml: str,
    release: str = "admitted",
    *,
    root_dir: str | None = None,
) -> Path:
    parent_name = root_dir or ("lite" if release == "lite" else "tasks")
    task_dir = root / parent_name / task_id
    body = (
        'schema_version = "1.4"\n\n'
        "[task]\n"
        f'name = "frontierwork/{task_id}"\n'
        'version = "0.1.0"\n'
        'description = "Demo task."\n'
        "authors = []\n"
        "keywords = []\n\n"
        "[metadata]\n"
        'field = "testing"\n'
        'origin = "research"\n'
        'difficulty = "days"\n'
        'toolchain = "Python 3.12"\n'
        'interface = "shell"\n'
        'workdir = "code/demo"\n'
        f'release = "{release}"\n'
        "packages = []\n"
    )
    if credits_toml:
        body += "\n" + credits_toml.strip() + "\n"
    write(task_dir / "task.toml", body)
    return task_dir


class CreditsComputation(Scratch):
    def repo(self, registry_text: str = BASE_REGISTRY) -> Path:
        root = self.tmp / "repo"
        write(root / credits.REGISTRY, registry_text)
        return root

    def test_track_a_conservation_and_independent_reviewers(self):
        root = self.repo()
        make_task(
            root,
            "task-equal",
            """[metadata.credits]
track = "track-a"
pr = 10
authors = ["alice", "bob"]
reviewers = ["lead-a", "lead-b"]
""",
        )
        make_task(
            root,
            "task-custom",
            """[metadata.credits]
track = "track-a"
pr = 11
authors = [
  { id = "alice", share = 0.7 },
  { id = "bob", share = 0.3 },
]
reviewers = ["lead-a"]
""",
        )
        make_task(
            root,
            "task-lead",
            """[metadata.credits]
track = "track-a"
pr = 12
authors = ["lead-a"]
reviewers = ["alice", "bob"]
""",
        )
        make_task(
            root,
            "task-lead-b",
            """[metadata.credits]
track = "track-a"
pr = 13
authors = ["lead-b"]
reviewers = ["alice"]
""",
        )
        report = credits.compute(root)
        by_id = {s.person.id: s for s in report.standings}

        self.assertAlmostEqual(by_id["alice"].track_a_points, 1.8)
        self.assertAlmostEqual(by_id["alice"].review_credited, 0.5)
        self.assertAlmostEqual(by_id["alice"].total_points, 2.3)
        self.assertEqual(by_id["alice"].tier, "Contributors")

        self.assertAlmostEqual(by_id["bob"].track_a_points, 1.2)
        self.assertAlmostEqual(by_id["bob"].review_credited, 0.25)
        self.assertAlmostEqual(by_id["bob"].total_points, 1.45)
        self.assertEqual(by_id["bob"].tier, "Contributors")

        self.assertAlmostEqual(by_id["lead-a"].track_a_points, 1.5)
        self.assertAlmostEqual(by_id["lead-a"].review_credited, 0.5)
        self.assertEqual(by_id["lead-a"].tier, "Project Leadership")

        self.assertAlmostEqual(by_id["lead-b"].track_a_points, 1.5)
        self.assertAlmostEqual(by_id["lead-b"].review_credited, 0.25)
        self.assertEqual(by_id["lead-b"].tier, "Project Leadership")

        for row in report.tasks:
            self.assertAlmostEqual(row.base_total, 1.5)

    def test_track_b_one_plus_half_and_multi_splits(self):
        root = self.repo()
        make_task(
            root,
            "tb-one",
            """[metadata.credits]
track = "track-b"
pr = 20
providers = ["carol", "bob"]
packagers = ["alice", "lead-a"]
reviewers = ["lead-b"]
""",
        )
        report = credits.compute(root)
        by_id = {s.person.id: s for s in report.standings}
        self.assertAlmostEqual(by_id["carol"].track_b_provider_points, 0.5)
        self.assertAlmostEqual(by_id["bob"].track_b_provider_points, 0.5)
        self.assertAlmostEqual(by_id["alice"].track_b_packager_points, 0.25)
        self.assertAlmostEqual(by_id["lead-a"].track_b_packager_points, 0.25)
        self.assertAlmostEqual(report.tasks[0].base_total, 1.5)

    def test_invited_reviews_uncapped_without_merged_task_gate(self):
        root = self.repo()
        for idx in range(1, 11):
            make_task(
                root,
                f"t-{idx}",
                f"""[metadata.credits]
track = "track-a"
pr = {100 + idx}
authors = ["lead-a"]
reviewers = ["alice", "dave"]
""",
            )
        make_task(
            root,
            "t-alice",
            """[metadata.credits]
track = "track-a"
pr = 200
authors = ["alice"]
reviewers = ["lead-b"]
""",
        )
        report = credits.compute(root)
        by_id = {s.person.id: s for s in report.standings}

        self.assertTrue(by_id["alice"].review_eligible)
        self.assertAlmostEqual(by_id["alice"].review_raw, 2.5)
        self.assertAlmostEqual(by_id["alice"].review_credited, 2.5)
        self.assertAlmostEqual(by_id["alice"].total_points, 4.0)
        self.assertEqual(by_id["alice"].tier, "Core Contributors")

        self.assertTrue(by_id["dave"].review_eligible)
        self.assertAlmostEqual(by_id["dave"].review_raw, 2.5)
        self.assertAlmostEqual(by_id["dave"].review_credited, 2.5)
        self.assertAlmostEqual(by_id["dave"].review_pending, 0.0)
        self.assertAlmostEqual(by_id["dave"].total_points, 2.5)
        self.assertEqual(by_id["dave"].tier, "Contributors")
        self.assertFalse(any("dave" in w for w in report.warnings))

    def test_bonus_proportional_explicit_and_self_approval_audit(self):
        root = self.repo()
        make_task(
            root,
            "tb-bonus-prop",
            """[metadata.credits]
track = "track-b"
pr = 30
providers = ["carol"]
packagers = ["lead-a"]
reviewers = ["lead-b"]

[metadata.credits.bonus]
points = 0.5
reason = "Weeks-scale offline simulator"
approved_by = "lead-a"
""",
        )
        make_task(
            root,
            "ta-bonus-explicit",
            """[metadata.credits]
track = "track-a"
pr = 31
authors = ["alice", "bob"]
reviewers = ["lead-b"]

[metadata.credits.bonus]
points = 0.5
reason = "Rare cross-domain toolchain"
approved_by = "lead-b"
recipients = [{ id = "alice", share = 0.75 }, { id = "bob", share = 0.25 }]
""",
        )
        report = credits.compute(root)
        by_id = {s.person.id: s for s in report.standings}

        self.assertAlmostEqual(by_id["carol"].bonus_points, round(0.5 * (1.0 / 1.5), 6))
        self.assertAlmostEqual(by_id["lead-a"].bonus_points, round(0.5 * (0.5 / 1.5), 6))
        self.assertEqual(by_id["lead-a"].self_approved_bonus_tasks, ["tb-bonus-prop"])
        self.assertTrue(any("tb-bonus-prop" in w and "beneficiary" in w for w in report.warnings))

        self.assertAlmostEqual(by_id["alice"].bonus_points, 0.375)
        self.assertAlmostEqual(by_id["bob"].bonus_points, 0.125)

    def test_tiers_leadership_separation_opt_out_and_candidates(self):
        root = self.repo(
            BASE_REGISTRY
            + '\n[[acknowledgements]]\nname = "Frank Helper"\naffiliations = ["Zeta Org"]\nnote = "CI triage"\n'
        )
        for idx in range(4):
            make_task(
                root,
                f"core-{idx}",
                f"""[metadata.credits]
track = "track-a"
pr = {300 + idx}
authors = ["alice"]
reviewers = ["lead-a"]
""",
            )
        make_task(
            root,
            "opt-1",
            """[metadata.credits]
track = "track-a"
pr = 310
authors = ["eve"]
reviewers = ["lead-a"]
""",
        )
        make_task(
            root,
            "opt-2",
            """[metadata.credits]
track = "track-a"
pr = 311
authors = ["eve"]
reviewers = ["lead-a"]
""",
        )
        make_task(
            root,
            "carol-1",
            """[metadata.credits]
track = "track-b"
pr = 312
providers = ["carol"]
packagers = ["lead-a"]
reviewers = ["lead-b"]
""",
        )
        make_task(
            root,
            "carol-2",
            """[metadata.credits]
track = "track-b"
pr = 313
providers = ["carol"]
packagers = ["lead-b"]
reviewers = ["lead-a"]
""",
        )
        make_task(
            root,
            "cand-1",
            """[metadata.credits]
track = "track-a"
pr = 314
authors = ["bob"]
""",
            release="candidate",
        )

        admitted = credits.compute(root)
        self.assertEqual([s.person.id for s in admitted.leadership], ["lead-a", "lead-b"])
        self.assertEqual([s.person.id for s in admitted.core], ["alice"])
        self.assertEqual([s.person.id for s in admitted.contributors], ["carol"])
        self.assertEqual([s.person.id for s in admitted.acknowledgements], ["eve"])
        self.assertEqual([a.name for a in admitted.external_acknowledgements], ["Frank Helper"])
        self.assertNotIn("bob", {s.person.id for s in admitted.standings})

        with_cand = credits.compute(root, include_candidates=True)
        self.assertIn("bob", {s.person.id for s in with_cand.standings})

    def test_exports_markdown_json_csv_and_latex(self):
        root = self.repo()
        make_task(
            root,
            "demo-a",
            """[metadata.credits]
track = "track-a"
pr = 7
proposal = 2
authors = ["lead-a"]
reviewers = ["lead-b"]
""",
        )
        make_task(
            root,
            "demo-b",
            """[metadata.credits]
track = "track-b"
pr = 18
proposal = 13
providers = ["carol"]
packagers = ["lead-a"]
reviewers = ["lead-b"]
""",
        )
        make_task(
            root,
            "demo-c",
            """[metadata.credits]
track = "track-b"
pr = 26
proposal = 17
providers = ["carol"]
packagers = ["lead-b"]
reviewers = ["lead-a"]
""",
        )
        report = credits.compute(root)
        out_dir = self.tmp / "exports"
        written = credits.write_exports(report, out_dir)
        self.assertEqual(
            sorted(p.name for p in written),
            ["CREDITS.md", "authors.tex", "credits.json", "credits_people.csv"],
        )

        md = (out_dir / "CREDITS.md").read_text(encoding="utf-8")
        self.assertIn("## Project Leadership", md)
        self.assertIn("| Name | Affiliations | Role |", md)
        self.assertNotIn("## Affiliations", md)
        self.assertIn("## Contributors (≥ 1 credit)", md)
        self.assertIn("Carol Expert", md)
        self.assertIn("Delta Univ; Gamma Inst", md)

        parsed_json = json.loads((out_dir / "credits.json").read_text(encoding="utf-8"))
        self.assertEqual(parsed_json["tiers"]["project_leadership"], ["lead-a", "lead-b"])
        self.assertEqual(parsed_json["tiers"]["contributors"], ["carol"])
        by_json = {p["id"]: p for p in parsed_json["people"]}
        self.assertFalse(by_json["lead-a"]["scored"])
        self.assertIsNone(by_json["lead-a"]["points"])
        self.assertTrue(by_json["carol"]["scored"])
        self.assertAlmostEqual(by_json["carol"]["points"]["total"], 2.0)

        people_rows = list(csv.DictReader(io.StringIO((out_dir / "credits_people.csv").read_text(encoding="utf-8"))))
        self.assertEqual(len(people_rows), 3)
        csv_by_id = {r["id"]: r for r in people_rows}
        self.assertEqual(csv_by_id["lead-a"]["total_points"], "")
        self.assertEqual(csv_by_id["carol"]["total_points"], "2")

        tex = (out_dir / "authors.tex").read_text(encoding="utf-8")
        self.assertIn(r"\textbf{Project Leadership}", tex)
        self.assertIn(r"\textbf{Contributors}", tex)
        self.assertIn(r"Alice Lead$^{1,2}$", tex)
        self.assertIn(r"$^{1}$Alpha Univ", tex)


    def test_readme_contributors_block_syncs_and_checks_drift(self):
        root = self.repo()
        make_task(
            root,
            "demo-r",
            """[metadata.credits]
track = "track-b"
pr = 18
providers = ["carol"]
packagers = ["lead-a"]
reviewers = ["lead-b"]
""",
        )
        make_task(
            root,
            "demo-r2",
            """[metadata.credits]
track = "track-b"
pr = 26
providers = ["carol"]
packagers = ["lead-b"]
reviewers = ["lead-a"]
""",
        )
        readme = root / credits.README_DOC
        write(
            readme,
            "# Demo\n\n## Contributors\n\n"
            f"{credits.README_START}\nstale\n{credits.README_END}\n",
        )
        changed = sync.sync_contributor_docs(root)
        self.assertEqual(changed, [credits.DOC, credits.README_DOC])
        self.assertEqual(sync.sync_contributor_docs(root), [])

        synced = readme.read_text(encoding="utf-8")
        self.assertIn("Alice Lead", synced)
        self.assertIn("Carol Expert", synced)
        self.assertIn("Delta Univ; Gamma Inst", synced)
        self.assertIn("CONTRIBUTORS.md", synced)

        clean = rules.Report(root, ".")
        credits.check(clean, root)
        self.assertEqual(clean.errors, [])

        write(readme, synced.replace("Carol Expert", "Edited Name"))
        drifted = rules.Report(root, ".")
        credits.check(drifted, root)
        self.assertIn("repo-contributors-doc", drifted.ids())

    def test_lite_tasks_award_zero_points_and_list_in_acknowledgements(self):
        root = self.repo()
        make_task(
            root,
            "easy-lite",
            """[metadata.credits]
track = "track-a"
pr = 51
authors = ["bob"]
reviewers = ["dave"]
""",
            release="lite",
        )
        make_task(root, "bare-lite", "", release="lite")
        report = credits.compute(root)
        by_id = {s.person.id: s for s in report.standings}

        self.assertEqual(len(report.lite_tasks), 2)
        self.assertIn("bob", by_id)
        self.assertAlmostEqual(by_id["bob"].total_points, 0.0)
        self.assertAlmostEqual(by_id["bob"].track_a_points, 0.0)
        self.assertEqual(by_id["bob"].merged_tasks, [])
        self.assertEqual(by_id["bob"].lite_tasks, ["easy-lite"])
        self.assertEqual(by_id["bob"].tier, "Acknowledgements")
        self.assertEqual([s.person.id for s in report.acknowledgements], ["bob"])
        self.assertEqual(report.core, [])
        self.assertEqual(report.contributors, [])
        self.assertNotIn("dave", by_id)

        md = credits.render_markdown(report)
        self.assertIn("2 lite tasks (0 pts)", md)
        self.assertIn("## Lite Tasks (0 pts · Acknowledgements)", md)
        self.assertIn("[easy-lite](lite/easy-lite/)", md)
        self.assertIn("[bare-lite](lite/bare-lite/)", md)
        self.assertIn("Lite task: easy-lite (0 pts)", md)

        readme_block = credits.render_readme_contributors(report)
        self.assertIn("**Acknowledgements:** Bob Contributor", readme_block)
        self.assertNotIn(">Contributors<", readme_block)

        tex = credits.render_latex(report)
        self.assertIn("Bob Contributor", tex)
        self.assertIn(r"\paragraph{Acknowledgements}", tex)

        parsed = json.loads(credits.render_json(report))
        self.assertEqual(parsed["summary"]["lite_tasks"], 2)
        self.assertEqual(len(parsed["lite_tasks"]), 2)
        self.assertEqual(parsed["lite_tasks"][0]["points"], 0.0)
        bob_json = next(p for p in parsed["people"] if p["id"] == "bob")
        self.assertEqual(bob_json["lite_tasks"], ["easy-lite"])
        self.assertEqual(bob_json["points"]["total"], 0.0)

        rows = list(csv.DictReader(io.StringIO(credits.render_people_csv(report))))
        bob_csv = next(r for r in rows if r["id"] == "bob")
        self.assertEqual(bob_csv["total_points"], "0")
        self.assertEqual(bob_csv["merged_tasks"], "0")
        self.assertEqual(bob_csv["lite_task_ids"], "easy-lite")

        clean = rules.Report(root, ".")
        sync.sync_contributor_docs(root)
        credits.check(clean, root)
        self.assertEqual(clean.errors, [])


class CreditsValidation(Scratch):
    def repo(self, registry_text: str = BASE_REGISTRY) -> Path:
        root = self.tmp / "vrepo"
        write(root / credits.REGISTRY, registry_text)
        return root

    def check_task_errors(self, root: Path, task_dir: Path) -> list[str]:
        task = spec.load_task(task_dir)
        report = rules.Report(root, task.task_id)
        credits.check_task(report, task)
        return report.errors

    def test_invalid_registry_entries_are_rejected(self):
        bad_cases = (
            ("dirty-affiliation", BASE_REGISTRY.replace('"Gamma Inst"', '"N/A"')),
            ("lowercase-independent", BASE_REGISTRY.replace('"Independent Researcher"', '"independent"')),
            ("email-field", BASE_REGISTRY + '\n[people.leak]\nname = "Leak"\nemail = "a@b.com"\naffiliations = ["X"]\n'),
            ("duplicate-github", BASE_REGISTRY + '\n[people.dup]\nname = "Dup"\ngithub = "Alice-Dev"\naffiliations = ["X"]\n'),
            ("bad-orcid", BASE_REGISTRY.replace("0009-0001-2345-6789", "not-an-orcid")),
            ("non-conserved-rules", BASE_REGISTRY.replace("track_b_packager_points = 0.5", "track_b_packager_points = 0.75")),
            ("negative-review-cap", BASE_REGISTRY.replace("review_cap = 0.0", "review_cap = -1.0")),
        )
        for label, content in bad_cases:
            with self.subTest(case=label):
                root = self.tmp / f"bad-{label}"
                write(root / credits.REGISTRY, content)
                report = rules.Report(root, ".")
                credits.check(report, root)
                self.assertIn("repo-contributors", report.ids())

    def test_invalid_task_credits_are_rejected(self):
        root = self.repo()
        cases = (
            ("missing-on-admitted", ""),
            ("bad-share-sum", "[metadata.credits]\ntrack = 'track-a'\nauthors = [{ id = 'alice', share = 0.6 }, { id = 'bob', share = 0.2 }]\n"),
            ("mixed-shares", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['alice', { id = 'bob', share = 0.5 }]\n"),
            ("self-review", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['alice']\nreviewers = ['alice']\n"),
            ("tb-overlap", "[metadata.credits]\ntrack = 'track-b'\nproviders = ['alice']\npackagers = ['alice']\n"),
            ("unregistered-person", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['ghost']\n"),
            ("unauthorized-packager", "[metadata.credits]\ntrack = 'track-b'\nproviders = ['carol']\npackagers = ['bob']\n"),
            ("unauthorized-reviewer", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['alice']\nreviewers = ['carol']\n"),
            ("bonus-too-high", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['alice']\n[metadata.credits.bonus]\npoints = 1.0\nreason = 'big'\napproved_by = 'lead-a'\n"),
            ("bonus-non-maintainer", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['alice']\n[metadata.credits.bonus]\npoints = 0.5\nreason = 'big'\napproved_by = 'bob'\n"),
            ("bonus-outsider", "[metadata.credits]\ntrack = 'track-a'\nauthors = ['alice']\n[metadata.credits.bonus]\npoints = 0.5\nreason = 'big'\napproved_by = 'lead-a'\nrecipients = ['bob']\n"),
        )
        for label, block in cases:
            with self.subTest(case=label):
                task_dir = make_task(root, f"bad-{label}", block)
                errs = self.check_task_errors(root, task_dir)
                self.assertTrue(errs, label)

        lite_ok = make_task(root, "lite-no-credits", "", release="lite")
        self.assertEqual(self.check_task_errors(root, lite_ok), [])

        lite_bonus = make_task(
            root,
            "lite-with-bonus",
            """[metadata.credits]
track = "track-a"
authors = ["alice"]

[metadata.credits.bonus]
points = 0.5
reason = "Should be forbidden on lite"
approved_by = "lead-a"
""",
            release="lite",
        )
        bonus_errs = self.check_task_errors(root, lite_bonus)
        self.assertTrue(any("0 points" in e for e in bonus_errs), bonus_errs)

        lite_ghost = make_task(
            root,
            "lite-ghost",
            """[metadata.credits]
track = "track-a"
authors = ["ghost"]
""",
            release="lite",
        )
        self.assertTrue(self.check_task_errors(root, lite_ghost))

    def test_credits_do_not_change_admission_content_hash(self):
        task = self.copy_task("hash-check")
        before = record.content_hash(task)
        append(
            task / "task.toml",
            '\n[metadata.credits]\ntrack = "track-a"\nauthors = ["Jeffjeno"]\nreviewers = ["Dcx-swjtu"]\n',
        )
        self.assertEqual(record.content_hash(task), before)
        self.assertEqual(validate.validate(task).errors, [])


class CreditsGitHubHelpers(Scratch):
    def test_parse_proposal_author_strips_email_and_extracts_fields(self):
        body_13 = """### Metadata
- **Contribution Track:** Track B — Domain Expert Co-Build
- **Proposer GitHub:** @1105623876

### Author Information
- **Author:** Yiwei Weng
- **Email:** private@example.com
- **Affiliation:** Wuhan University; Shanghai Innovation Institute
- **Profile:** https://orcid.org/0009-0002-8512-3810
- **GitHub:** @1105623876
"""
        entry = credits.parse_proposal_author(body_13)
        self.assertEqual(entry["id"], "1105623876")
        self.assertEqual(entry["name"], "Yiwei Weng")
        self.assertEqual(entry["github"], "1105623876")
        self.assertEqual(entry["affiliations"], ["Wuhan University", "Shanghai Innovation Institute"])
        self.assertEqual(entry["orcid"], "0009-0002-8512-3810")
        self.assertEqual(entry["track"], "track-b")
        snippet = credits.format_person_toml(entry)
        self.assertNotIn("private@example.com", snippet)
        self.assertIn("[people.1105623876]", snippet)

        body_45 = """### Metadata
- **Contribution Track:** Track A — Independent Engineering
- **Proposer GitHub:** None provided

### Author Information
- **Author:** Xuanwei Shi
- **Email:** secret@example.edu
- **Affiliation:** Texas A&M University & Tsinghua University
- **Profile:** https://github.com/sxw1174
- **GitHub:** None provided
"""
        entry_45 = credits.parse_proposal_author(body_45)
        self.assertEqual(entry_45["id"], "sxw1174")
        self.assertEqual(entry_45["github"], "sxw1174")
        self.assertEqual(entry_45["affiliations"], ["Texas A&M University", "Tsinghua University"])
        self.assertEqual(entry_45["track"], "track-a")

    def test_verify_github_checks_merged_and_approved(self):
        root = self.tmp / "ghrepo"
        write(root / credits.REGISTRY, BASE_REGISTRY)
        make_task(
            root,
            "ok-task",
            """[metadata.credits]
track = "track-a"
pr = 7
authors = ["lead-a"]
reviewers = ["lead-b"]
""",
        )
        report = credits.compute(root)

        def fake_ok(cmd, **_kwargs):
            payload = {
                "number": 7,
                "state": "MERGED",
                "reviews": [{"author": {"login": "bob-lead"}, "state": "APPROVED"}],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        ok, rows = credits.verify_github(report, run_fn=fake_ok)
        self.assertTrue(ok)
        self.assertTrue(rows[0]["ok"])

        def fake_bad(cmd, **_kwargs):
            payload = {
                "number": 7,
                "state": "OPEN",
                "reviews": [{"author": {"login": "bob-lead"}, "state": "COMMENTED"}],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        ok_bad, rows_bad = credits.verify_github(report, run_fn=fake_bad)
        self.assertFalse(ok_bad)
        self.assertEqual(len(rows_bad[0]["issues"]), 2)

    def test_cli_credits_formats_on_real_repo(self):
        for fmt in ("markdown", "json", "csv", "latex"):
            with self.subTest(fmt=fmt):
                done = cli("credits", "--format", fmt)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.strip())
        sync.sync_contributors(spec.REPO_ROOT)


if __name__ == "__main__":
    unittest.main()
