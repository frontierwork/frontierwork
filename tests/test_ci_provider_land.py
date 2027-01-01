from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import tempfile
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
land_gate = _load_ci("land_gate")
pr_confirm = _load_ci("pr_confirm")
pr_land = _load_ci("pr_land")
pr_overview = _load_ci("pr_overview")
pr_review_gate = _load_ci("pr_review_gate")
proposal_gate = _load_ci("proposal_gate")
proposal_handler = _load_ci("proposal_handler")
render_harbor_check = _load_ci("render_harbor_check")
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
        "runtime.tar.zst": {"bytes": 2097152, "sha256": "b" * 64, "parts": ["environment/workspace"]},
        "admit.tar.zst": {"bytes": 1048576, "sha256": "c" * 64, "parts": ["solution/files"]},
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
                {"id": 3, "name": "land-gate", "status": "completed", "conclusion": "failure"},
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
            if method == "GET" and "/contents/" in path and path.split("?")[0].endswith("/data.json"):
                return 404, {"message": "Not Found"}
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
        self.assertEqual(pr_land.parse_land_command("> /land\n```\n/land\n```\n`/land`\n"), (False, False, False, ""))
        self.assertEqual(pr_land.parse_land_command("/land"), (True, False, False, ""))
        self.assertEqual(pr_land.parse_land_command("/land --dry-run"), (True, True, False, ""))
        self.assertEqual(pr_land.parse_land_command("/land --lite"), (True, False, True, ""))
        self.assertEqual(pr_land.parse_land_command("/land --lite --dry-run"), (True, True, True, ""))
        self.assertEqual(pr_land.parse_land_command("/land --dry-run --lite"), (True, True, True, ""))
        matched, _, _, err = pr_land.parse_land_command("/land --force")
        self.assertTrue(matched)
        self.assertIn("Unsupported", err)
        matched_dup, _, _, err_dup = pr_land.parse_land_command("/land --lite --lite")
        self.assertTrue(matched_dup)
        self.assertIn("Unsupported", err_dup)

        updated, changed = pr_land.flip_release_to_admitted(SAMPLE_TASK_TOML)
        self.assertTrue(changed)
        self.assertIn('release = "admitted"', updated)
        self.assertNotIn('release = "candidate"', updated)

        updated2, changed2 = pr_land.flip_release_to_admitted(updated)
        self.assertFalse(changed2)
        self.assertEqual(updated2, updated)

        lite_toml, lite_changed = pr_land.flip_release(SAMPLE_TASK_TOML, target_release="lite")
        self.assertTrue(lite_changed)
        self.assertIn('release = "lite"', lite_toml)
        lite_toml2, lite_changed2 = pr_land.flip_release(lite_toml, target_release="lite")
        self.assertFalse(lite_changed2)
        self.assertEqual(lite_toml2, lite_toml)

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
        self.assertEqual(
            outputs,
            {"should_run": "true", "pr_number": "18", "dry_run": "false", "lite": "false", "actor": "maint1"},
        )

        outputs.clear()
        rc_lite = pr_land.run_gate(
            "frontierwork/frontierwork",
            "workflow_dispatch",
            {"inputs": {"pr_number": "18", "dry_run": "true", "lite": "true"}},
            "test-gh-token",
            github_actor="maint1",
            api_fn=fake_api,
            write_output_fn=outputs.update,
        )
        self.assertEqual(rc_lite, 0)
        self.assertEqual(
            outputs,
            {"should_run": "true", "pr_number": "18", "dry_run": "true", "lite": "true", "actor": "maint1"},
        )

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
        sha1_land_conclusion = (
            "success"
            if (pr_kind != "new task" or (release == "admitted" and (not has_data or hf_already_on_main)))
            else "failure"
        )
        runs_map = (
            check_runs_by_sha
            if check_runs_by_sha is not None
            else {
                SHA_1: [
                    {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    {"id": 5, "name": "land-gate", "status": "completed", "conclusion": sha1_land_conclusion},
                ],
                SHA_2: [
                    {"id": 3, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 4, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    {"id": 6, "name": "land-gate", "status": "completed", "conclusion": "success"},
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

    def test_validate_modified_task_with_pr_only_package_in_external_clone(self):
        import shutil
        from frontierwork import image as fw_image, record as fw_record, spec as fw_spec, sync as fw_sync

        with tempfile.TemporaryDirectory(prefix="fw-land-pkg-") as tmp:
            clone = Path(tmp) / "repo"
            clone_image = clone / "images" / "linux"
            shutil.copytree(fw_spec.IMAGE_DIR, clone_image, ignore=shutil.ignore_patterns(*fw_spec.IGNORED_NAMES))
            pkg_dir = clone_image / "packages" / "pr-land-only-1.0.0"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "package.toml").write_text(
                'description = "PR-only package"\nplatforms = ["linux/amd64", "linux/arm64"]\nprovides = ["pr-land-tool"]\n',
                encoding="utf-8",
            )
            (pkg_dir / "install.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\necho ok\n", encoding="utf-8")
            (pkg_dir / "verify.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\necho ok\n", encoding="utf-8")

            example = REPO_ROOT / "examples" / "vibclean-hum"
            task_dir = clone / "tasks" / example.name
            shutil.copytree(example, task_dir, ignore=shutil.ignore_patterns(*fw_spec.IGNORED_NAMES))
            toml_path = task_dir / "task.toml"
            toml_text = toml_path.read_text(encoding="utf-8")
            self.assertIn('release = "format-example"', toml_text)
            self.assertIn("packages = []", toml_text)
            toml_text = toml_text.replace('release = "format-example"', 'release = "candidate"', 1)
            toml_text = toml_text.replace("packages = []", 'packages = ["pr-land-only-1.0.0"]', 1)
            toml_path.write_text(toml_text, encoding="utf-8")
            fw_sync.sync(task_dir)
            adm_path = task_dir / "admission.json"
            if adm_path.is_file():
                adm = json.loads(adm_path.read_text(encoding="utf-8"))
                adm["image"] = fw_image.for_task(task_dir)
                adm["content_sha256"] = fw_record.content_hash(task_dir)
                adm_path.write_text(json.dumps(adm, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            admitted_toml, changed = pr_land.flip_release_to_admitted(toml_path.read_text(encoding="utf-8"))
            self.assertTrue(changed)
            toml_path.write_text(admitted_toml, encoding="utf-8")
            self.assertEqual(fw_image.image_dir_for_task(task_dir), clone_image.resolve())
            self.assertNotEqual(fw_image.for_task(task_dir), fw_image.name(fw_spec.IMAGE_DIR, []))
            self.assertEqual(fw_image.dockerfile_image(task_dir), fw_image.for_task(task_dir))

            ok, err = pr_land.validate_modified_task(REPO_ROOT, task_dir)
            self.assertTrue(ok, err)
            self.assertEqual(err, "")
            self.assertTrue(fw_record.content_hash(task_dir))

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

    def test_preflight_ignores_red_land_gate_while_post_push_waits_for_land_gate(self):
        h_fail = self._make_land_harness(
            check_runs_by_sha={
                SHA_1: [
                    {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    {"id": 3, "name": "land-gate", "status": "completed", "conclusion": "failure"},
                ],
                SHA_2: [
                    {"id": 4, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 5, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    {"id": 6, "name": "land-gate", "status": "completed", "conclusion": "failure"},
                ],
            }
        )
        plan = pr_land.run_preflight(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=True,
            hf_write_token="test-hf-write-token",
            api_fn=h_fail["api_fn"],
            hf_opener=h_fail["hf_opener"],
            existing_tasks_fn=h_fail["existing_tasks_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertTrue(plan["ok"])
        check_labels = [name for _, name, _ in plan["items"]]
        self.assertIn("Required check `check`", check_labels)
        self.assertIn("Required check `Proposal Gate`", check_labels)
        self.assertNotIn("Required check `Land Gate`", check_labels)

        rc_fail = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            hf_write_token="test-hf-write-token",
            api_fn=h_fail["api_fn"],
            hf_opener=h_fail["hf_opener"],
            existing_tasks_fn=h_fail["existing_tasks_fn"],
            publish_meta_fn=h_fail["publish_meta_fn"],
            push_admitted_fn=h_fail["push_admitted_fn"],
            discord_post_fn=h_fail["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc_fail, 1)
        self.assertEqual(h_fail["state"]["merge_calls"], [])
        self.assertIn("`Land Gate`=failure", h_fail["state"]["comments"][0])

        polls = [0]

        def polling_api(path, token, **kw):
            polls[0] += 1
            if polls[0] == 1:
                return 200, {
                    "check_runs": [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                        {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                        {"id": 3, "name": "land-gate", "status": "in_progress", "conclusion": None},
                    ]
                }
            return 200, {
                "check_runs": [
                    {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                    {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    {"id": 3, "name": "land-gate", "status": "completed", "conclusion": "success"},
                ]
            }

        clock = [0.0]
        ok_wait, msg_wait = pr_land.wait_for_required_checks(
            "frontierwork/frontierwork",
            SHA_2,
            "test-gh-token",
            api_fn=polling_api,
            sleep_fn=lambda dt: clock.__setitem__(0, clock[0] + dt),
            time_fn=lambda: clock[0],
        )
        self.assertTrue(ok_wait)
        self.assertEqual(polls[0], 2)
        self.assertIn("`Land Gate`", msg_wait)

        for non_task_kind in ("tooling/ci", "task fix"):
            h_non_task = self._make_land_harness(
                pr_kind=non_task_kind,
                has_data=False,
                confirm_sha=None,
                check_runs_by_sha={
                    SHA_1: [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                        {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                        {"id": 3, "name": "land-gate", "status": "completed", "conclusion": "failure"},
                    ],
                },
            )
            nt_plan = pr_land.run_preflight(
                "frontierwork/frontierwork",
                18,
                "maint1",
                "test-gh-token",
                dry_run=True,
                api_fn=h_non_task["api_fn"],
                hf_opener=h_non_task["hf_opener"],
                existing_tasks_fn=h_non_task["existing_tasks_fn"],
                sleep_fn=lambda _: None,
            )
            self.assertFalse(nt_plan["ok"])
            self.assertIn("Required check `Land Gate`", [name for _, name, _ in nt_plan["items"]])

    def test_already_admitted_with_unmerged_hf_reruns_stale_land_gate_and_merges(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "pr-land.yml").read_text(encoding="utf-8")
        self.assertIn("actions: write", wf_text)

        h = self._make_land_harness(hf_already_on_main=False, release="admitted")
        dry_plan = pr_land.run_preflight(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=True,
            hf_write_token="test-hf-write-token",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertTrue(dry_plan["ok"])
        dry_md = pr_land.render_preflight_report(dry_plan, pr_number=18, actor="maint1", dry_run=True)
        self.assertIn("re-trigger and wait for `Land Gate`", dry_md)

        land_tok = "land-bot-pat-token-val"
        checks_tok = "native-gh-checks-token-val"
        rerun_calls: list[tuple[str, str, str]] = []
        post_rerun_polls = [0]
        rerun_triggered = [False]
        clock = [0.0]

        def rerun_api(path, tok, method="GET", body=None):
            if method == "POST" and path.endswith("/actions/workflows/land-gate.yml/dispatches"):
                rerun_calls.append((method, path, tok, body))
                rerun_triggered[0] = True
                return 204, None
            if "/check-runs" in path and rerun_triggered[0]:
                post_rerun_polls[0] += 1
                if post_rerun_polls[0] == 1:
                    return 200, {
                        "check_runs": [
                            {"id": 1, "name": "check", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
                            {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success", "check_suite": {"id": 200}},
                            {"id": 5, "name": "land-gate", "status": "completed", "conclusion": "failure", "check_suite": {"id": 300}},
                        ]
                    }
                if post_rerun_polls[0] == 2:
                    return 200, {
                        "check_runs": [
                            {"id": 1, "name": "check", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
                            {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success", "check_suite": {"id": 200}},
                            {"id": 5, "name": "land-gate", "status": "completed", "conclusion": "failure", "check_suite": {"id": 300}},
                            {"id": 7, "name": "land-gate", "status": "in_progress", "conclusion": None, "check_suite": {"id": 300}},
                        ]
                    }
                return 200, {
                    "check_runs": [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "success", "check_suite": {"id": 100}},
                        {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success", "check_suite": {"id": 200}},
                        {"id": 5, "name": "land-gate", "status": "completed", "conclusion": "failure", "check_suite": {"id": 300}},
                        {"id": 7, "name": "land-gate", "status": "completed", "conclusion": "success", "check_suite": {"id": 300}},
                    ]
                }
            return h["api_fn"](path, tok, method=method, body=body)

        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            land_tok,
            checks_token=checks_tok,
            dry_run=False,
            hf_write_token="test-hf-write-token",
            api_fn=rerun_api,
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda dt: clock.__setitem__(0, clock[0] + dt),
            time_fn=lambda: clock[0],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(rerun_calls), 1)
        self.assertEqual(rerun_calls[0][2], checks_tok)
        self.assertEqual(rerun_calls[0][3], {"ref": "main", "inputs": {"pr_number": "18", "strict": "true"}})
        self.assertEqual(post_rerun_polls[0], 3)
        self.assertEqual(h["state"]["merge_calls"][0]["sha"], SHA_1)
        self.assertIn("Dispatched `Land Gate` workflow for PR #18", h["state"]["comments"][0])

        fallback_calls: list[tuple[str, str]] = []

        def fallback_rerun_api(path, tok, method="GET", body=None):
            if method == "POST" and path.endswith("/actions/workflows/land-gate.yml/dispatches"):
                return 422, {"message": "Workflow does not have workflow_dispatch trigger"}
            if "/actions/workflows/land-gate.yml/runs" in path:
                fallback_calls.append((method, path))
                return 200, {"workflow_runs": [{"id": 9001, "status": "completed", "conclusion": "failure"}]}
            if method == "POST" and path.endswith("/actions/runs/9001/rerun"):
                fallback_calls.append((method, path))
                return 201, {}
            return 200, {}

        fb_ok, fb_id, fb_msg = pr_land.rerun_land_gate_workflow(
            "frontierwork/frontierwork",
            SHA_1,
            checks_tok,
            pr_number=18,
            base_ref="main",
            api_fn=fallback_rerun_api,
        )
        self.assertTrue(fb_ok)
        self.assertEqual(fb_id, 9001)
        self.assertIn("Re-triggered `Land Gate` workflow run `9001`", fb_msg)
        self.assertEqual(len(fallback_calls), 2)

        h_err = self._make_land_harness(hf_already_on_main=False, release="admitted")

        def rerun_denied_api(path, tok, method="GET", body=None):
            if method == "POST" and path.endswith("/actions/workflows/land-gate.yml/dispatches"):
                return 403, {"message": "Resource not accessible"}
            return h_err["api_fn"](path, tok, method=method, body=body)

        rc_denied = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            land_tok,
            checks_token=checks_tok,
            dry_run=False,
            hf_write_token="test-hf-write-token",
            api_fn=rerun_denied_api,
            hf_opener=h_err["hf_opener"],
            existing_tasks_fn=h_err["existing_tasks_fn"],
            publish_meta_fn=h_err["publish_meta_fn"],
            push_admitted_fn=h_err["push_admitted_fn"],
            discord_post_fn=h_err["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc_denied, 1)
        self.assertEqual(h_err["state"]["merge_calls"], [])
        self.assertIn("Manually re-run the `Land Gate` workflow", h_err["state"]["comments"][0])

        grace_clock = [0.0]
        ok_expired, msg_expired = pr_land.wait_for_required_checks(
            "frontierwork/frontierwork",
            SHA_1,
            checks_tok,
            api_fn=lambda p, t, **kw: (
                200,
                {
                    "check_runs": [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                        {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                        {"id": 5, "name": "land-gate", "status": "completed", "conclusion": "failure"},
                    ]
                },
            ),
            sleep_fn=lambda dt: grace_clock.__setitem__(0, grace_clock[0] + dt),
            time_fn=lambda: grace_clock[0],
            poll_interval_s=20.0,
            ignore_failed_run_ids={5},
            rerun_grace_s=40.0,
        )
        self.assertFalse(ok_expired)
        self.assertIn("`Land Gate`=failure", msg_expired)
        self.assertEqual(grace_clock[0], 40.0)


class LandGateTest(unittest.TestCase):
    def _run_land_gate(
        self,
        *,
        files: list[dict],
        existing_tasks: set[str] | None = None,
        file_contents: dict[str, tuple[int, dict]] | None = None,
        files_status: int = 200,
        hf_token: str = "test-hf-token",
        is_fork: bool = False,
        hf_opener=None,
    ) -> dict:
        existing = existing_tasks if existing_tasks is not None else set()
        contents = file_contents if file_contents is not None else {}

        def fake_api(path, token, method="GET", body=None):
            if "/pulls/25/files" in path:
                return (files_status, files) if files_status == 200 else (files_status, {"message": "error"})
            for rel, resp in contents.items():
                if f"contents/{rel}?ref={SHA_1}" in path:
                    return resp
            return 404, {"message": "Not Found"}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            for tid in existing:
                p = base / "tasks" / tid / "task.toml"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("", encoding="utf-8")
            return land_gate.run_gate(
                repo="frontierwork/frontierwork",
                pr_number=25,
                head_sha=SHA_1,
                token="test-gh-token",
                hf_token=hf_token,
                is_fork=is_fork,
                base_root=base,
                api_fn=fake_api,
                hf_opener=hf_opener,
            )

    def test_workflow_permissions_and_review_labels_exclusion(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "land-gate.yml").read_text(encoding="utf-8")
        self.assertNotIn("pull_request:", wf_text)
        self.assertIn("persist-credentials: false", wf_text)
        self.assertIn("permissions: {}", wf_text)
        self.assertIn("contents: read", wf_text)
        self.assertIn("pull-requests: read", wf_text)
        self.assertIn("checks: write", wf_text)
        self.assertIn("workflow_run:", wf_text)
        self.assertIn("workflow_dispatch:", wf_text)
        self.assertIn("proposal_gate.py --publish-check", wf_text)
        self.assertIn("land_gate.py --publish-check", wf_text)
        self.assertIn("HF_TOKEN: ${{ secrets.HF_TOKEN }}", wf_text)

        prop_wf = (REPO_ROOT / ".github" / "workflows" / "proposal-gate.yml").read_text(encoding="utf-8")
        self.assertNotIn(": write", prop_wf)
        self.assertIn("ready_for_review", prop_wf)
        self.assertIn("converted_to_draft", prop_wf)
        self.assertIn("gate-trigger:", prop_wf)
        self.assertNotIn("  proposal-gate:", prop_wf)

        review_wf = (REPO_ROOT / ".github" / "workflows" / "review-labels.yml").read_text(encoding="utf-8")
        self.assertNotIn("Land Gate", review_wf)
        self.assertNotIn("land-gate", review_wf)

    def test_passes_immediately_for_tooling_and_task_fix(self):
        hf_calls: list[str] = []

        def fail_if_called(req, timeout=20):
            hf_calls.append(req.full_url)
            raise AssertionError("HF should not be queried for non-new-task PRs")

        res_tool = self._run_land_gate(
            files=[{"filename": "scripts/ci/common.py", "status": "modified"}],
            hf_opener=fail_if_called,
        )
        self.assertTrue(res_tool["ok"])
        self.assertEqual(res_tool["pr_kind"], "tooling/ci")
        self.assertEqual(hf_calls, [])

        res_fix = self._run_land_gate(
            files=[{"filename": "tasks/demo-task/tests/checks.py", "status": "modified"}],
            existing_tasks={"demo-task"},
            hf_opener=fail_if_called,
        )
        self.assertTrue(res_fix["ok"])
        self.assertEqual(res_fix["pr_kind"], "task fix")
        self.assertEqual(hf_calls, [])

    def test_new_task_enforces_admitted_release_and_hf_main_parity(self):
        files = [
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/demo-task/data.json", "status": "added"},
        ]
        admitted_toml = SAMPLE_TASK_TOML.replace('"candidate"', '"admitted"')

        res_cand = self._run_land_gate(
            files=files,
            file_contents={
                "tasks/demo-task/task.toml": (200, _b64(SAMPLE_TASK_TOML)),
                "tasks/demo-task/data.json": (200, _b64(json.dumps(SAMPLE_DATA_JSON))),
            },
            hf_opener=lambda req, timeout=20: _FakeResp(SAMPLE_MANIFEST),
        )
        self.assertFalse(res_cand["ok"])
        summary = "\n".join(land_gate.render_summary(res_cand))
        self.assertIn("APPROVE", summary)
        self.assertIn("/confirm", summary)
        self.assertIn("/land", summary)

        res_hf_missing = self._run_land_gate(
            files=files,
            file_contents={
                "tasks/demo-task/task.toml": (200, _b64(admitted_toml)),
                "tasks/demo-task/data.json": (200, _b64(json.dumps(SAMPLE_DATA_JSON))),
            },
            hf_opener=lambda req, timeout=20: (_ for _ in ()).throw(_http_err(req.full_url, 404)),
        )
        self.assertFalse(res_hf_missing["ok"])
        self.assertTrue(res_hf_missing["results"][0]["release_ok"])
        self.assertFalse(res_hf_missing["results"][0]["hf_ok"])

        bad_manifest = {
            "parts": {"environment/workspace": {"sha256": "f" * 64}},
            "archives": SAMPLE_MANIFEST["archives"],
        }
        res_hf_mismatch = self._run_land_gate(
            files=files,
            file_contents={
                "tasks/demo-task/task.toml": (200, _b64(admitted_toml)),
                "tasks/demo-task/data.json": (200, _b64(json.dumps(SAMPLE_DATA_JSON))),
            },
            hf_opener=lambda req, timeout=20: _FakeResp(bad_manifest),
        )
        self.assertFalse(res_hf_mismatch["ok"])
        self.assertIn("SHA-256 mismatch", res_hf_mismatch["results"][0]["hf_msg"])

        seen_urls: list[str] = []

        def ok_hf_open(req, timeout=20):
            seen_urls.append(req.full_url)
            return _FakeResp(SAMPLE_MANIFEST)

        res_ok = self._run_land_gate(
            files=files,
            file_contents={
                "tasks/demo-task/task.toml": (200, _b64(admitted_toml)),
                "tasks/demo-task/data.json": (200, _b64(json.dumps(SAMPLE_DATA_JSON))),
            },
            hf_opener=ok_hf_open,
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(seen_urls, ["https://huggingface.co/datasets/frontierwork/frontierwork-data/resolve/main/demo-task/manifest.json"])

        res_no_data = self._run_land_gate(
            files=[{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            file_contents={"tasks/demo-task/task.toml": (200, _b64(admitted_toml))},
            hf_opener=lambda req, timeout=20: (_ for _ in ()).throw(AssertionError("no HF call without data.json")),
        )
        self.assertTrue(res_no_data["ok"])

    def test_multi_task_pr_and_github_api_errors_fail_closed(self):
        admitted_toml = SAMPLE_TASK_TOML.replace('"candidate"', '"admitted"')
        res_multi = self._run_land_gate(
            files=[
                {"filename": "tasks/task-a/task.toml", "status": "added"},
                {"filename": "tasks/task-b/task.toml", "status": "added"},
            ],
            file_contents={
                "tasks/task-a/task.toml": (200, _b64(admitted_toml)),
                "tasks/task-b/task.toml": (200, _b64(SAMPLE_TASK_TOML)),
            },
        )
        self.assertFalse(res_multi["ok"])
        self.assertEqual([r["task_id"] for r in res_multi["results"]], ["task-a", "task-b"])
        self.assertTrue(res_multi["results"][0]["ok"])
        self.assertFalse(res_multi["results"][1]["ok"])

        res_files_err = self._run_land_gate(files=[], files_status=500)
        self.assertFalse(res_files_err["ok"])
        self.assertIn("HTTP 500", res_files_err["error"])

        res_data_err = self._run_land_gate(
            files=[{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            file_contents={
                "tasks/demo-task/task.toml": (200, _b64(admitted_toml)),
                "tasks/demo-task/data.json": (500, {"message": "Internal Server Error"}),
            },
        )
        self.assertFalse(res_data_err["ok"])
        self.assertIn("HTTP 500", res_data_err["results"][0]["hf_msg"])

    def test_same_repo_401_fails_closed_and_fork_tree_fallback(self):
        admitted_toml = SAMPLE_TASK_TOML.replace('"candidate"', '"admitted"')
        two_part_data = {
            "format": 1,
            "parts": {
                "environment/workspace": {"sha256": PART_SHA, "bytes": 4096, "files": 3},
                "solution/files": {"sha256": "b" * 64, "bytes": 1024, "files": 1},
            },
        }
        files = [
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/demo-task/data.json", "status": "added"},
        ]
        contents = {
            "tasks/demo-task/task.toml": (200, _b64(admitted_toml)),
            "tasks/demo-task/data.json": (200, _b64(json.dumps(two_part_data))),
        }

        same_repo_urls: list[str] = []

        def opener_401_only(req, timeout=20):
            same_repo_urls.append(req.full_url)
            raise _http_err(req.full_url, 401)

        res_same_repo = self._run_land_gate(
            files=files,
            file_contents=contents,
            hf_token="",
            is_fork=False,
            hf_opener=opener_401_only,
        )
        self.assertFalse(res_same_repo["ok"])
        self.assertEqual(len(same_repo_urls), 1)
        self.assertIn("/resolve/main/", same_repo_urls[0])

        fork_bad_tok_urls: list[str] = []

        def opener_fork_bad_tok(req, timeout=20):
            fork_bad_tok_urls.append(req.full_url)
            raise _http_err(req.full_url, 401)

        res_fork_bad_tok = self._run_land_gate(
            files=files,
            file_contents=contents,
            hf_token="expired-token",
            is_fork=True,
            hf_opener=opener_fork_bad_tok,
        )
        self.assertFalse(res_fork_bad_tok["ok"])
        self.assertEqual(len(fork_bad_tok_urls), 1)

        def opener_fork_404_tree(req, timeout=20):
            if "/resolve/main/" in req.full_url:
                raise _http_err(req.full_url, 401)
            raise _http_err(req.full_url, 404)

        res_fork_unmerged = self._run_land_gate(
            files=files,
            file_contents=contents,
            hf_token="",
            is_fork=True,
            hf_opener=opener_fork_404_tree,
        )
        self.assertFalse(res_fork_unmerged["ok"])
        self.assertIn("tree API HTTP 404", res_fork_unmerged["results"][0]["hf_msg"])

        def opener_fork_incomplete_tree(req, timeout=20):
            if "/resolve/main/" in req.full_url:
                raise _http_err(req.full_url, 401)
            return _FakeResp([
                {"type": "file", "path": "demo-task/manifest.json", "size": 512},
                {"type": "file", "path": "demo-task/runtime.tar.zst", "size": 2048},
            ])

        res_fork_missing_admit = self._run_land_gate(
            files=files,
            file_contents=contents,
            hf_token="",
            is_fork=True,
            hf_opener=opener_fork_incomplete_tree,
        )
        self.assertFalse(res_fork_missing_admit["ok"])
        self.assertIn("demo-task/admit.tar.zst", res_fork_missing_admit["results"][0]["hf_msg"])

        def opener_fork_complete_tree(req, timeout=20):
            if "/resolve/main/" in req.full_url:
                raise _http_err(req.full_url, 401)
            return _FakeResp([
                {"type": "file", "path": "demo-task/manifest.json", "size": 512},
                {"type": "file", "path": "demo-task/runtime.tar.zst", "size": 2048},
                {"type": "file", "path": "demo-task/admit.tar.zst", "size": 1024},
            ])

        res_fork_ok = self._run_land_gate(
            files=files,
            file_contents=contents,
            hf_token="",
            is_fork=True,
            hf_opener=opener_fork_complete_tree,
        )
        self.assertTrue(res_fork_ok["ok"])
        self.assertIn("fork tree check", res_fork_ok["results"][0]["hf_msg"])


class StrictProposalParsingTest(unittest.TestCase):
    def _fake_issues_api(self, issues: dict[int, dict]):
        def fake_api(path, token, method="GET", body=None):
            for num, payload in issues.items():
                if path.endswith(f"/issues/{num}"):
                    return 200, payload
            return 404, {"message": "Not Found"}

        return fake_api

    def test_pr23_trap_resolves_only_declared_issue_3_and_ignores_companion_5(self):
        issues = {
            3: {"number": 3, "labels": [{"name": "task-proposal"}, {"name": "track-b"}]},
            5: {"number": 5, "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}]},
        }
        pr23_body = (
            "## Task\n\n"
            "- Proposal issue (required for new tasks; for fixes use `Fixes #<issue>`): `#3`\n"
            "- Task id: `tdc-prototype`\n\n"
            "### Toolchain, EULA & Draft Status Disclosure\n"
            "- Opened as **Draft** because proposal issue `#3` does not yet carry `proposal:accepted`.\n"
            "- Shares packages with companion PR `tdc-code-density` (`#5`); once `#5` merges, rebase.\n"
        )
        api_fn = self._fake_issues_api(issues)
        self.assertEqual(pr_overview.extract_proposal_issue_numbers(pr23_body, repo="frontierwork/frontierwork"), [3])
        ok, msg = pr_overview.evaluate_proposal_link("frontierwork/frontierwork", pr23_body, "new task", "tok", api_fn=api_fn)
        self.assertFalse(ok)
        self.assertIn("#3", msg)
        self.assertIn("not labeled `proposal:accepted`", msg)
        linked = pr_overview.find_linked_proposal("frontierwork/frontierwork", pr23_body, "tok", api_fn=api_fn)
        self.assertIsNotNone(linked)
        self.assertEqual(linked["number"], 3)

    def test_accepts_explicit_proposal_declarations_when_approved(self):
        issues = {
            5: {"number": 5, "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}]},
            13: {"number": 13, "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}]},
        }
        api_fn = self._fake_issues_api(issues)
        for body, expected_num in (
            ("- Proposal issue (required for new tasks; for fixes use `Fixes #<issue>`): `#5` (Proposal: #5)\n", 5),
            ("Proposal: #13\n", 13),
            ("- **Proposal issue:** `#13`\n", 13),
            ("**Proposal:** https://github.com/frontierwork/frontierwork/issues/13\n", 13),
            ("- Proposal: [FW05](https://github.com/frontierwork/frontierwork/issues/5)\n", 5),
            ("- Proposal: [#5](https://github.com/frontierwork/frontierwork/issues/5)\n", 5),
        ):
            ok, msg = pr_overview.evaluate_proposal_link("frontierwork/frontierwork", body, "new task", "tok", api_fn=api_fn)
            self.assertTrue(ok, f"expected pass for {body!r}: {msg}")
            self.assertIn(f"`#{expected_num}`", msg)
            linked = pr_overview.find_linked_proposal("frontierwork/frontierwork", body, "tok", api_fn=api_fn)
            self.assertEqual(linked["number"], expected_num)

    def test_blocks_missing_declaration_and_smuggling_variants(self):
        issues = {
            3: {"number": 3, "labels": [{"name": "task-proposal"}, {"name": "track-b"}]},
            5: {"number": 5, "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}]},
        }
        api_fn = self._fake_issues_api(issues)
        for bad_body in (
            "Implements new task related to companion task (#5).\n",
            "- Proposal issue (required for new tasks; for fixes use `Fixes #<issue>`): `#`\nCompanion (#5).\n",
            "<!-- Proposal: #5 -->\nNo visible proposal declaration.\n",
            "Proposal: https://github.com/other/repo/issues/5\n",
            "- Proposal: [#5](https://github.com/other/repo/issues/99)\n",
            "- Proposal: [#5](https://evil.example/issues/99)\n",
            "Proposal #3 is related to companion task: #5\n",
            "Intro\r\n```md\r\nProposal: #5\r\n```\r\n",
        ):
            self.assertEqual(pr_overview.extract_proposal_issue_numbers(bad_body, repo="frontierwork/frontierwork"), [])
            ok, msg = pr_overview.evaluate_proposal_link("frontierwork/frontierwork", bad_body, "new task", "tok", api_fn=api_fn)
            self.assertFalse(ok, f"expected fail for {bad_body!r}")
            self.assertIn("missing `Proposal: #<issue>`", msg)
            self.assertIsNone(pr_overview.find_linked_proposal("frontierwork/frontierwork", bad_body, "tok", api_fn=api_fn))

        same_line_smuggle = "- Proposal issue (required for new tasks; for fixes use `Fixes #<issue>`): `#3` (companion #5)\n"
        self.assertEqual(pr_overview.extract_proposal_issue_numbers(same_line_smuggle, repo="frontierwork/frontierwork"), [3])
        ok_same, msg_same = pr_overview.evaluate_proposal_link(
            "frontierwork/frontierwork", same_line_smuggle, "new task", "tok", api_fn=api_fn
        )
        self.assertFalse(ok_same)
        self.assertIn("#3", msg_same)

        dual_decl = "- Proposal issue: `#3`\nProposal: #5\n"
        ok_dual, msg_dual = pr_overview.evaluate_proposal_link(
            "frontierwork/frontierwork", dual_decl, "new task", "tok", api_fn=api_fn
        )
        self.assertFalse(ok_dual)
        self.assertIn("#3", msg_dual)

    def test_crlf_fenced_blocks_ignored_for_proposals_and_slash_commands(self):
        crlf_proposal = "Notes\r\n```md\r\nProposal: #5\r\n```\r\n"
        self.assertEqual(pr_overview.extract_proposal_issue_numbers(crlf_proposal, repo="frontierwork/frontierwork"), [])
        self.assertEqual(pr_land.parse_land_command("Example:\r\n```bash\r\n/land\r\n```\r\n"), (False, False, False, ""))
        self.assertEqual(pr_confirm.parse_confirm_command("Example:\r\n```\r\n/confirm\r\n```\r\n"), (False, "", ""))
        self.assertEqual(
            common.parse_slash_command("Example:\r\n```sh\r\n/approve\r\n```\r\n", ("/approve",)),
            (None, []),
        )


class SiblingReadmissionLandTest(unittest.TestCase):
    def test_split_new_and_sibling_tasks_rules(self):
        files = [
            {"filename": "images/linux/packages/slime-cua-runtime-0.3.0/package.toml", "status": "added"},
            {"filename": "tasks/ingolstadt-gtfs-peak/admission.json", "status": "modified"},
            {"filename": "tasks/ingolstadt-gtfs-peak/environment/Dockerfile", "status": "modified"},
            {"filename": "tasks/slime-cua-rl/task.toml", "status": "added"},
            {"filename": "tasks/slime-cua-rl/data.json", "status": "added"},
        ]
        existing = {"ingolstadt-gtfs-peak"}
        task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
        self.assertEqual(pr_kind, "new task")
        self.assertEqual(task_ids, ["ingolstadt-gtfs-peak", "slime-cua-rl"])

        new_ids, sib_ids, bad = pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
        self.assertEqual(new_ids, ["slime-cua-rl"])
        self.assertEqual(sib_ids, ["ingolstadt-gtfs-peak"])
        self.assertEqual(bad, {})

        tampered = files + [{"filename": "tasks/ingolstadt-gtfs-peak/tests/checks.py", "status": "modified"}]
        _, _, bad_tampered = pr_overview.split_new_and_sibling_tasks(tampered, task_ids, existing)
        self.assertEqual(bad_tampered, {"ingolstadt-gtfs-peak": ["tests/checks.py"]})

        removed = [
            {"filename": "tasks/ingolstadt-gtfs-peak/admission.json", "status": "removed"},
            {"filename": "tasks/slime-cua-rl/task.toml", "status": "added"},
        ]
        _, _, bad_removed = pr_overview.split_new_and_sibling_tasks(removed, task_ids, existing)
        self.assertEqual(bad_removed, {"ingolstadt-gtfs-peak": ["admission.json"]})

    def test_confirm_picks_new_task_id_over_alphabetically_earlier_sibling(self):
        comments: list[str] = []
        pr_files = [
            {"filename": "tasks/alpha-existing/admission.json", "status": "modified"},
            {"filename": "tasks/alpha-existing/environment/Dockerfile", "status": "modified"},
            {"filename": "tasks/zebra-new/task.toml", "status": "added"},
            {"filename": "tasks/zebra-new/data.json", "status": "added"},
        ]

        def fake_api(path, token, method="GET", body=None):
            if "/collaborators/" in path:
                who = path.split("/collaborators/", 1)[1].split("/", 1)[0]
                return 200, {"permission": "write" if who == "reviewer1" else "read"}
            if method == "GET" and path.endswith("/pulls/7"):
                return 200, {
                    "number": 7,
                    "state": "open",
                    "draft": False,
                    "user": {"login": "contributor1"},
                    "head": {"sha": SHA_1},
                    "body": "Proposal: #2\nPaired HF PR: `refs/pr/14`\n",
                }
            if method == "GET" and path.endswith("/issues/2"):
                return 200, {
                    "number": 2,
                    "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}],
                    "user": {"login": "contributor1"},
                    "body": "",
                }
            if method == "GET" and path.endswith("/pulls/7/reviews?per_page=100"):
                return 200, [{"user": {"login": "reviewer1"}, "state": "APPROVED"}]
            if method == "GET" and "/check-runs" in path:
                return 200, {
                    "check_runs": [
                        {"id": 1, "name": "check", "status": "completed", "conclusion": "success"},
                        {"id": 2, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                    ]
                }
            if method == "GET" and "contents/tasks/zebra-new/data.json" in path:
                return 200, _b64(json.dumps(SAMPLE_DATA_JSON))
            if method == "GET" and path.endswith("/issues/7"):
                return 200, {"labels": [{"name": "new task"}, {"name": "waiting on provider"}]}
            if method == "POST" and path.endswith("/issues/7/comments"):
                comments.append(body["body"])
                return 201, {"id": 1001}
            return 200, {}

        event = {
            "issue": {"number": 7, "pull_request": {"url": "https://api.github.com/repos/frontierwork/frontierwork/pulls/7"}},
            "comment": {"id": 501, "user": {"login": "contributor1"}, "body": "/confirm"},
        }
        rc = pr_confirm.process_confirm_event(
            "frontierwork/frontierwork",
            event,
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=lambda r, n, t: pr_files,
            existing_tasks_fn=lambda: {"alpha-existing"},
            discord_webhook="",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(comments), 1)
        self.assertIn("`tasks/zebra-new`", comments[0])
        self.assertNotIn("`tasks/alpha-existing`", comments[0])

    def _run_sibling_land(self, *, files, existing, dry_run=False):
        base_case = PrLandWorkflowTest()
        h = base_case._make_land_harness(pr_kind="new task", release="candidate", has_data=True)
        base_api = h["api_fn"]

        def wrapped_api(path, token, method="GET", body=None):
            if method == "GET" and "/pulls/18/files" in path:
                return 200, files
            return base_api(path, token, method=method, body=body)

        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=dry_run,
            hf_write_token="test-hf-write-token",
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            api_fn=wrapped_api,
            hf_opener=h["hf_opener"],
            existing_tasks_fn=lambda: set(existing),
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        return rc, h["state"]

    def test_land_allows_valid_sibling_base_image_readmission(self):
        files = [
            {"filename": "images/linux/packages/demo-pkg-1.0/package.toml", "status": "added"},
            {"filename": "tasks/alpha-existing/admission.json", "status": "modified"},
            {"filename": "tasks/alpha-existing/environment/Dockerfile", "status": "modified"},
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/demo-task/data.json", "status": "added"},
        ]
        rc_dry, state_dry = self._run_sibling_land(files=files, existing={"alpha-existing"}, dry_run=True)
        self.assertEqual(rc_dry, 0)
        self.assertIn("sibling re-admissions: `tasks/alpha-existing`", state_dry["comments"][0])
        self.assertIn("tasks/demo-task/task.toml", state_dry["comments"][0])

        rc_live, state_live = self._run_sibling_land(files=files, existing={"alpha-existing"}, dry_run=False)
        self.assertEqual(rc_live, 0)
        self.assertEqual(state_live["merge_calls"][0]["sha"], SHA_2)
        self.assertIn(("hf_merge_pr", 13), state_live["events"])

    def test_land_blocks_disallowed_sibling_edits_and_two_new_tasks(self):
        bad_sibling_files = [
            {"filename": "tasks/alpha-existing/admission.json", "status": "modified"},
            {"filename": "tasks/alpha-existing/tests/checks.py", "status": "modified"},
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/demo-task/data.json", "status": "added"},
        ]
        rc_bad, state_bad = self._run_sibling_land(files=bad_sibling_files, existing={"alpha-existing"})
        self.assertEqual(rc_bad, 1)
        self.assertEqual(state_bad["events"], [])
        self.assertIn("may only touch `environment/Dockerfile` and `admission.json`", state_bad["comments"][0])
        self.assertIn("`tests/checks.py`", state_bad["comments"][0])

        bad_data_files = [
            {"filename": "tasks/alpha-existing/data.json", "status": "modified"},
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/demo-task/data.json", "status": "added"},
        ]
        rc_data, state_data = self._run_sibling_land(files=bad_data_files, existing={"alpha-existing"})
        self.assertEqual(rc_data, 1)
        self.assertEqual(state_data["events"], [])
        self.assertIn("`data.json`", state_data["comments"][0])

        two_new_files = [
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/other-new/task.toml", "status": "added"},
        ]
        rc_two, state_two = self._run_sibling_land(files=two_new_files, existing=set())
        self.assertEqual(rc_two, 1)
        self.assertEqual(state_two["events"], [])
        self.assertIn("must add exactly 1 new task (found 2)", state_two["comments"][0])

    def test_overview_marks_sibling_row_and_verifies_sibling_against_hf_main(self):
        md = pr_overview.render_overview_markdown(
            pr_kind="new task",
            head_sha=SHA_1,
            proposal_status="✅ Approved proposal `#2` (`proposal:accepted`)",
            task_rows=[
                {
                    "task_id": "slime-cua-rl",
                    "is_sibling": False,
                    "field": "rl",
                    "origin": "research",
                    "interface": "shell",
                    "difficulty": "days",
                    "release": "candidate",
                    "packages": "`slime`",
                    "constraints": "20",
                    "admission": "✅ admitted",
                    "data_status": "✅ Verified",
                    "has_data_json": True,
                },
                {
                    "task_id": "ingolstadt-gtfs-peak",
                    "is_sibling": True,
                    "field": "traffic",
                    "origin": "research",
                    "interface": "shell",
                    "difficulty": "hours",
                    "release": "admitted",
                    "packages": "`sumo`",
                    "constraints": "9",
                    "admission": "✅ admitted",
                    "data_status": "✅ Verified at `frontierwork/frontierwork-data` @ `main`",
                    "has_data_json": True,
                },
            ],
        )
        self.assertIn("#### Task: `tasks/slime-cua-rl`\n", md)
        self.assertIn("#### Task: `tasks/ingolstadt-gtfs-peak` *(sibling base-image re-admission)*\n", md)

        seen_revs: list[str] = []

        def fake_fetch(repo, path, ref, token, **kwargs):
            if path.endswith("/data.json"):
                return json.dumps(SAMPLE_DATA_JSON)
            return None

        def fake_verify(task_id, data_json, hf_repo, hf_rev, hf_token, **kwargs):
            seen_revs.append(f"{task_id}@{hf_rev}")
            return True, f"✅ Verified at `{hf_repo}` @ `{hf_rev}`", SAMPLE_MANIFEST

        orig_fetch = pr_overview._fetch_file
        orig_verify = pr_overview.verify_hf_manifest
        try:
            pr_overview._fetch_file = fake_fetch
            pr_overview.verify_hf_manifest = fake_verify
            sib_row = pr_overview._inspect_task(
                "frontierwork/frontierwork",
                "ingolstadt-gtfs-peak",
                SHA_1,
                "Paired HF PR: `refs/pr/14`",
                "gh-tok",
                "hf-tok",
                is_sibling=True,
            )
            new_row = pr_overview._inspect_task(
                "frontierwork/frontierwork",
                "slime-cua-rl",
                SHA_1,
                "Paired HF PR: `refs/pr/14`",
                "gh-tok",
                "hf-tok",
                is_sibling=False,
            )
        finally:
            pr_overview._fetch_file = orig_fetch
            pr_overview.verify_hf_manifest = orig_verify

        self.assertTrue(sib_row["is_sibling"])
        self.assertFalse(new_row["is_sibling"])
        self.assertEqual(seen_revs, ["ingolstadt-gtfs-peak@main", "slime-cua-rl@refs/pr/14"])


class LiteLandingAndHfSyncTest(unittest.TestCase):
    def test_land_lite_dry_run_full_sequence_and_guards(self):
        helper = PrLandWorkflowTest()
        h = helper._make_land_harness()
        seen_splits: list[object] = []
        seen_push: list[dict] = []

        def fake_pub(root, tok, splits=None):
            seen_splits.append(splits)
            return h["publish_meta_fn"](root, tok)

        def fake_push(**kwargs):
            seen_push.append(dict(kwargs))
            return h["push_admitted_fn"](**kwargs)

        rc_dry = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=True,
            lite=True,
            hf_write_token="test-hf-write-token",
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=fake_pub,
            push_admitted_fn=fake_push,
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc_dry, 0)
        self.assertEqual(seen_splits, [])
        self.assertEqual(seen_push, [])
        self.assertIn("/land --lite --dry-run` Preflight Passed", h["state"]["comments"][0])
        self.assertIn("Move `tasks/demo-task/` -> `lite/demo-task/`", h["state"]["comments"][0])
        self.assertIn("--split demo-task=lite", h["state"]["comments"][0])

        h["state"]["comments"].clear()
        rc_live = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            lite=True,
            hf_write_token="test-hf-write-token",
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            api_fn=h["api_fn"],
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=fake_pub,
            push_admitted_fn=fake_push,
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc_live, 0)
        self.assertEqual(seen_splits, [{"demo-task": "lite"}])
        self.assertEqual(seen_push[0]["source_root"], "tasks")
        self.assertEqual(seen_push[0]["target_release"], "lite")
        self.assertIn("Landed to Lite (0 pts)", h["state"]["comments"][0])
        self.assertIn("Merged to Lite", h["state"]["discord_posts"][0][1]["title"])
        fields = {f["name"]: f["value"] for f in h["state"]["discord_posts"][0][1]["fields"]}
        self.assertIn("lite/demo-task", fields["Task"])
        self.assertIn("Lite (0 pts)", fields["Status"])

        h_tool = helper._make_land_harness(pr_kind="tooling/ci", has_data=False, confirm_sha=None)
        rc_tool = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=True,
            lite=True,
            api_fn=h_tool["api_fn"],
            hf_opener=h_tool["hf_opener"],
            existing_tasks_fn=h_tool["existing_tasks_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc_tool, 1)
        self.assertIn("only valid on a `new task` PR", h_tool["state"]["comments"][0])

        bonus_toml = (
            SAMPLE_TASK_TOML
            + '\n[metadata.credits]\ntrack = "track-a"\nauthors = ["Jeffjeno"]\n'
            + '\n[metadata.credits.bonus]\npoints = 0.5\nreason = "Hard"\napproved_by = "Jeffjeno"\n'
        )
        h_bonus = helper._make_land_harness()
        orig_api = h_bonus["api_fn"]

        def bonus_api(path, token, method="GET", body=None):
            if method == "GET" and "contents/tasks/demo-task/task.toml" in path:
                return 200, _b64(bonus_toml)
            return orig_api(path, token, method=method, body=body)

        rc_bonus = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "test-gh-token",
            dry_run=False,
            lite=True,
            hf_write_token="test-hf-write-token",
            api_fn=bonus_api,
            hf_opener=h_bonus["hf_opener"],
            existing_tasks_fn=h_bonus["existing_tasks_fn"],
            publish_meta_fn=fake_pub,
            push_admitted_fn=fake_push,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc_bonus, 1)
        self.assertIn("cannot declare `[metadata.credits.bonus]`", h_bonus["state"]["comments"][0])
        self.assertEqual(h_bonus["state"]["events"], [])

        fallback = pr_land.render_fork_fallback_comment(
            pr_number=18,
            task_id="demo-task",
            head_ref="feat/demo",
            hf_completed=True,
            reason="fork push blocked",
            source_root="tasks",
            target_release="lite",
        )
        self.assertIn("git mv tasks/demo-task lite/demo-task", fallback)
        self.assertIn("/land --lite", fallback)

    def test_land_gate_supports_lite_release_and_checks_cross_root_moves(self):
        lg = LandGateTest()
        lite_toml = SAMPLE_TASK_TOML.replace('"candidate"', '"lite"')
        admitted_toml = SAMPLE_TASK_TOML.replace('"candidate"', '"admitted"')
        lite_files = [
            {"filename": "lite/demo-task/task.toml", "status": "added"},
            {"filename": "lite/demo-task/data.json", "status": "added"},
        ]

        res_ok = lg._run_land_gate(
            files=lite_files,
            file_contents={
                "lite/demo-task/task.toml": (200, _b64(lite_toml)),
                "lite/demo-task/data.json": (200, _b64(json.dumps(SAMPLE_DATA_JSON))),
            },
            hf_opener=lambda req, timeout=20: _FakeResp(SAMPLE_MANIFEST),
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["task_paths"], ["lite/demo-task"])

        res_wrong_rel = lg._run_land_gate(
            files=lite_files,
            file_contents={
                "lite/demo-task/task.toml": (200, _b64(admitted_toml)),
                "lite/demo-task/data.json": (200, _b64(json.dumps(SAMPLE_DATA_JSON))),
            },
            hf_opener=lambda req, timeout=20: _FakeResp(SAMPLE_MANIFEST),
        )
        self.assertFalse(res_wrong_rel["ok"])
        self.assertIn('expected `"lite"`', res_wrong_rel["results"][0]["release_msg"])

        promote_files = [
            {"filename": "lite/demo-task/task.toml", "status": "removed"},
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
        ]

        def fake_api_promote(path, token, method="GET", body=None):
            if "/pulls/25/files" in path:
                return 200, promote_files
            if f"contents/tasks/demo-task/task.toml?ref={SHA_1}" in path:
                return 200, _b64(SAMPLE_TASK_TOML)
            return 404, {"message": "Not Found"}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            p = base / "lite" / "demo-task" / "task.toml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("", encoding="utf-8")
            res_promote_cand = land_gate.run_gate(
                repo="frontierwork/frontierwork",
                pr_number=25,
                head_sha=SHA_1,
                token="test-gh-token",
                base_root=base,
                api_fn=fake_api_promote,
            )
        self.assertFalse(res_promote_cand["ok"])
        self.assertEqual(res_promote_cand["pr_kind"], "task fix")
        self.assertIn('expected `"admitted"`', res_promote_cand["results"][0]["release_msg"])

    def test_hf_sync_readme_renders_core_and_lite_splits(self):
        sync_spec = importlib.util.spec_from_file_location("fw_sync_data", REPO_ROOT / "skills" / "sync-data" / "sync.py")
        assert sync_spec and sync_spec.loader
        sync_mod = importlib.util.module_from_spec(sync_spec)
        sync_spec.loader.exec_module(sync_mod)

        manifests = {
            "core-task": SAMPLE_MANIFEST,
            "lite-task": SAMPLE_MANIFEST,
        }
        splits = {"core-task": "Core"}
        splits.update(sync_mod.parse_split_overrides(["lite-task=lite"]))
        readme = sync_mod.render_dataset_readme("frontierwork/frontierwork-data", manifests, splits=splits)
        self.assertIn("| Task ID | Split | Parts |", readme)
        self.assertIn("| `core-task` | Core |", readme)
        self.assertIn("| `lite-task` | Lite |", readme)
        self.assertIn("-p lite", readme)
        self.assertIn("restore lite --runtime-only", readme)

        wf_text = (REPO_ROOT / ".github" / "workflows" / "pr-land.yml").read_text(encoding="utf-8")
        self.assertIn("LAND_LITE: ${{ needs.gate.outputs.lite }}", wf_text)
        self.assertIn("lite: ${{ steps.check.outputs.lite }}", wf_text)

    def test_move_to_lite_preserves_admission_hash_and_syncs_zero_point_credits(self):
        import shutil
        from frontierwork import credits as fw_credits, image as fw_image, record as fw_record, spec as fw_spec, sync as fw_sync

        with tempfile.TemporaryDirectory(prefix="fw-land-lite-move-") as tmp:
            clone = Path(tmp) / "repo"
            shutil.copytree(fw_spec.IMAGE_DIR, clone / "images" / "linux", ignore=shutil.ignore_patterns(*fw_spec.IGNORED_NAMES))
            (clone / fw_credits.REGISTRY).write_text(
                (REPO_ROOT / fw_credits.REGISTRY).read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (clone / "README.md").write_text(
                f"# Demo\n\n{fw_credits.README_START}\nold\n{fw_credits.README_END}\n",
                encoding="utf-8",
            )
            example = REPO_ROOT / "examples" / "vibclean-hum"
            src_dir = clone / "tasks" / example.name
            shutil.copytree(example, src_dir, ignore=shutil.ignore_patterns(*fw_spec.IGNORED_NAMES))
            toml_path = src_dir / "task.toml"
            toml_text = toml_path.read_text(encoding="utf-8").replace('release = "format-example"', 'release = "candidate"', 1)
            toml_text += '\n[metadata.credits]\ntrack = "track-a"\npr = 77\nauthors = ["1105623876"]\nreviewers = ["Dcx-swjtu"]\n'
            toml_path.write_text(toml_text, encoding="utf-8")
            fw_sync.sync(src_dir)
            adm_path = src_dir / "admission.json"
            if adm_path.is_file():
                adm = json.loads(adm_path.read_text(encoding="utf-8"))
                adm["image"] = fw_image.for_task(src_dir)
                adm["content_sha256"] = fw_record.content_hash(src_dir)
                adm_path.write_text(json.dumps(adm, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            dst_dir = clone / "lite" / example.name
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            src_dir.rename(dst_dir)
            lite_toml, changed = pr_land.flip_release((dst_dir / "task.toml").read_text(encoding="utf-8"), target_release="lite")
            self.assertTrue(changed)
            (dst_dir / "task.toml").write_text(lite_toml, encoding="utf-8")

            ok, err = pr_land.validate_modified_task(REPO_ROOT, dst_dir, target_release="lite")
            self.assertTrue(ok, err)
            changed_docs = fw_sync.sync_contributor_docs(clone)
            self.assertEqual(changed_docs, [fw_credits.DOC, fw_credits.README_DOC])
            contrib_md = (clone / fw_credits.DOC).read_text(encoding="utf-8")
            self.assertIn("## Lite Tasks (0 pts · Acknowledgements)", contrib_md)
            self.assertIn("[vibclean-hum](lite/vibclean-hum/)", contrib_md)
            self.assertIn("Lite task: vibclean-hum (0 pts)", contrib_md)
            readme_md = (clone / "README.md").read_text(encoding="utf-8")
            self.assertIn("**Acknowledgements:** Yiwei Weng", readme_md)
            self.assertNotIn(">Contributors<", readme_md)


class HardeningWorkflowAndCleanupTest(unittest.TestCase):
    def test_review_labels_workflow_drops_pull_request_target_and_supports_dispatch(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "review-labels.yml").read_text(encoding="utf-8")
        self.assertNotIn("pull_request_target", wf_text)
        self.assertIn("workflow_dispatch:", wf_text)
        self.assertIn("pr_number:", wf_text)
        self.assertIn("github.event_name == 'workflow_dispatch'", wf_text)

    def test_workflow_run_invalidates_stale_provider_and_ready_labels_by_sha(self):
        labels = ["new task", "waiting on provider"]
        comments: list[dict] = [
            {
                "id": 501,
                "user": {"login": "github-actions[bot]"},
                "body": common.format_signoff_marker(SHA_1, "reviewer1"),
            }
        ]

        def fake_api(path, token, method="GET", body=None):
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
            if method == "GET" and path.endswith("/issues/18/comments?per_page=100"):
                return 200, list(comments)
            return 200, {}

        files_fn = lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}]

        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"conclusion": "success", "head_sha": SHA_1}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            resolve_prs_fn=lambda r, wf, t: [
                {
                    "number": 18,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": SHA_1},
                    "labels": [{"name": n} for n in labels],
                }
            ],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on provider"])

        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"conclusion": "success", "head_sha": SHA_2}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            resolve_prs_fn=lambda r, wf, t: [
                {
                    "number": 18,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": SHA_2},
                    "labels": [{"name": n} for n in labels],
                }
            ],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on reviewer"])

        labels[:] = ["new task", "ready"]
        comments.append(
            {
                "id": 502,
                "user": {"login": "github-actions[bot]"},
                "body": common.format_confirm_marker(SHA_2, "provider1", ""),
            }
        )
        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"conclusion": "success", "head_sha": SHA_2}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            resolve_prs_fn=lambda r, wf, t: [
                {
                    "number": 18,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": SHA_2},
                    "labels": [{"name": n} for n in labels],
                }
            ],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "ready"])

    def test_workflow_dispatch_reconciles_approved_and_changes_requested_fork_pr(self):
        labels = ["new task", "waiting on reviewer"]
        comments: list[dict] = []
        reviews = [{"user": {"login": "reviewer1"}, "state": "APPROVED"}]
        discord_posts: list[tuple[str, str, dict]] = []

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/pulls/49"):
                return 200, {
                    "number": 49,
                    "state": "open",
                    "draft": False,
                    "title": "Add demo-task",
                    "html_url": "https://github.com/frontierwork/frontierwork/pull/49",
                    "user": {"login": "fork-author"},
                    "head": {"sha": SHA_1},
                    "body": "Proposal: #4\nPaired HF PR: `refs/pr/25`\n",
                }
            if method == "GET" and path.endswith("/issues/49"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "DELETE" and "/issues/49/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                if name in labels:
                    labels.remove(name)
                return 200, {}
            if method == "POST" and path.endswith("/issues/49/labels"):
                for lbl in body["labels"]:
                    if lbl not in labels:
                        labels.append(lbl)
                return 200, {}
            if method == "GET" and path.endswith("/pulls/49/reviews?per_page=100"):
                return 200, list(reviews)
            if method == "GET" and path.endswith("/issues/49/comments?per_page=100"):
                return 200, list(comments)
            if method == "POST" and path.endswith("/issues/49/comments"):
                item = {"id": 801, "user": {"login": "github-actions[bot]"}, "body": body["body"]}
                comments.append(item)
                return 201, item
            if method == "GET" and path.endswith("/issues/4"):
                return 200, {
                    "number": 4,
                    "user": {"login": "fork-author"},
                    "body": "",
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

        files_fn = lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}]
        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_dispatch",
            {"inputs": {"pr_number": "49"}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            is_maintainer_fn=lambda r, u, t: u == "reviewer1",
            existing_tasks_fn=set,
            discord_webhook="https://discord.test/api/webhooks/1/tok",
            discord_post_fn=lambda wh, *, thread_id, embed, opener=None: discord_posts.append((wh, thread_id, embed)) or {},
        )
        self.assertEqual(labels, ["new task", "waiting on provider"])
        self.assertEqual(len(comments), 1)
        self.assertIn(f"frontierwork-provider-signoff:sha={SHA_1}:reviewer=reviewer1", comments[0]["body"])
        self.assertEqual(len(discord_posts), 1)

        reviews.append({"user": {"login": "reviewer2"}, "state": "CHANGES_REQUESTED"})
        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_dispatch",
            {"inputs": {"pr_number": "49"}},
            "test-gh-token",
            api_fn=fake_api,
            list_files_fn=files_fn,
            is_maintainer_fn=lambda r, u, t: u in ("reviewer1", "reviewer2"),
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on author"])

    def test_close_superseded_hf_prs_scopes_strictly_to_task_prefix(self):
        status_calls: list[tuple[str, dict]] = []
        comment_calls: list[tuple[str, dict]] = []

        class _TextResp:
            def __init__(self, text: str, status: int = 200):
                self._body = text.encode("utf-8")
                self.status = status

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_hf_open(req, timeout=30):
            url = req.full_url
            if "/discussions?status=open&p=0" in url:
                return _FakeResp(
                    {
                        "discussions": [
                            {"num": 8, "isPullRequest": True, "status": "open"},
                            {"num": 13, "isPullRequest": True, "status": "open"},
                            {"num": 19, "isPullRequest": True, "status": "open"},
                            {"num": 20, "isPullRequest": True, "status": "open"},
                        ]
                    }
                )
            if url.endswith("/discussions/8"):
                return _FakeResp({"events": [{"type": "commit", "data": {"oid": "head8", "parents": ["base8"]}}]})
            if url.endswith("/discussions/19"):
                return _FakeResp({"events": [{"type": "commit", "data": {"oid": "head19", "parents": ["base19"]}}]})
            if url.endswith("/discussions/20"):
                return _FakeResp({"events": [{"type": "commit", "data": {"oid": "head20", "parents": ["base20"]}}]})
            if "/compare/base8..head8?raw=true" in url:
                return _TextResp("A\tdemo-task/manifest.json\nA\tdemo-task/runtime.tar.zst\n")
            if "/compare/base19..head19?raw=true" in url:
                return _TextResp("A\tdemo-task/manifest.json\nA\tother-task/manifest.json\n")
            if "/compare/base20..head20?raw=true" in url:
                return _TextResp("A\tother-task/manifest.json\n")
            if req.get_method() == "POST" and url.endswith("/comment"):
                comment_calls.append((url, json.loads(req.data.decode("utf-8"))))
                return _FakeResp({"ok": True}, status=201)
            if req.get_method() == "POST" and url.endswith("/status"):
                status_calls.append((url, json.loads(req.data.decode("utf-8"))))
                return _FakeResp({"ok": True}, status=200)
            raise _http_err(url, 404)

        closed = pr_land.close_superseded_hf_prs(
            "frontierwork/frontierwork-data",
            "demo-task",
            13,
            "test-hf-write-token",
            pr_number=18,
            opener=fake_hf_open,
        )
        self.assertEqual(closed, [8])
        self.assertEqual(len(status_calls), 1)
        self.assertTrue(status_calls[0][0].endswith("/discussions/8/status"))
        self.assertEqual(status_calls[0][1], {"status": "closed"})
        self.assertEqual(len(comment_calls), 1)
        self.assertIn("GitHub PR #18", comment_calls[0][1]["comment"])

    def test_execute_land_clears_ready_label_closes_proposal_and_superseded_hf_prs(self):
        helper = PrLandWorkflowTest()
        h = helper._make_land_harness()
        orig_api = h["api_fn"]
        pr_labels = ["new task", "ready"]
        prop_patches: list[tuple[str, dict, str]] = []
        prop_comments: list[tuple[str, str]] = []
        deleted_labels: list[tuple[str, str]] = []

        def tracking_api(path, tok, method="GET", body=None):
            if method == "GET" and path.endswith("/issues/18"):
                return 200, {"labels": [{"name": n} for n in pr_labels]}
            if method == "DELETE" and "/issues/18/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                deleted_labels.append((name, tok))
                if name in pr_labels:
                    pr_labels.remove(name)
                return 200, {}
            if method == "PATCH" and path.endswith("/issues/4"):
                prop_patches.append((path, dict(body), tok))
                return 200, {"number": 4, "state": "closed"}
            if method == "POST" and path.endswith("/issues/4/comments"):
                prop_comments.append((body["body"], tok))
                return 201, {"id": 1001}
            return orig_api(path, tok, method=method, body=body)

        rc = pr_land.execute_land(
            "frontierwork/frontierwork",
            18,
            "maint1",
            "land-tok-val",
            checks_token="checks-tok-val",
            dry_run=False,
            hf_write_token="test-hf-write-token",
            api_fn=tracking_api,
            hf_opener=h["hf_opener"],
            existing_tasks_fn=h["existing_tasks_fn"],
            publish_meta_fn=h["publish_meta_fn"],
            push_admitted_fn=h["push_admitted_fn"],
            close_superseded_hf_fn=lambda *a, **kw: [8],
            discord_post_fn=h["discord_post_fn"],
            sleep_fn=lambda _: None,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(pr_labels, ["new task"])
        self.assertEqual(deleted_labels, [("ready", "checks-tok-val")])
        self.assertEqual(len(prop_patches), 1)
        self.assertEqual(prop_patches[0][1], {"state": "closed", "state_reason": "completed"})
        self.assertEqual(prop_patches[0][2], "checks-tok-val")
        self.assertEqual(len(prop_comments), 1)
        self.assertIn(common.CANARY_GUID, prop_comments[0][0])
        self.assertIn("PR #18", prop_comments[0][0])
        self.assertIn("Closed superseded HF PR(s) for `demo-task`: `refs/pr/8`.", h["state"]["comments"][0])
        self.assertIn("Closed linked Proposal Issue #4.", h["state"]["comments"][0])

    def test_wait_for_required_checks_retries_fork_422_and_auto_approves_action_required(self):
        clock = [0.0]
        check_calls = [0]
        approve_calls: list[tuple[str, str]] = []

        def fake_time():
            return clock[0]

        def fake_sleep(dt):
            clock[0] += dt

        def fake_api(path, tok, method="GET", body=None):
            if "/check-runs" in path:
                check_calls[0] += 1
                if check_calls[0] == 1:
                    return 422, {"message": f"No commit found for SHA: {SHA_2}"}
                if check_calls[0] == 2:
                    return 200, {
                        "check_runs": [
                            {"id": 10, "name": "check", "status": "completed", "conclusion": "action_required"},
                            {"id": 11, "name": "proposal-gate", "status": "completed", "conclusion": "action_required"},
                            {"id": 12, "name": "land-gate", "status": "completed", "conclusion": "action_required"},
                        ]
                    }
                return 200, {
                    "check_runs": [
                        {"id": 10, "name": "check", "status": "completed", "conclusion": "success"},
                        {"id": 11, "name": "proposal-gate", "status": "completed", "conclusion": "success"},
                        {"id": 12, "name": "land-gate", "status": "completed", "conclusion": "success"},
                    ]
                }
            if "/actions/runs?head_sha=" in path:
                return 200, {
                    "workflow_runs": [
                        {"id": 901, "event": "pull_request", "status": "completed", "conclusion": "action_required"},
                        {"id": 902, "event": "pull_request", "status": "completed", "conclusion": "action_required"},
                        {"id": 903, "event": "pull_request_review", "status": "completed", "conclusion": "action_required"},
                    ]
                }
            if method == "POST" and "/actions/runs/" in path and path.endswith("/approve"):
                approve_calls.append((path, tok))
                return 201, {}
            return 200, {}

        ok, msg = pr_land.wait_for_required_checks(
            "frontierwork/frontierwork",
            SHA_2,
            "checks-tok",
            approve_token="land-tok",
            api_fn=fake_api,
            sleep_fn=fake_sleep,
            time_fn=fake_time,
            timeout_s=300.0,
            poll_interval_s=10.0,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(check_calls[0], 3)
        self.assertEqual(
            approve_calls,
            [
                ("repos/frontierwork/frontierwork/actions/runs/901/approve", "land-tok"),
                ("repos/frontierwork/frontierwork/actions/runs/902/approve", "land-tok"),
            ],
        )

        clock[0] = 0.0
        ok_bad, msg_bad = pr_land.wait_for_required_checks(
            "frontierwork/frontierwork",
            SHA_2,
            "checks-tok",
            api_fn=lambda p, t, **kw: (422, {"message": "No commit found"}),
            sleep_fn=fake_sleep,
            time_fn=fake_time,
            timeout_s=300.0,
            poll_interval_s=20.0,
            fork_sync_grace_s=40.0,
        )
        self.assertFalse(ok_bad)
        self.assertIn("api_error_422", msg_bad)


class NotificationNoiseAndGateHardeningTest(unittest.TestCase):
    def test_proposal_gate_checks_api_states_and_never_skips(self):
        posted_checks: list[dict] = []
        issues_map = {
            73: {"number": 73, "labels": [{"name": "task-proposal"}, {"name": "track-a"}]},
            74: {"number": 74, "labels": [{"name": "task-proposal"}, {"name": "proposal:accepted"}]},
            75: {"number": 75, "labels": [{"name": "task-proposal"}, {"name": "proposal:closed"}]},
        }
        pr_files = [{"filename": "tasks/demo-task/task.toml", "status": "added"}]

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and "/pulls/79/files" in path:
                return 200, pr_files
            if method == "GET" and "/issues/" in path:
                num = int(path.rsplit("/", 1)[-1])
                if num in issues_map:
                    return 200, issues_map[num]
                return 404, {"message": "Not Found"}
            if method == "POST" and path.endswith("/check-runs"):
                posted_checks.append(dict(body))
                return 201, {"id": 1000 + len(posted_checks)}
            return 200, {}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            draft_pending = proposal_gate.publish_proposal_gate(
                repo="frontierwork/frontierwork",
                pr={"number": 79, "draft": True, "body": "Proposal: #73", "head": {"sha": SHA_1}},
                token="tok",
                base_root=base,
                api_fn=fake_api,
            )
            self.assertFalse(draft_pending["ok"])
            self.assertEqual(draft_pending["conclusion"], "action_required")
            self.assertFalse(draft_pending["should_fail_workflow"])
            self.assertEqual(posted_checks[-1]["name"], "proposal-gate")
            self.assertEqual(posted_checks[-1]["head_sha"], SHA_1)
            self.assertEqual(posted_checks[-1]["conclusion"], "action_required")

            ready_pending = proposal_gate.publish_proposal_gate(
                repo="frontierwork/frontierwork",
                pr={"number": 79, "draft": False, "body": "Proposal: #73", "head": {"sha": SHA_1}},
                token="tok",
                base_root=base,
                api_fn=fake_api,
            )
            self.assertEqual(ready_pending["conclusion"], "action_required")
            self.assertFalse(ready_pending["should_fail_workflow"])

            ready_closed = proposal_gate.publish_proposal_gate(
                repo="frontierwork/frontierwork",
                pr={"number": 79, "draft": False, "body": "Proposal: #75", "head": {"sha": SHA_1}},
                token="tok",
                base_root=base,
                api_fn=fake_api,
            )
            self.assertEqual(ready_closed["conclusion"], "failure")
            self.assertFalse(ready_closed["should_fail_workflow"])

            ready_approved = proposal_gate.publish_proposal_gate(
                repo="frontierwork/frontierwork",
                pr={"number": 79, "draft": False, "body": "Proposal: #74", "head": {"sha": SHA_1}},
                token="tok",
                base_root=base,
                api_fn=fake_api,
            )
            self.assertTrue(ready_approved["ok"])
            self.assertEqual(ready_approved["conclusion"], "success")
            self.assertFalse(ready_approved["should_fail_workflow"])

            def err_api(path, token, method="GET", body=None):
                if "/pulls/79/files" in path:
                    return 500, {"message": "Internal Error"}
                if method == "POST" and path.endswith("/check-runs"):
                    posted_checks.append(dict(body))
                    return 201, {"id": 2000}
                return 200, {}

            api_err = proposal_gate.publish_proposal_gate(
                repo="frontierwork/frontierwork",
                pr={"number": 79, "draft": True, "body": "Proposal: #73", "head": {"sha": SHA_1}},
                token="tok",
                base_root=base,
                api_fn=err_api,
            )
            self.assertEqual(api_err["conclusion"], "failure")
            self.assertTrue(api_err["should_fail_workflow"])

    def test_proposal_approve_and_decline_refresh_linked_open_prs_and_prevent_stale_success(self):
        posted_checks: list[dict] = []
        pr_labels = ["new task", "waiting on author"]
        prop_labels = ["task-proposal", "proposal:accepted"]

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.startswith("repos/frontierwork/frontierwork/pulls?state=open"):
                return 200, [
                    {
                        "number": 79,
                        "state": "open",
                        "draft": False,
                        "body": "Proposal: #73\n",
                        "head": {"sha": SHA_1},
                        "labels": [{"name": n} for n in pr_labels],
                    },
                    {
                        "number": 80,
                        "state": "open",
                        "draft": True,
                        "body": "Proposal: #72\n",
                        "head": {"sha": SHA_2},
                        "labels": [{"name": "new task"}],
                    },
                ]
            if method == "GET" and "/pulls/79/files" in path:
                return 200, [{"filename": "tasks/demo-task/task.toml", "status": "added"}]
            if method == "GET" and path.endswith("/issues/73"):
                return 200, {"number": 73, "labels": [{"name": n} for n in prop_labels]}
            if method == "GET" and path.endswith("/issues/79"):
                return 200, {"labels": [{"name": n} for n in pr_labels]}
            if method == "DELETE" and "/issues/79/labels/" in path:
                name = path.rsplit("/", 1)[-1].replace("%20", " ")
                if name in pr_labels:
                    pr_labels.remove(name)
                return 200, {}
            if method == "POST" and path.endswith("/issues/79/labels"):
                for lbl in body["labels"]:
                    if lbl not in pr_labels:
                        pr_labels.append(lbl)
                return 200, {}
            if method == "GET" and "/check-runs" in path:
                return 200, {"check_runs": [{"id": 1, "name": "check", "status": "completed", "conclusion": "success"}]}
            if method == "GET" and path.endswith("/pulls/79/reviews?per_page=100"):
                return 200, []
            if method == "POST" and path.endswith("/check-runs"):
                posted_checks.append(dict(body))
                return 201, {"id": 3000 + len(posted_checks)}
            return 200, {}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            res_approve = proposal_handler._refresh_linked_prs_proposal_gate(
                "frontierwork/frontierwork",
                73,
                "tok",
                base_root=base,
                api_fn=fake_api,
            )
            self.assertEqual(len(res_approve), 1)
            self.assertEqual(res_approve[0]["pr_number"], 79)
            self.assertEqual(posted_checks[-1]["conclusion"], "success")
            self.assertIn("waiting on reviewer", pr_labels)
            self.assertNotIn("waiting on author", pr_labels)

            prop_labels[:] = ["task-proposal", "proposal:closed"]
            res_decline = proposal_handler._refresh_linked_prs_proposal_gate(
                "frontierwork/frontierwork",
                73,
                "tok",
                base_root=base,
                api_fn=fake_api,
            )
            self.assertEqual(len(res_decline), 1)
            self.assertEqual(posted_checks[-1]["conclusion"], "failure")
            self.assertIn("waiting on author", pr_labels)

    def test_land_gate_publish_separates_preland_hold_from_landing_failure(self):
        posted_checks: list[dict] = []
        files = [
            {"filename": "tasks/demo-task/task.toml", "status": "added"},
            {"filename": "tasks/demo-task/data.json", "status": "added"},
        ]
        admitted_toml = SAMPLE_TASK_TOML.replace('"candidate"', '"admitted"')

        def run_pub(*, is_draft: bool, toml_text: str, hf_ok: bool, strict: bool = False):
            def fake_api(path, token, method="GET", body=None):
                if "/pulls/79/files" in path:
                    return 200, files
                if f"contents/tasks/demo-task/task.toml?ref={SHA_1}" in path:
                    return 200, _b64(toml_text)
                if f"contents/tasks/demo-task/data.json?ref={SHA_1}" in path:
                    return 200, _b64(json.dumps(SAMPLE_DATA_JSON))
                if method == "POST" and path.endswith("/check-runs"):
                    posted_checks.append(dict(body))
                    return 201, {"id": 4000 + len(posted_checks)}
                return 404, {"message": "Not Found"}

            def fake_hf(req, timeout=20):
                if hf_ok:
                    return _FakeResp(SAMPLE_MANIFEST)
                raise _http_err(req.full_url, 404)

            with tempfile.TemporaryDirectory() as td:
                return land_gate.publish_land_gate(
                    repo="frontierwork/frontierwork",
                    pr={
                        "number": 79,
                        "draft": is_draft,
                        "head": {"sha": SHA_1, "repo": {"full_name": "frontierwork/frontierwork"}},
                        "base": {"repo": {"full_name": "frontierwork/frontierwork"}},
                    },
                    token="tok",
                    hf_token="hf-tok",
                    strict=strict,
                    base_root=Path(td),
                    api_fn=fake_api,
                    hf_opener=fake_hf,
                )

        res_draft = run_pub(is_draft=True, toml_text=SAMPLE_TASK_TOML, hf_ok=False)
        self.assertEqual(res_draft["conclusion"], "action_required")
        self.assertFalse(res_draft["should_fail_workflow"])

        res_review = run_pub(is_draft=False, toml_text=SAMPLE_TASK_TOML, hf_ok=False)
        self.assertEqual(res_review["conclusion"], "action_required")
        self.assertFalse(res_review["should_fail_workflow"])

        res_bypass = run_pub(is_draft=False, toml_text=admitted_toml, hf_ok=False)
        self.assertEqual(res_bypass["conclusion"], "failure")
        self.assertTrue(res_bypass["should_fail_workflow"])

        res_strict = run_pub(is_draft=False, toml_text=SAMPLE_TASK_TOML, hf_ok=False, strict=True)
        self.assertEqual(res_strict["conclusion"], "failure")
        self.assertTrue(res_strict["should_fail_workflow"])

        res_landed = run_pub(is_draft=False, toml_text=admitted_toml, hf_ok=True)
        self.assertTrue(res_landed["ok"])
        self.assertEqual(res_landed["conclusion"], "success")
        self.assertFalse(res_landed["should_fail_workflow"])

    def test_evaluate_required_checks_uses_latest_gate_run_and_rejects_spoofed_app(self):
        runs = [
            {"id": 10, "name": "check", "status": "completed", "conclusion": "success", "app": {"id": 15368}, "check_suite": {"id": 100}},
            {"id": 20, "name": "proposal-gate", "status": "completed", "conclusion": "action_required", "app": {"id": 15368}, "check_suite": {"id": 200}},
            {"id": 30, "name": "proposal-gate", "status": "completed", "conclusion": "success", "app": {"id": 15368}, "check_suite": {"id": 201}},
            {"id": 40, "name": "land-gate", "status": "completed", "conclusion": "action_required", "app": {"id": 15368}, "check_suite": {"id": 300}},
            {"id": 50, "name": "land-gate", "status": "completed", "conclusion": "success", "app": {"id": 99999}, "check_suite": {"id": 301}},
        ]
        res = common.evaluate_required_checks(
            "frontierwork/frontierwork",
            SHA_1,
            "tok",
            api_fn=lambda p, t, **kw: (200, {"check_runs": runs}),
            required=common.LAND_REQUIRED_CHECKS,
        )
        self.assertTrue(res["checks"]["check"]["ok"])
        self.assertTrue(res["checks"]["Proposal Gate"]["ok"])
        self.assertFalse(res["checks"]["Land Gate"]["ok"])
        self.assertEqual(res["checks"]["Land Gate"]["status"], "action_required")

    def test_rubric_review_cancels_stale_head_preserves_real_fail_and_omits_running_comment(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "pr-rubric-review.yml").read_text(encoding="utf-8")
        self.assertIn("run-name:", wf_text)
        self.assertIn("PR #{0}", wf_text)
        self.assertIn("name: review PR #${{ needs.gate.outputs.pr_number }} @ ${{ needs.gate.outputs.head_short }}", wf_text)
        self.assertIn("actions: write", wf_text)
        self.assertIn("--run-id", wf_text)

        cancelled_ids: list[int] = []

        def fake_cancel_api(path, token, method="GET", body=None):
            if "status=in_progress" in path:
                return 200, {
                    "workflow_runs": [
                        {"id": 501, "display_title": "Task Implementation Rubric Review (PR #79)"},
                        {"id": 502, "display_title": "Task Implementation Rubric Review (PR #79)"},
                        {"id": 503, "display_title": "Task Implementation Rubric Review (PR #7)"},
                    ]
                }
            if "status=queued" in path:
                return 200, {"workflow_runs": []}
            if path.endswith("/runs/501/jobs?per_page=20"):
                return 200, {"jobs": [{"name": "gate"}, {"name": "review PR #79 @ 63014d5"}]}
            if path.endswith("/runs/502/jobs?per_page=20"):
                return 200, {"jobs": [{"name": "gate"}, {"name": "review PR #79 @ 958a3d5"}]}
            if path.endswith("/runs/503/jobs?per_page=20"):
                return 200, {"jobs": [{"name": "gate"}, {"name": "review PR #7 @ 63014d5"}]}
            if method == "POST" and "/actions/runs/" in path and path.endswith("/cancel"):
                rid = int(path.split("/actions/runs/", 1)[1].split("/", 1)[0])
                cancelled_ids.append(rid)
                return 202, {}
            return 200, {}

        got = common.cancel_stale_rubric_runs(
            "frontierwork/frontierwork",
            79,
            "958a3d5dcbc4d02c8f3beb650d22b543dc4b37ca",
            "tok",
            api_fn=fake_cancel_api,
        )
        self.assertEqual(got, [501])
        self.assertEqual(cancelled_ids, [501])

        posted_comments: list[str] = []
        self_cancels: list[str] = []

        def render_api_current(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/pulls/79"):
                return 200, {"state": "open", "head": {"sha": SHA_1}}
            if method == "GET" and path.endswith("/issues/79/comments?per_page=100"):
                return 200, []
            if method == "POST" and path.endswith("/issues/79/comments"):
                posted_comments.append(body["body"])
                return 201, {"id": 901, "body": body["body"]}
            if method == "POST" and path.endswith("/cancel"):
                self_cancels.append(path)
                return 202, {}
            return 200, {}

        rc_fail, sup_fail = render_harbor_check.publish_or_supersede(
            repo="frontierwork/frontierwork",
            pr_number=79,
            head_sha=SHA_1,
            md=f"{render_harbor_check.RUBRIC_MARKER}\nFAIL 7/8\n",
            passed_n=7,
            failed_n=1,
            token="tok",
            run_id="999",
            api_fn=render_api_current,
        )
        self.assertEqual(rc_fail, 1)
        self.assertFalse(sup_fail)
        self.assertEqual(len(posted_comments), 1)
        self.assertEqual(self_cancels, [])

        posted_comments.clear()

        def render_api_superseded(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/pulls/79"):
                return 200, {"state": "open", "head": {"sha": SHA_2}}
            if method == "POST" and path.endswith("/issues/79/comments"):
                posted_comments.append(body["body"])
                return 201, {"id": 902}
            if method == "POST" and path.endswith("/cancel"):
                self_cancels.append(path)
                return 202, {}
            return 200, {}

        with tempfile.TemporaryDirectory() as td:
            summary_file = Path(td) / "summary.md"
            rc_sup, sup_flag = render_harbor_check.publish_or_supersede(
                repo="frontierwork/frontierwork",
                pr_number=79,
                head_sha=SHA_1,
                md=f"{render_harbor_check.RUBRIC_MARKER}\nSTALE FAIL 7/8\n",
                passed_n=7,
                failed_n=1,
                token="tok",
                run_id="52151548864",
                summary_path=str(summary_file),
                api_fn=render_api_superseded,
            )
            self.assertEqual(rc_sup, 0)
            self.assertTrue(sup_flag)
            self.assertEqual(posted_comments, [])
            self.assertEqual(self_cancels, ["repos/frontierwork/frontierwork/actions/runs/52151548864/cancel"])
            self.assertIn("Superseded Rubric Review", summary_file.read_text(encoding="utf-8"))

        gate_src = (REPO_ROOT / "scripts" / "ci" / "pr_review_gate.py").read_text(encoding="utf-8")
        self.assertNotIn("upsert_sticky_comment(repo, pr_number, RUBRIC_MARKER, placeholder", gate_src)
        self.assertIn('"head_short": head_sha[:7]', gate_src)

    def test_draft_overview_defers_comment_post_and_sticky_comment_skips_noop_patch(self):
        comments: list[dict] = []
        patches: list[dict] = []
        posts: list[dict] = []

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and "/pulls/80/files" in path:
                return 200, [{"filename": "tasks/demo-task/task.toml", "status": "added"}]
            if method == "GET" and path.endswith("/issues/72"):
                return 200, {"number": 72, "labels": [{"name": "task-proposal"}]}
            if method == "GET" and path.endswith("/issues/80"):
                return 200, {"labels": [{"name": "new task"}]}
            if method == "GET" and path.endswith("/issues/80/comments?per_page=100"):
                return 200, list(comments)
            if method == "POST" and path.endswith("/issues/80/comments"):
                item = {"id": 700 + len(comments), "body": body["body"]}
                comments.append(item)
                posts.append(item)
                return 201, item
            if method == "PATCH" and "/issues/comments/" in path:
                comments[0]["body"] = body["body"]
                patches.append(dict(body))
                return 200, comments[0]
            if "/actions/workflows/pr-rubric-review.yml/runs" in path:
                return 200, {"workflow_runs": []}
            return 404, {"message": "Not Found"}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            pr_overview._process_pr(
                "frontierwork/frontierwork",
                {"number": 80, "state": "open", "draft": True, "body": "Proposal: #72", "head": {"sha": SHA_1}},
                action="workflow_run",
                token="tok",
                hf_token="",
                api_fn=fake_api,
                base_root=base,
            )
            self.assertEqual(posts, [])
            self.assertEqual(patches, [])

            pr_overview._process_pr(
                "frontierwork/frontierwork",
                {"number": 80, "state": "open", "draft": False, "body": "Proposal: #72", "head": {"sha": SHA_1}},
                action="workflow_run",
                token="tok",
                hf_token="",
                api_fn=fake_api,
                base_root=base,
            )
            self.assertEqual(len(posts), 1)
            self.assertEqual(patches, [])

            pr_overview._process_pr(
                "frontierwork/frontierwork",
                {"number": 80, "state": "open", "draft": False, "body": "Proposal: #72", "head": {"sha": SHA_1}},
                action="workflow_run",
                token="tok",
                hf_token="",
                api_fn=fake_api,
                base_root=base,
            )
            self.assertEqual(len(posts), 1)
            self.assertEqual(patches, [])

            pr_overview._process_pr(
                "frontierwork/frontierwork",
                {"number": 80, "state": "open", "draft": False, "body": "Proposal: #72", "head": {"sha": SHA_2}},
                action="workflow_run",
                token="tok",
                hf_token="",
                api_fn=fake_api,
                base_root=base,
            )
            self.assertEqual(len(posts), 1)
            self.assertEqual(len(patches), 1)

    def test_all_workflows_forbid_pull_request_target_and_review_labels_handles_proposal_gate(self):
        wf_dir = REPO_ROOT / ".github" / "workflows"
        wf_names: set[str] = set()
        wf_texts: dict[str, str] = {}
        for path in sorted(wf_dir.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            wf_texts[path.name] = text
            self.assertNotIn("pull_request_target", text, f"{path.name} must not use pull_request_target")
            for line in text.splitlines():
                if line.startswith("name:"):
                    wf_names.add(line.split(":", 1)[1].strip().strip('"').strip("'"))
                    break

        for name, text in wf_texts.items():
            in_workflows = False
            for line in text.splitlines():
                stripped = line.strip()
                if stripped == "workflows:":
                    in_workflows = True
                    continue
                if in_workflows:
                    if stripped.startswith("- "):
                        ref = stripped[2:].strip().strip('"').strip("'")
                        self.assertIn(ref, wf_names, f"{name} references unknown workflow_run target {ref!r}")
                    elif stripped and not stripped.startswith("-"):
                        in_workflows = False

        labels = ["new task", "waiting on reviewer"]

        def fake_api(path, token, method="GET", body=None):
            if method == "GET" and path.endswith("/issues/79"):
                return 200, {"labels": [{"name": n} for n in labels]}
            if method == "DELETE" and "/issues/79/labels/" in path:
                lbl = path.rsplit("/", 1)[-1].replace("%20", " ")
                if lbl in labels:
                    labels.remove(lbl)
                return 200, {}
            if method == "POST" and path.endswith("/issues/79/labels"):
                labels.extend(body["labels"])
                return 200, {}
            if method == "GET" and path.endswith("/issues/73"):
                return 200, {"number": 73, "labels": [{"name": "task-proposal"}]}
            return 200, {}

        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"name": "Proposal Gate", "conclusion": "cancelled", "head_sha": SHA_1}},
            "tok",
            api_fn=fake_api,
            list_files_fn=lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            resolve_prs_fn=lambda r, wf, t: [{"number": 79, "state": "open", "draft": False, "body": "Proposal: #73", "head": {"sha": SHA_1}, "labels": [{"name": "waiting on reviewer"}]}],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on reviewer"])

        review_labels.process_event(
            "frontierwork/frontierwork",
            "workflow_run",
            {"workflow_run": {"name": "Proposal Gate", "conclusion": "success", "head_sha": SHA_1}},
            "tok",
            api_fn=fake_api,
            list_files_fn=lambda r, n, t: [{"filename": "tasks/demo-task/task.toml", "status": "added"}],
            resolve_prs_fn=lambda r, wf, t: [{"number": 79, "state": "open", "draft": False, "body": "Proposal: #73", "head": {"sha": SHA_1}, "labels": [{"name": "waiting on reviewer"}]}],
            existing_tasks_fn=set,
        )
        self.assertEqual(labels, ["new task", "waiting on author"])


if __name__ == "__main__":
    unittest.main()
