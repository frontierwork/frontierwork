from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CI_DIR = REPO_ROOT / "scripts" / "ci"
if str(CI_DIR) not in sys.path:
    sys.path.insert(0, str(CI_DIR))


def _load_ci(name: str):
    spec = importlib.util.spec_from_file_location(name, CI_DIR / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


common = _load_ci("common")
discord_notify = _load_ci("discord_notify")
pr_confirm = _load_ci("pr_confirm")
pr_land = _load_ci("pr_land")
pr_overview = _load_ci("pr_overview")
review_labels = _load_ci("review_labels")

SHA_1 = "1111111111111111111111111111111111111111"
SHA_2 = "2222222222222222222222222222222222222222"
MERGE_SHA = "9999999999999999999999999999999999999999"
PART_SHA = "a" * 64
SAMPLE_DATA_JSON = {
    "format": 1,
    "parts": {
        "environment/workspace": {"sha256": PART_SHA, "bytes": 4096, "files": 3},
    },
}
SAMPLE_MANIFEST = {
    "format": 1,
    "task_id": "demo-task",
    "parts": {
        "environment/workspace": {"sha256": PART_SHA, "bytes": 4096, "files": 3},
    },
    "archives": {
        "runtime.tar.zst": {"bytes": 2097152, "sha256": "b" * 64},
        "admit.tar.zst": {"bytes": 1048576, "sha256": "c" * 64},
    },
}
SAMPLE_TASK_TOML = (
    'schema_version = "1.4"\n\n'
    "[task]\n"
    'name = "frontierwork/demo-task"\n'
    'version = "0.1.0"\n'
    'description = "Demo task."\n\n'
    "[metadata]\n"
    'field = "systems"\n'
    'origin = "industry"\n'
    'difficulty = "hours"\n'
    'toolchain = "python3"\n'
    'interface = "shell"\n'
    'workdir = "code/demo"\n'
    'release = "candidate"\n'
    "packages = []\n"
)


class _FakeResp:
    def __init__(self, payload: dict | list, status: int = 200):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_err(url: str, code: int, payload: dict | None = None) -> urllib.error.HTTPError:
    body = json.dumps(payload or {"message": "error"}).encode("utf-8")
    return urllib.error.HTTPError(url, code, "Error", {}, io.BytesIO(body))


def _b64(text: str) -> dict:
    return {"content": base64.b64encode(text.encode("utf-8")).decode("ascii")}


class StateLabelAndDiscordSignoffTest(unittest.TestCase):
    def test_state_labels_include_waiting_on_provider(self):
        self.assertEqual(
            common.STATE_LABELS,
            ("waiting on reviewer", "waiting on author", "waiting on provider", "ready"),
        )
        self.assertEqual(review_labels.STATE_LABELS, common.STATE_LABELS)

    def test_new_task_approved_transitions_to_waiting_on_provider_and_notifies_discord(self):
        calls: list[tuple[str, str, object]] = []
        discord_posts: list[tuple[str, str, dict]] = []
        labels = ["new task", "waiting on reviewer"]
        pr_comments: list[dict] = []

        def fake_api(path, token, method="GET", body=None):
            calls.append((method, path, body))
            if method == "GET" and path.endswith("/issues/18"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "DELETE" and "/issues/18/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                if name in labels:
                    labels.remove(name)
                return 200, {}
            if method == "POST" and path.endswith("/issues/18/labels"):
                for lbl in body["labels"]:
                    if lbl not in labels:
                        labels.append(lbl)
                return 200, {}
            if method == "GET" and path.endswith("/pulls/18/reviews?per_page=100"):
                return 200, [{"user": {"login": "reviewer1"}, "state": "APPROVED"}]
            if method == "GET" and path.endswith("/issues/18/comments?per_page=100"):
                return 200, list(pr_comments)
            if method == "POST" and path.endswith("/issues/18/comments"):
                item = {"id": 501, "user": {"login": "github-actions[bot]"}, "body": body["body"]}
                pr_comments.append(item)
                return 201, item
            if method == "PATCH" and path.endswith("/issues/comments/501"):
                pr_comments[0]["body"] = body["body"]
                return 200, pr_comments[0]
            if method == "GET" and path.endswith("/issues/4"):
                return 200, {
                    "number": 4,
                    "title": "Demo task proposal",
                    "user": {"login": "intake-bot[bot]"},
                    "body": "- **Proposer GitHub:** @provider1\n",
                    "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}],
                }
            if method == "GET" and path.endswith("/issues/4/comments?per_page=100"):
                return 200, [
                    {
                        "id": 99,
                        "body": "<!-- frontierwork-proposal-review -->\n<!-- frontierwork-discord:msg=888001:thread=888001 -->",
                    }
                ]
            return 200, {}

        def fake_files(repo, pr_num, token):
            return [{"filename": "tasks/demo-task/task.toml", "status": "added"}]

        def fake_discord(webhook, *, thread_id, embed, opener=None):
            discord_posts.append((webhook, thread_id, embed))
            return {"message_id": "777", "thread_id": thread_id}

        event = {
            "pull_request": {
                "number": 18,
                "state": "open",
                "draft": False,
                "title": "Add demo-task",
                "html_url": "https://github.com/frontierwork/frontierwork/pull/18",
                "user": {"login": "contributor1"},
                "head": {"sha": SHA_1},
                "body": "Proposal: #4\nPaired HF PR: `refs/pr/13`\n",
            },
            "review": {"user": {"login": "reviewer1"}, "state": "approved"},
        }
        review_labels.process_event(
            "frontierwork/frontierwork",
            "pull_request_review",
            event,
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=fake_files,
            is_maintainer_fn=lambda r, u, t: u == "reviewer1",
            existing_tasks_fn=set,
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            discord_post_fn=fake_discord,
        )

        self.assertIn("waiting on provider", labels)
        self.assertNotIn("ready", labels)
        self.assertNotIn("waiting on reviewer", labels)
        self.assertEqual(len(pr_comments), 1)
        self.assertIn(common.CANARY_GUID, pr_comments[0]["body"])
        self.assertIn(f"frontierwork-provider-signoff:sha={SHA_1}:reviewer=reviewer1", pr_comments[0]["body"])
        self.assertIn("/confirm", pr_comments[0]["body"])
        self.assertIn(
            "https://huggingface.co/datasets/frontierwork/frontierwork-data/tree/refs%2Fpr%2F13/demo-task",
            pr_comments[0]["body"],
        )

        self.assertEqual(len(discord_posts), 1)
        wh, tid, embed = discord_posts[0]
        self.assertEqual(wh, "https://discord.test/api/webhooks/1/tok")
        self.assertEqual(tid, "888001")
        fields = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertIn(SHA_1, fields["Commit (`head_sha`)"])
        self.assertIn("refs%2Fpr%2F13/demo-task", fields["Hugging Face Data"])
        self.assertIn("Privacy", fields["Final Sign-Off Checklist"])
        self.assertIn("/confirm", fields["How to Confirm"])

        review_labels.process_event(
            "frontierwork/frontierwork",
            "pull_request_review",
            event,
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=fake_files,
            is_maintainer_fn=lambda r, u, t: u == "reviewer1",
            existing_tasks_fn=set,
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            discord_post_fn=fake_discord,
        )
        self.assertEqual(len(discord_posts), 1)

    def test_already_confirmed_sha_stays_ready_on_second_approval(self):
        labels = ["new task", "ready"]
        discord_posts: list[object] = []

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/issues/18"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "GET" and path.endswith("/pulls/18/reviews?per_page=100"):
                return 200, [
                    {"user": {"login": "reviewer1"}, "state": "APPROVED"},
                    {"user": {"login": "reviewer2"}, "state": "APPROVED"},
                ]
            if method == "GET" and path.endswith("/issues/18/comments?per_page=100"):
                return 200, [
                    {
                        "id": 600,
                        "user": {"login": "github-actions[bot]"},
                        "body": common.format_confirm_marker(SHA_1, "provider1", ""),
                    }
                ]
            return 200, {}

        review_labels.process_event(
            "frontierwork/frontierwork",
            "pull_request_review",
            {
                "pull_request": {
                    "number": 18,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": SHA_1},
                    "body": "Proposal: #4",
                },
                "review": {"user": {"login": "reviewer2"}, "state": "approved"},
            },
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            is_maintainer_fn=lambda r, u, t: True,
            existing_tasks_fn=set,
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            discord_post_fn=lambda *a, **kw: discord_posts.append(a),
        )
        self.assertIn("ready", labels)
        self.assertNotIn("waiting on provider", labels)
        self.assertEqual(discord_posts, [])

    def test_non_new_task_approved_transitions_directly_to_ready(self):
        for kind_files, existing in (
            ([{"filename": "scripts/ci/common.py", "status": "modified"}], set()),
            ([{"filename": "tasks/existing-task/tests/checks.py", "status": "modified"}], {"existing-task"}),
        ):
            labels = ["waiting on reviewer"]
            discord_posts: list[object] = []

            def fake_api(path, token, method="GET", body=None):
                if method == "GET" and path.endswith("/issues/20"):
                    return 200, {"labels": [{"name": n} for n in labels]}
                if method == "DELETE" and "/issues/20/labels/" in path:
                    name = path.rsplit("/", 1)[-1].replace("%20", " ")
                    if name in labels:
                        labels.remove(name)
                    return 200, {}
                if method == "POST" and path.endswith("/issues/20/labels"):
                    labels.extend(body["labels"])
                    return 200, {}
                if method == "GET" and path.endswith("/pulls/20/reviews?per_page=100"):
                    return 200, [{"user": {"login": "maint1"}, "state": "APPROVED"}]
                return 200, {}

            review_labels.process_event(
                "frontierwork/frontierwork",
                "pull_request_review",
                {
                    "pull_request": {"number": 20, "state": "open", "draft": False, "head": {"sha": SHA_1}, "body": ""},
                    "review": {"user": {"login": "maint1"}, "state": "approved"},
                },
                "test-gh-token",
                api_fn=fake_api,
                list_files_fn=lambda r, n, t, files=kind_files: files,
                is_maintainer_fn=lambda r, u, t: u == "maint1",
                existing_tasks_fn=lambda ex=existing: ex,
                discord_webhook="https://discord.test/api/webhooks/1/tok",
                discord_post_fn=lambda *a, **kw: discord_posts.append(a),
            )
            self.assertEqual(labels, ["ready"])
            self.assertEqual(discord_posts, [])

    def test_synchronize_changes_requested_and_ci_failure_reset_provider_and_ready(self):
        labels = ["new task", "waiting on provider"]

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/issues/18"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "DELETE" and "/issues/18/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                if name in labels:
                    labels.remove(name)
                return 200, {}
            if method == "POST" and path.endswith("/issues/18/labels"):
                labels.extend(body["labels"])
                return 200, {}
            return 200, {}

        files_fn = lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}]
        review_labels.process_event(
            "frontierwork/frontierwork",
            "pull_request_target",
            {"action": "synchronize", "pull_request": {"number": 18, "state": "open", "draft": False}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on reviewer"])

        labels[:] = ["new task", "ready"]
        review_labels.process_event(
            "frontierwork/frontierwork",
            "pull_request_review",
            {
                "pull_request": {"number": 18, "state": "open", "draft": False},
                "review": {"user": {"login": "reviewer1"}, "state": "changes_requested"},
            },
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            is_maintainer_fn=lambda r, u, t: u == "reviewer1",
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on author"])

        labels[:] = ["new task", "ready"]
        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"conclusion": "failure"}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            resolve_prs_fn=lambda r, wf, t: [{"number": 18, "state": "open", "draft": False, "labels": [{"name": "ready"}]}],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on author"])

    def test_pr_overview_displays_landing_notice_for_new_task_with_data_json(self):
        row = {
            "task_id": "demo-task",
            "field": "systems",
            "origin": "industry",
            "interface": "shell",
            "difficulty": "hours",
            "release": "candidate",
            "packages": "none",
            "constraints": "3 total (`1` goal / `1` preserve / `1` valid)",
            "admission": "✅ admitted (`docker`, `linux/amd64`, 4 runs)",
            "data_status": "1 parts (1.0 MiB unpacked) · ✅ Verified",
            "has_data_json": True,
        }
        md_with = pr_overview.render_overview_markdown(
            pr_kind="new task",
            head_sha=SHA_1,
            proposal_status="✅ Approved proposal `#4`",
            task_rows=[row],
            proposal_ok=True,
        )
        self.assertIn("Landing Notice", md_with)
        self.assertIn("/confirm", md_with)
        self.assertIn("/land", md_with)
        self.assertIn("raw **Merge**", md_with)

        row_no_data = dict(row, has_data_json=False, data_status="⚠️ Missing `data.json`")
        md_without = pr_overview.render_overview_markdown(
            pr_kind="new task",
            head_sha=SHA_1,
            proposal_status="✅ Approved proposal `#4`",
            task_rows=[row_no_data],
            proposal_ok=True,
        )
        self.assertNotIn("Landing Notice", md_without)

    def test_discord_post_thread_embed_and_graceful_noop(self):
        noop1 = discord_notify.post_thread_embed("", thread_id="123", embed={"title": "x"})
        noop2 = discord_notify.post_thread_embed("https://discord.test/api/webhooks/1/tok", thread_id="", embed={"title": "x"})
        self.assertEqual(noop1.get("skipped"), "true")
        self.assertEqual(noop2.get("skipped"), "true")

        seen: list[tuple[str, str, dict]] = []

        def fake_open(req, timeout=20):
            seen.append((req.get_method(), req.full_url, json.loads(req.data.decode("utf-8"))))
            return _FakeResp({"id": "555"})

        res = discord_notify.post_thread_embed(
            "https://discord.test/api/webhooks/1/tok",
            thread_id="888001",
            embed={"title": "Sign-Off"},
            opener=fake_open,
        )
        self.assertEqual(res, {"message_id": "555", "thread_id": "888001"})
        self.assertEqual(seen[0][0], "POST")
        self.assertIn("thread_id=888001", seen[0][1])
        self.assertEqual(seen[0][2], {"embeds": [{"title": "Sign-Off"}]})


class ProviderConfirmTest(unittest.TestCase):
    def test_parse_confirm_command_variants_and_markdown_ignoring(self):
        ignored = "> /confirm\n```\n/confirm --by bob\n```\nPlease run `/confirm` after reviewing.\n"
        self.assertEqual(pr_confirm.parse_confirm_command(ignored), (False, "", ""))

        self.assertEqual(pr_confirm.parse_confirm_command("Looks great!\n/confirm\n"), (True, "", ""))
        self.assertEqual(
            pr_confirm.parse_confirm_command('/confirm --by "Dr. Jane Doe"'),
            (True, "Dr. Jane Doe", ""),
        )
        self.assertEqual(
            pr_confirm.parse_confirm_command("/confirm --by=Alice Smith"),
            (True, "Alice Smith", ""),
        )
        matched, _, err = pr_confirm.parse_confirm_command("/confirm --by")
        self.assertTrue(matched)
        self.assertIn("Missing provider name", err)

        matched2, _, err2 = pr_confirm.parse_confirm_command("/confirm --unknown")
        self.assertTrue(matched2)
        self.assertIn("Unsupported", err2)

    def _run_confirm(
        self,
        *,
        actor: str,
        comment_body: str,
        pr_overrides: dict | None = None,
        reviews: list[dict] | None = None,
        check_runs: list[dict] | None = None,
        collaborators: dict[str, str] | None = None,
        proposal: dict | None = None,
        discord_thread: str = "888001",
        webhook: str = "https://discord.test/api/webhooks/1/tok",
    ):
        labels = ["new task", "waiting on provider"]
        posted_comments: list[str] = []
        discord_posts: list[tuple[str, dict]] = []
        pr = {
            "number": 18,
            "state": "open",
            "draft": False,
            "title": "Add demo-task",
            "html_url": "https://github.com/frontierwork/frontierwork/pull/18",
            "user": {"login": "pr-author"},
            "head": {"sha": SHA_1},
            "body": "Proposal: #4\nPaired HF PR: `refs/pr/13`",
        }
        if pr_overrides:
            pr.update(pr_overrides)
        perms = collaborators if collaborators is not None else {"reviewer1": "write", "maint1": "maintain"}
        rev_list = reviews if reviews is not None else [{"user": {"login": "reviewer1"}, "state": "APPROVED"}]
        runs = (
            check_runs
            if check_runs is not None
            else [
                {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
            ]
        )
        prop_obj = (
            proposal
            if proposal is not None
            else {
                "number": 4,
                "user": {"login": "intake-bot[bot]"},
                "body": "- **Proposer GitHub:** @prop-author\n",
                "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}],
            }
        )

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/pulls/18"):
                return 200, pr
            if method == "GET" and path.endswith("/issues/18"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "DELETE" and "/issues/18/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                if name in labels:
                    labels.remove(name)
                return 200, {}
            if method == "POST" and path.endswith("/issues/18/labels"):
                labels.extend(body["labels"])
                return 200, {}
            if method == "POST" and path.endswith("/issues/18/comments"):
                posted_comments.append(body["body"])
                return 201, {"id": 900, "body": body["body"]}
            if method == "GET" and "/collaborators/" in path:
                who = path.split("/collaborators/", 1)[1].split("/", 1)[0]
                return 200, {"permission": perms.get(who, "read")}
            if method == "GET" and path.endswith("/pulls/18/reviews?per_page=100"):
                return 200, rev_list
            if method == "GET" and f"/commits/{pr['head']['sha']}/check-runs" in path:
                return 200, {"check_runs": runs}
            if method == "GET" and path.endswith("/issues/4"):
                return 200, prop_obj
            if method == "GET" and path.endswith("/issues/4/comments?per_page=100"):
                if discord_thread:
                    return 200, [
                        {
                            "id": 99,
                            "body": f"<!-- frontierwork-proposal-review -->\n<!-- frontierwork-discord:msg={discord_thread}:thread={discord_thread} -->",
                        }
                    ]
                return 200, []
            return 200, {}

        event = {
            "issue": {"number": 18, "pull_request": {"url": "https://api.github.com/repos/frontierwork/frontierwork/pulls/18"}},
            "comment": {"id": 321, "user": {"login": actor}, "body": comment_body},
        }
        rc = pr_confirm.process_confirm_event(
            "frontierwork/frontierwork",
            event,
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            existing_tasks_fn=set,
            discord_webhook=webhook,
            discord_post_fn=lambda wh, *, thread_id, embed, opener=None: discord_posts.append((thread_id, embed)) or {},
        )
        return rc, labels, posted_comments, discord_posts

    def test_confirm_authorized_callers_and_discord_update(self):
        for actor, cmd, expected_delegate in (
            ("pr-author", "/confirm", ""),
            ("prop-author", "/confirm", ""),
            ("maint1", "/confirm --by Dr. Ada", "Dr. Ada"),
        ):
            rc, labels, comments, dposts = self._run_confirm(actor=actor, comment_body=cmd)
            self.assertEqual(rc, 0)
            self.assertIn("ready", labels)
            self.assertNotIn("waiting on provider", labels)
            self.assertEqual(len(comments), 1)
            self.assertIn(common.CANARY_GUID, comments[0])
            expected_marker = f"<!-- frontierwork-provider-confirm:sha={SHA_1}:by={actor}:delegate={expected_delegate} -->"
            self.assertIn(expected_marker, comments[0])
            self.assertEqual(len(dposts), 1)
            self.assertEqual(dposts[0][0], "888001")

    def test_confirm_rejects_unauthorized_and_unprivileged_delegate(self):
        rc, labels, comments, dposts = self._run_confirm(actor="stranger", comment_body="/confirm")
        self.assertEqual(rc, 0)
        self.assertIn("waiting on provider", labels)
        self.assertNotIn("ready", labels)
        self.assertIn("not authorized", comments[0])
        self.assertEqual(dposts, [])

        rc2, labels2, comments2, _ = self._run_confirm(actor="pr-author", comment_body="/confirm --by Someone")
        self.assertEqual(rc2, 0)
        self.assertNotIn("ready", labels2)
        self.assertIn("cannot use `--by`", comments2[0])

    def test_confirm_enforces_preconditions(self):
        _, labels1, comments1, _ = self._run_confirm(
            actor="pr-author",
            comment_body="/confirm",
            pr_overrides={"draft": True},
        )
        self.assertNotIn("ready", labels1)
        self.assertIn("draft", comments1[0])

        _, labels2, comments2, _ = self._run_confirm(
            actor="pr-author",
            comment_body="/confirm",
            reviews=[
                {"user": {"login": "reviewer1"}, "state": "APPROVED"},
                {"user": {"login": "maint1"}, "state": "CHANGES_REQUESTED"},
            ],
        )
        self.assertNotIn("ready", labels2)
        self.assertIn("CHANGES_REQUESTED", comments2[0])

        _, labels3, comments3, _ = self._run_confirm(
            actor="pr-author",
            comment_body="/confirm",
            reviews=[{"user": {"login": "sockpuppet"}, "state": "APPROVED"}],
        )
        self.assertNotIn("ready", labels3)
        self.assertIn("not `APPROVED`", comments3[0])

        _, labels4, comments4, _ = self._run_confirm(
            actor="pr-author",
            comment_body="/confirm",
            check_runs=[
                {"id": 1, "name": "check", "status": "completed", "conclusion": "failure"},
                {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
            ],
        )
        self.assertNotIn("ready", labels4)
        self.assertIn("`check` is `failure`", comments4[0])


class PrLandWorkflowTest(unittest.TestCase):
    def test_parse_land_command_and_flip_release(self):
        self.assertEqual(pr_land.parse_land_command("> /land\n```\n/land\n```\n`/land`\n"), (False, False, ""))
        self.assertEqual(pr_land.parse_land_command("/land"), (True, False, ""))
        self.assertEqual(pr_land.parse_land_command("/land --dry-run"), (True, True, ""))
        matched, _, err = pr_land.parse_land_command("/land --force")
        self.assertTrue(matched)
        self.assertIn("Unsupported", err)

        updated, changed = pr_land.flip_release_to_admitted(SAMPLE_TASK_TOML)
        self.assertTrue(changed)
        self.assertIn('release = "admitted"', updated)
        self.assertNotIn('release = "candidate"', updated)

        updated2, changed2 = pr_land.flip_release_to_admitted(updated)
        self.assertFalse(changed2)
        self.assertEqual(updated2, updated)

        with self.assertRaises(ValueError):
            pr_land.flip_release_to_admitted(SAMPLE_TASK_TOML.replace('"candidate"', '"format-example"'))

    def test_gate_allows_maintain_admin_and_rejects_write(self):
        outputs: dict[str, str] = {}
        posted: list[str] = []
        perms = {"admin1": "admin", "maint1": "maintain", "writer1": "write", "outsider": "read"}

        def fake_api(path, token, method="GET", body=None):
            if "/collaborators/" in path:
                who = path.split("/collaborators/", 1)[1].split("/", 1)[0]
                return 200, {"permission": perms.get(who, "read")}
            if method == "POST" and path.endswith("/comments"):
                posted.append(body["body"])
                return 201, {"id": 1}
            return 200, {}

        for user, expect_run in (("maint1", "true"), ("admin1", "true"), ("writer1", "false"), ("outsider", "false")):
            outputs.clear()
            posted.clear()
            ev = {
                "issue": {"number": 18, "pull_request": {"url": "x"}},
                "comment": {"id": 5, "user": {"login": user}, "body": "/land --dry-run"},
            }
            rc = pr_land.run_gate(
                "frontierwork/frontierwork",
                "issue_comment",
                ev,
                "test-gh-token",
                api_fn=fake_api,
                write_output_fn=outputs.update,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(outputs.get("should_run"), expect_run)
            if expect_run == "true":
                self.assertEqual(outputs.get("dry_run"), "true")
                self.assertEqual(outputs.get("pr_number"), "18")
            else:
                self.assertEqual(len(posted), 1)
                self.assertIn("maintain", posted[0])
                self.assertIn(common.CANARY_GUID, posted[0])

        outputs.clear()
        rc_wd = pr_land.run_gate(
            "frontierwork/frontierwork",
            "workflow_dispatch",
            {"inputs": {"pr_number": "18", "dry_run": "false"}},
            "test-gh-token",
            github_actor="maint1",
            api_fn=fake_api,
            write_output_fn=outputs.update,
        )
        self.assertEqual(rc_wd, 0)
        self.assertEqual(outputs, {"should_run": "true", "pr_number": "18", "dry_run": "false", "actor": "maint1"})

    def _make_land_harness(
        self,
        *,
        pr_kind: str = "new task",
        release: str = "candidate",
        has_data: bool = True,
        hf_already_on_main: bool = False,
        hf_pr_status: str = "open",
        hf_manifest_override: dict | None = None,
        behind_by: int = 0,
        mergeable: bool = True,
        mergeable_state: str = "clean",
        labels: list[str] | None = None,
        confirm_sha: str | None = SHA_1,
        confirm_poster: str = "github-actions[bot]",
        check_runs_by_sha: dict[str, list[dict]] | None = None,
        reviews: list[dict] | None = None,
        perms: dict[str, str] | None = None,
    ):
        state = {
            "hf_merged": hf_already_on_main,
            "events": [],
            "comments": [],
            "merge_calls": [],
            "discord_posts": [],
        }
        pr_labels = labels if labels is not None else (["new task", "ready"] if pr_kind == "new task" else [pr_kind, "ready"])
        pr_files = (
            [{"filename": "tasks/demo-task/task.toml", "status": "added"}, {"filename": "tasks/demo-task/data.json", "status": "added"}]
            if pr_kind == "new task"
            else ([{"filename": "scripts/ci/common.py", "status": "modified"}] if pr_kind == "tooling/ci" else [{"filename": "tasks/demo-task/tests/checks.py", "status": "modified"}])
        )
        existing_tasks = set() if pr_kind == "new task" else {"demo-task"}
        task_toml = SAMPLE_TASK_TOML.replace('"candidate"', f'"{release}"')
        perm_map = perms if perms is not None else {"maint1": "maintain", "reviewer1": "write", "admin1": "admin"}
        pr_obj = {
            "number": 18,
            "state": "open",
            "draft": False,
            "title": "Add demo-task" if pr_kind == "new task" else "Fix tooling",
            "html_url": "https://github.com/frontierwork/frontierwork/pull/18",
            "user": {"login": "contributor1"},
            "mergeable": mergeable,
            "mergeable_state": mergeable_state,
            "maintainer_can_modify": True,
            "base": {"ref": "main"},
            "head": {
                "sha": SHA_1,
                "ref": "feat/demo-task",
                "repo": {"full_name": "frontierwork/frontierwork", "clone_url": "https://github.com/frontierwork/frontierwork.git"},
            },
            "labels": [{"name": n} for n in pr_labels],
            "body": "Proposal: #4\nPaired HF PR: `refs/pr/13`\n" if pr_kind == "new task" else "Fixes CI.",
        }
        pr_comments: list[dict] = []
        if confirm_sha:
            pr_comments.append({
                "id": 700,
                "user": {"login": confirm_poster},
                "body": common.format_confirm_marker(confirm_sha, "provider1", ""),
                "html_url": "https://github.com/frontierwork/frontierwork/pull/18#issuecomment-700",
            })
        rev_list = reviews if reviews is not None else [{"user": {"login": "reviewer1"}, "state": "APPROVED"}]
        runs_map = (
            check_runs_by_sha
            if check_runs_by_sha is not None
            else {
                SHA_1: [
                    {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                ],
                SHA_2: [
                    {"id": 3, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 4, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                ],
            }
        )

        def fake_api(path, token, method="GET", body=None):
            if "/collaborators/" in path:
                who = path.split("/collaborators/", 1)[1].split("/", 1)[0]
                return 200, {"permission": perm_map.get(who, "read")}
            if method == "GET" and path.endswith("/pulls/18"):
                return 200, pr_obj
            if method == "GET" and "/compare/" in path:
                return 200, {"behind_by": behind_by, "ahead_by": 2, "status": "diverged" if behind_by else "ahead"}
            if method == "GET" and "/check-runs" in path:
                sha = path.split("/commits/", 1)[1].split("/", 1)[0]
                return 200, {"check_runs": runs_map.get(sha, [])}
            if method == "GET" and "/pulls/18/files" in path:
                return 200, pr_files
            if method == "GET" and path.endswith("/pulls/18/reviews?per_page=100"):
                return 200, rev_list
            if method == "GET" and path.endswith("/issues/18/comments?per_page=100"):
                return 200, pr_comments
            if method == "GET" and "contents/tasks/demo-task/task.toml" in path:
                return 200, _b64(task_toml)
            if method == "GET" and "contents/tasks/demo-task/data.json" in path:
                return (200, _b64(json.dumps(SAMPLE_DATA_JSON))) if has_data else (404, {"message": "Not Found"})
            if method == "GET" and path.endswith("/issues/4"):
                return 200, {
                    "number": 4,
                    "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}],
                    "user": {"login": "provider1"},
                    "body": "",
                }
            if method == "GET" and path.endswith("/issues/4/comments?per_page=100"):
                return 200, [
                    {
                        "id": 99,
                        "body": "<!-- frontierwork-proposal-review -->\n<!-- frontierwork-discord:msg=888001:thread=888001 -->",
                    }
                ]
            if method == "PUT" and path.endswith("/pulls/18/merge"):
                state["events"].append(("gh_merge", body["sha"]))
                state["merge_calls"].append(body)
                return 200, {"merged": True, "sha": MERGE_SHA}
            if method == "POST" and path.endswith("/issues/18/comments"):
                state["comments"].append(body["body"])
                return 201, {"id": 999}
            return 200, {}

        def fake_hf_open(req, timeout=30):
            url = req.full_url
            manifest = hf_manifest_override if hf_manifest_override is not None else SAMPLE_MANIFEST
            if url.endswith("/resolve/main/demo-task/manifest.json"):
                if state["hf_merged"]:
                    state["events"].append(("hf_verify_main", "ok"))
                    return _FakeResp(manifest)
                raise _http_err(url, 404)
            if url.endswith("/resolve/refs%2Fpr%2F13/demo-task/manifest.json"):
                return _FakeResp(manifest)
            if url.endswith("/api/datasets/frontierwork/frontierwork-data/discussions/13"):
                return _FakeResp({"isPullRequest": True, "status": hf_pr_status, "num": 13})
            if url.endswith("/api/datasets/frontierwork/frontierwork-data/discussions/13/merge"):
                state["events"].append(("hf_merge_pr", 13))
                state["hf_merged"] = True
                return _FakeResp({"status": "merged"})
            raise _http_err(url, 404)

        def fake_publish_meta(root, hf_tok):
            state["events"].append(("publish_meta", bool(hf_tok)))
            return True, "ok"

        def fake_push_admitted(**kwargs):
            state["events"].append(("push_admitted", kwargs["expected_head_sha"]))
            return SHA_2

        def fake_discord(wh, *, thread_id, embed, opener=None):
            state["events"].append(("discord_landed", thread_id))
            state["discord_posts"].append((thread_id, embed))
            return {"message_id": "101", "thread_id": thread_id}

        return {
            "state": state,
            "api_fn": fake_api,
            "hf_opener": fake_hf_open,
            "existing_tasks_fn": lambda: existing_tasks,
            "publish_meta_fn": fake_publish_meta,
            "push_admitted_fn": fake_push_admitted,
            "discord_post_fn": fake_discord,
        }

    def test_dry_run_passes_without_any_mutation(self):
        h = self._make_land_harness()
        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=True,
            hf_write_token="test-hf-write-token",
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["events"], [])
        self.assertEqual(h["state"]["merge_calls"], [])
        self.assertEqual(h["state"]["discord_posts"], [])
        self.assertEqual(len(h["state"]["comments"]), 1)
        self.assertIn("Preflight Passed", h["state"]["comments"][0])
        self.assertIn("Planned execution steps", h["state"]["comments"][0])

    def test_full_atomic_land_sequence_for_new_task(self):
        h = self._make_land_harness()
        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            hf_write_token="test-hf-write-token",
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            h["state"]["events"],
            [
                ("hf_merge_pr", 13),
                ("publish_meta", True),
                ("hf_verify_main", "ok"),
                ("push_admitted", SHA_1),
                ("gh_merge", SHA_2),
                ("discord_landed", "888001"),
            ],
        )
        self.assertEqual(h["state"]["merge_calls"][0]["merge_method"], "squash")
        self.assertEqual(h["state"]["merge_calls"][0]["sha"], SHA_2)
        self.assertIn(f"frontierwork-pr-landed:sha={MERGE_SHA}:by=maint1", h["state"]["comments"][0])
        self.assertIn("Merged & Admitted", h["state"]["discord_posts"][0][1]["title"])

    def test_idempotent_land_skips_already_merged_hf_and_already_admitted_release(self):
        h = self._make_land_harness(hf_already_on_main=True, release="admitted")
        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            hf_write_token="test-hf-write-token",
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 0)
        event_names = [e[0] for e in h["state"]["events"]]
        self.assertNotIn("hf_merge_pr", event_names)
        self.assertNotIn("push_admitted", event_names)
        self.assertIn("publish_meta", event_names)
        self.assertEqual(h["state"]["merge_calls"][0]["sha"], SHA_1)

    def test_preflight_blocks_behind_main_stale_or_spoofed_confirm_and_sha_mismatch(self):
        for kwargs, expected_msg in (
            ({"behind_by": 3}, "behind `main` by 3"),
            ({"confirm_sha": "3" * 40}, "Missing trusted"),
            ({"confirm_poster": "random-attacker"}, "Missing trusted"),
            ({"labels": ["new task", "waiting on provider"]}, "Missing `ready` label"),
            ({"hf_manifest_override": {"parts": {"environment/workspace": {"sha256": "f" * 64}}}}, "SHA-256 mismatch"),
        ):
            h = self._make_land_harness(**kwargs)
            rc = pr_land.execute_land(
                "frontierwork/frontierwork",
                18,
                "maint1",
                "test-gh-token",
                dry_run=False,
                hf_write_token="test-hf-write-token",
                api_fn=h["api_fn"],
                hf_opener=h["hf_opener"],
                existing_tasks_fn=h["existing_tasks_fn"],
                publish_meta_fn=h["publish_meta_fn"],
                push_admitted_fn=h["push_admitted_fn"],
                discord_post_fn=h["discord_post_fn"],
                sleep_fn=lambda _: None,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(h["state"]["events"], [])
            self.assertEqual(h["state"]["merge_calls"], [])
            self.assertIn(expected_msg, h["state"]["comments"][0])

    def test_fork_push_blocked_posts_3line_fallback_without_merging(self):
        h = self._make_land_harness()

        def raise_fork(**kwargs):
            raise pr_land.ForkPushBlockedError("Fork PR does not have 'Allow edits by maintainers' enabled.")

        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            hf_write_token="test-hf-write-token",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=raise_fork,
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 1)
        self.assertEqual(h["state"]["merge_calls"], [])
        self.assertIn("Fallback (3 lines", h["state"]["comments"][0])
        self.assertIn("tasks/demo-task/task.toml", h["state"]["comments"][0])
        self.assertIn("Steps 1–3 on `frontierwork/frontierwork-data` `main` already succeeded", h["state"]["comments"][0])

        with self.assertRaises(pr_land.ForkPushBlockedError):
            pr_land.push_admitted_release_commit(
                repo="frontierwork/frontierwork",
                pr={
                    "maintainer_can_modify": False,
                    "head": {
                        "ref": "feat/fork-task",
                        "repo": {"full_name": "external-user/frontierwork", "clone_url": "https://github.com/external-user/frontierwork.git"},
                    },
                },
                task_id="demo-task",
                expected_head_sha=SHA_1,
                token="test-gh-token",
            )

    def test_non_new_task_tooling_pr_lands_cleanly_without_hf_or_confirm(self):
        h = self._make_land_harness(pr_kind="tooling/ci", has_data=False, confirm_sha=None)
        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["events"], [("gh_merge", SHA_1)])
        self.assertIn("PR #18 Landed", h["state"]["comments"][0])

    def test_wait_for_required_checks_detects_missing_land_bot_token_and_failure(self):
        clock = [0.0]

        def fake_time():
            return clock[0]

        def fake_sleep(dt):
            clock[0] += dt

        ok, msg = pr_land.wait_for_required_checks(
            "frontierwork/frontierwork",
            SHA_2,
            "test-gh-token",
            api_fn=lambda p, t, **kw: (200, {"check_runs": []}),
            sleep_fn=fake_sleep,
            time_fn=fake_time,
            timeout_s=300.0,
            poll_interval_s=20.0,
            has_land_bot_token=False,
            no_trigger_grace_s=40.0,
        )
        self.assertFalse(ok)
        self.assertIn("LAND_BOT_TOKEN", msg)

        ok2, msg2 = pr_land.wait_for_required_checks(
            "frontierwork/frontierwork",
            SHA_2,
            "test-gh-token",
            api_fn=lambda p, t, **kw: (
                200,
                {
                    "check_runs": [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "failure"},
                        {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    ]
                },
            ),
            sleep_fn=fake_sleep,
            time_fn=fake_time,
        )
        self.assertFalse(ok2)
        self.assertIn("`check`=failure", msg2)

    def test_secret_scrubbing_on_publish_meta_failure(self):
        h = self._make_land_harness()
        secret_val = "super-secret-write-token-value-999"

        def failing_meta(root, hf_tok):
            return False, f"Upload failed using token {secret_val}"

        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            hf_write_token=secret_val,
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=failing_meta,
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 1)
        self.assertNotIn(secret_val, h["state"]["comments"][0])
        self.assertIn("[REDACTED]", h["state"]["comments"][0])

    def test_stale_workflow_run_sha_ignored_and_multi_suite_checks_evaluated(self):
        labels = ["new task", "waiting on provider"]

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/issues/18"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "DELETE" and "/issues/18/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                if name in labels:
                    labels.remove(name)
                return 200, {}
            if method == "POST" and path.endswith("/issues/18/labels"):
                labels.extend(body["labels"])
                return 200, {}
            return 200, {}

        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"conclusion": "failure", "head_sha": SHA_1}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            resolve_prs_fn=lambda r, wf, t: [{"number": 18, "state": "open", "draft": False, "head": {"sha": SHA_2}, "labels": [{"name": "waiting on provider"}]}],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on provider"])

        rerun_runs = [
            {"id": 10, "name": "check", "status": "completed", "conclusion": "failure", "check_suite": {"id": 100}},
            {"id": 11, "name": "check", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
            {"id": 12, "name": "check", "status": "completed", "conclusion": "success", "check_suite": {"id": 200}},
            {"id": 13, "name": "proposal-gate", "status": "completed", "conclusion": "success", "check_suite": {"id": 300}},
        ]
        ok_res = common.evaluate_required_checks(
            "frontierwork/frontierwork",
            SHA_1,
            "test-gh-token",
            api_fn=lambda p, t, **kw: (200, {"check_runs": rerun_runs}),
        )
        self.assertTrue(ok_res["ok"])

        split_runs = [
            {"id": 10, "name": "check", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
            {"id": 11, "name": "check", "status": "completed", "conclusion": "failure", "check_suite": {"id": 200}},
            {"id": 12, "name": "proposal-gate", "status": "completed", "conclusion": "success", "check_suite": {"id": 300}},
        ]
        fail_res = common.evaluate_required_checks(
            "frontierwork/frontierwork",
            SHA_1,
            "test-gh-token",
            api_fn=lambda p, t, **kw: (200, {"check_runs": split_runs}),
        )
        self.assertFalse(fail_res["ok"])
        self.assertEqual(fail_res["checks"]["check"]["status"], "failure")

    def test_staging_hf_dataset_requires_mirror_before_land(self):
        info = pr_land.inspect_hf_data_state(
            "demo-task",
            SAMPLE_DATA_JSON,
            "External data repo: `https://huggingface.co/datasets/someone/fw-demo-task`",
            "test-hf-token",
            opener=lambda req, timeout=20: (_ for _ in ()).throw(_http_err(req.full_url, 404)),
        )
        self.assertFalse(info["ok"])
        self.assertEqual(info["state"], "needs_mirror")
        self.assertIn("sync.py mirror", info["detail"])

    def test_pr_confirm_workflow_declares_checks_read_and_api_error_is_surfaced(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "pr-confirm.yml").read_text(encoding="utf-8")
        self.assertIn("checks: read", wf_text)

        res_403 = common.evaluate_required_checks(
            "frontierwork/frontierwork",
            SHA_1,
            "test-gh-token",
            api_fn=lambda p, t, **kw: (403, {"message": "Resource not accessible by integration"}),
        )
        self.assertFalse(res_403["ok"])
        self.assertTrue(res_403["any_failed"])
        self.assertEqual(res_403["api_error"], 403)
        self.assertEqual(res_403["checks"]["check"]["status"], "api_error_403")
        self.assertEqual(res_403["checks"]["Proposal Gate"]["status"], "api_error_403")

        res_502 = common.evaluate_required_checks(
            "frontierwork/frontierwork",
            SHA_1,
            "test-gh-token",
            api_fn=lambda p, t, **kw: (502, {"message": "Bad Gateway"}),
        )
        self.assertFalse(res_502["ok"])
        self.assertFalse(res_502["any_failed"])
        self.assertEqual(res_502["checks"]["check"]["status"], "api_error_502")

    def test_validate_modified_task_runs_from_trusted_repo_root_and_rejects_bad_urls(self):
        captured: dict[str, object] = {}

        class _Done:
            returncode = 0
            stdout = "demo-task: 0 errors\n"
            stderr = ""

        def fake_run(cmd, *, cwd=None, capture_output=False, text=False, env=None):
            captured["cmd"] = cmd
            captured["cwd"] = cwd
            captured["env"] = env
            return _Done()

        fake_task_dir = Path("/tmp/fw-untrusted-clone/tasks/demo-task")
        ok, err = pr_land.validate_modified_task(REPO_ROOT, fake_task_dir, run_fn=fake_run)
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual(captured["cwd"], REPO_ROOT)
        self.assertEqual(
            captured["cmd"],
            [sys.executable, "-B", "-m", "frontierwork", "validate", str(fake_task_dir)],
        )
        self.assertNotIn("HF_WRITE_TOKEN", captured["env"])
        self.assertNotIn("GH_TOKEN", captured["env"])

        with self.assertRaises(pr_land.LandStepError) as ctx1:
            pr_land.push_admitted_release_commit(
                repo="frontierwork/frontierwork",
                pr={
                    "maintainer_can_modify": True,
                    "head": {
                        "ref": "feat/task",
                        "repo": {"full_name": "evil/repo", "clone_url": "https://evil.example/repo.git"},
                    },
                },
                task_id="demo-task",
                expected_head_sha=SHA_1,
                token="test-gh-token",
            )
        self.assertIn("untrusted PR head URL", str(ctx1.exception))

        with self.assertRaises(pr_land.LandStepError) as ctx2:
            pr_land.push_admitted_release_commit(
                repo="frontierwork/frontierwork",
                pr={
                    "maintainer_can_modify": True,
                    "head": {
                        "ref": "--upload-pack=evil",
                        "repo": {"full_name": "frontierwork/frontierwork", "clone_url": "https://github.com/frontierwork/frontierwork.git"},
                    },
                },
                task_id="demo-task",
                expected_head_sha=SHA_1,
                token="test-gh-token",
            )
        self.assertIn("invalid PR branch name", str(ctx2.exception))

    def test_compare_api_fork_fallback_sha_check_and_fail_closed(self):
        pr_fork = {
            "head": {
                "sha": SHA_1,
                "ref": "feat/fork-task",
                "user": {"login": "fork-user"},
                "repo": {"owner": {"login": "fork-user"}},
            }
        }

        def api_fork_ok(path, token, **kw):
            if f"main...{SHA_1}" in path:
                return 404, {"message": "Not Found"}
            if "main...fork-user:feat%2Ffork-task" in path:
                return 200, {"behind_by": 0, "ahead_by": 1, "status": "ahead", "commits": [{"sha": SHA_1}]}
            return 404, {}

        ok1, msg1 = pr_land._check_up_to_date(
            "frontierwork/frontierwork", "main", pr_fork, SHA_1, "clean", "test-gh-token", api_fn=api_fork_ok
        )
        self.assertTrue(ok1)
        self.assertIn("behind_by=0", msg1)

        def api_fork_stale_sha(path, token, **kw):
            if f"main...{SHA_1}" in path:
                return 404, {"message": "Not Found"}
            return 200, {"behind_by": 0, "ahead_by": 1, "status": "ahead", "commits": [{"sha": SHA_2}]}

        ok2, msg2 = pr_land._check_up_to_date(
            "frontierwork/frontierwork", "main", pr_fork, SHA_1, "clean", "test-gh-token", api_fn=api_fork_stale_sha
        )
        self.assertFalse(ok2)
        self.assertIn("does not match PR `head_sha`", msg2)

        ok3, msg3 = pr_land._check_up_to_date(
            "frontierwork/frontierwork",
            "main",
            pr_fork,
            SHA_1,
            "clean",
            "test-gh-token",
            api_fn=lambda p, t, **kw: (502, {"message": "Bad Gateway"}),
        )
        self.assertFalse(ok3)
        self.assertIn("compare API HTTP 502", msg3)

    def test_verify_hf_manifest_rejects_empty_and_extra_remote_parts(self):
        ok_empty, msg_empty, _ = pr_overview.verify_hf_manifest(
            "demo-task",
            {"parts": {}},
            "frontierwork/frontierwork-data",
            "main",
            "test-hf-token",
            opener=lambda req, timeout=20: _FakeResp(SAMPLE_MANIFEST),
        )
        self.assertFalse(ok_empty)
        self.assertIn("Malformed local", msg_empty)

        extra_manifest = {
            "parts": {
                "environment/workspace": {"sha256": PART_SHA},
                "tests/data": {"sha256": "d" * 64},
            },
            "archives": SAMPLE_MANIFEST["archives"],
        }
        ok_extra, msg_extra, _ = pr_overview.verify_hf_manifest(
            "demo-task",
            SAMPLE_DATA_JSON,
            "frontierwork/frontierwork-data",
            "main",
            "test-hf-token",
            opener=lambda req, timeout=20: _FakeResp(extra_manifest),
        )
        self.assertFalse(ok_extra)
        self.assertIn("Part set mismatch", msg_extra)
        self.assertIn("extra: tests/data", msg_extra)

    def test_pr_land_routes_check_runs_to_checks_token_and_mutations_to_land_token(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "pr-land.yml").read_text(encoding="utf-8")
        self.assertIn("GH_CHECKS_TOKEN: ${{ secrets.GITHUB_TOKEN }}", wf_text)
        self.assertIn("GH_TOKEN: ${{ secrets.LAND_BOT_TOKEN || secrets.GITHUB_TOKEN }}", wf_text)

        h = self._make_land_harness()
        land_tok = "land-bot-pat-token-val"
        checks_tok = "native-gh-checks-token-val"
        seen_tokens: list[tuple[str, str, str]] = []
        push_tokens: list[str] = []

        def tracking_api(path, tok, method="GET", body=None):
            seen_tokens.append((method, path, tok))
            if "/check-runs" in path and tok != checks_tok:
                return 403, {"message": "Resource not accessible by personal access token"}
            return h["api_fn"](path, tok, method=method, body=body)

        def tracking_push(**kwargs):
            push_tokens.append(kwargs["token"])
            return h["push_admitted_fn"](**kwargs)

        plan = pr_land.run_preflight(
            "frontierwork/frontierwork",
            18,
            "maint1",
            land_tok,
            checks_token=checks_tok,
            dry_run=True,
            hf_write_token="test-hf-write-token",
            api_fn=tracking_api,
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertTrue(plan["ok"])

        seen_tokens.clear()
        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            land_tok,
            checks_token=checks_tok,
            dry_run=False,
            hf_write_token="test-hf-write-token",
            api_fn=tracking_api,
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=tracking_push,
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 0)
        check_run_calls = [(p, t) for _, p, t in seen_tokens if "/check-runs" in p]
        self.assertEqual(len(check_run_calls), 2)
        self.assertTrue(any(SHA_1 in p for p, _ in check_run_calls))
        self.assertTrue(any(SHA_2 in p for p, _ in check_run_calls))
        self.assertTrue(all(t == checks_tok for _, t in check_run_calls))
        self.assertEqual(push_tokens, [land_tok])
        merge_tokens = [t for m, p, t in seen_tokens if m == "PUT" and p.endswith("/pulls/18/merge")]
        comment_tokens = [t for m, p, t in seen_tokens if m == "POST" and p.endswith("/issues/18/comments")]
        self.assertEqual(merge_tokens, [land_tok])
        self.assertEqual(comment_tokens, [land_tok])


if __name__ == "__main__":
    unittest.main()
