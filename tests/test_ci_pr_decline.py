from __future__ import annotations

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


discord_notify = _load_ci("discord_notify")
pr_decline = _load_ci("pr_decline")
rubric_review = _load_ci("rubric_review")

HEAD_SHA = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


class _FakeResp:
    def __init__(self, payload: dict | list | str, status: int = 200):
        if isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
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


def _make_decline_harness(
    *,
    pr_state: str = "open",
    pr_merged: bool = False,
    pr_labels: list[str] | None = None,
    pr_body: str = "",
    pr_files: list[dict] | None = None,
    existing_tasks: set[str] | None = None,
    proposal_state: str = "open",
    proposal_labels: list[str] | None = None,
    proposal_comments: list[dict] | None = None,
    hf_pr_status: str = "open",
    hf_compare_paths: list[str] | None = None,
    hf_is_pr: bool = True,
):
    state = {
        "pr_state": pr_state,
        "pr_labels": list(pr_labels if pr_labels is not None else ["new task", "waiting on provider"]),
        "pr_comments": [],
        "proposal_state": proposal_state,
        "proposal_state_reason": "",
        "proposal_labels": list(
            proposal_labels if proposal_labels is not None else ["task-proposal", "track-a", "proposal:accepted"]
        ),
        "proposal_comments": list(proposal_comments or []),
        "hf_comments": [],
        "hf_status_updates": [],
        "discord_posts": [],
        "discord_updates": [],
        "reactions": [],
    }
    body_text = pr_body or (
        "- Proposal issue: `#35`\n"
        "- Task id: `demo-task`\n"
        "- Paired HF Pull Request on `frontierwork/frontierwork-data`: `refs/pr/20`\n"
    )
    files_list = pr_files if pr_files is not None else [
        {"filename": "tasks/demo-task/task.toml", "status": "added"},
        {"filename": "tasks/demo-task/data.json", "status": "added"},
    ]
    existing_set = set(existing_tasks or set())

    def fake_api(path, token, method="GET", body=None):
        if method == "GET" and path == "repos/org/repo/pulls/40":
            return 200, {
                "number": 40,
                "title": "feat(tasks): add demo-task (#35)",
                "body": body_text,
                "html_url": "https://github.com/org/repo/pull/40",
                "state": state["pr_state"],
                "merged": pr_merged,
                "user": {"login": "contrib1"},
                "head": {"sha": HEAD_SHA},
                "base": {"ref": "main"},
            }
        if method == "GET" and path.startswith("repos/org/repo/pulls/40/files"):
            return 200, list(files_list)
        if method == "PATCH" and path == "repos/org/repo/pulls/40":
            if isinstance(body, dict) and "state" in body:
                state["pr_state"] = body["state"]
            return 200, {"state": state["pr_state"]}
        if method == "GET" and path == "repos/org/repo/issues/40":
            return 200, {"number": 40, "labels": [{"name": n} for n in state["pr_labels"]]}
        if method == "DELETE" and path.startswith("repos/org/repo/issues/40/labels/"):
            lbl = path.rsplit("/", 1)[-1].replace("%20", " ")
            if lbl in state["pr_labels"]:
                state["pr_labels"].remove(lbl)
            return 200, {}
        if method == "POST" and path == "repos/org/repo/issues/40/comments":
            state["pr_comments"].append(str((body or {}).get("body") or ""))
            return 201, {"id": len(state["pr_comments"])}
        if method == "GET" and path == "repos/org/repo/issues/35":
            return 200, {
                "number": 35,
                "title": "[Proposal] Demo task",
                "body": "- **Domain:** Systems\n- **Proposer GitHub:** @contrib1\n",
                "html_url": "https://github.com/org/repo/issues/35",
                "state": state["proposal_state"],
                "labels": [{"name": n} for n in state["proposal_labels"]],
                "assignees": [{"login": "rev1"}],
            }
        if method == "GET" and path.startswith("repos/org/repo/issues/35/comments"):
            return 200, list(state["proposal_comments"])
        if method == "POST" and path == "repos/org/repo/issues/35/labels":
            for lbl in (body or {}).get("labels") or []:
                if lbl not in state["proposal_labels"]:
                    state["proposal_labels"].append(lbl)
            return 200, {}
        if method == "DELETE" and path.startswith("repos/org/repo/issues/35/labels/"):
            lbl = path.rsplit("/", 1)[-1].replace("%3A", ":").replace("%20", " ")
            if lbl in state["proposal_labels"]:
                state["proposal_labels"].remove(lbl)
            return 200, {}
        if method == "PATCH" and path == "repos/org/repo/issues/35":
            if isinstance(body, dict):
                if "state" in body:
                    state["proposal_state"] = body["state"]
                if "state_reason" in body:
                    state["proposal_state_reason"] = body["state_reason"]
            return 200, {"state": state["proposal_state"]}
        if method == "POST" and path == "repos/org/repo/issues/35/comments":
            entry = {"body": str((body or {}).get("body") or "")}
            state["proposal_comments"].append(entry)
            return 201, {"id": len(state["proposal_comments"])}
        if method == "POST" and "/reactions" in path:
            state["reactions"].append((path, (body or {}).get("content")))
            return 201, {}
        return 404, {"message": f"unhandled {method} {path}"}

    cmp_paths = hf_compare_paths if hf_compare_paths is not None else [
        "demo-task/runtime.tar.zst",
        "demo-task/manifest.json",
    ]

    def fake_hf_opener(req, timeout=30):
        url = req.full_url
        method = req.get_method()
        if method == "GET" and url.endswith("/discussions/20"):
            return _FakeResp({
                "num": 20,
                "isPullRequest": hf_is_pr,
                "status": hf_pr_status,
                "events": [{"type": "commit", "data": {"oid": "head20", "parents": ["base20"]}}],
            })
        if method == "GET" and "/compare/base20..head20?raw=true" in url:
            lines = "\n".join(f":100644 100644 a b M\t{p}" for p in cmp_paths)
            return _FakeResp(lines)
        if method == "POST" and url.endswith("/discussions/20/comment"):
            payload = json.loads(req.data.decode("utf-8"))
            state["hf_comments"].append(payload.get("comment", ""))
            return _FakeResp({"ok": True}, status=201)
        if method == "POST" and url.endswith("/discussions/20/status"):
            payload = json.loads(req.data.decode("utf-8"))
            state["hf_status_updates"].append(payload.get("status", ""))
            return _FakeResp({"status": payload.get("status", "")}, status=200)
        raise _http_err(url, 404, {"message": f"unexpected {method} {url}"})

    def fake_discord_post(webhook, *, thread_id, embed, opener=None):
        state["discord_posts"].append((webhook, thread_id, embed))
        return {"message_id": "d-msg", "thread_id": thread_id}

    def fake_discord_update(webhook, **kwargs):
        state["discord_updates"].append((webhook, kwargs))
        return {"message_id": kwargs.get("message_id", ""), "thread_id": kwargs.get("thread_id", "")}

    return {
        "state": state,
        "api": fake_api,
        "hf_opener": fake_hf_opener,
        "list_files": lambda r, n, t: files_list,
        "existing_tasks": lambda: existing_set,
        "discord_post": fake_discord_post,
        "discord_update": fake_discord_update,
    }


class PrDeclineCommandAndGateTest(unittest.TestCase):
    def test_parse_decline_command_handles_quotes_backticks_and_flags(self):
        ignored = "> /decline quoted\n```\n/decline fenced\n```\nRun `/decline` carefully.\n`/decline`\n"
        self.assertEqual(pr_decline.parse_decline_command(ignored), (False, False, "", ""))

        self.assertEqual(pr_decline.parse_decline_command("/decline"), (True, False, "", ""))
        self.assertEqual(
            pr_decline.parse_decline_command("Thanks!\n/decline `gpt-6.3-astra` solved 5/5 cleanly.\n"),
            (True, False, "`gpt-6.3-astra` solved 5/5 cleanly.", ""),
        )
        self.assertEqual(
            pr_decline.parse_decline_command("/decline --keep-proposal Please reopen from clean branch"),
            (True, True, "Please reopen from clean branch", ""),
        )
        self.assertEqual(
            pr_decline.parse_decline_command("/decline -- --keep-proposal literal note"),
            (True, False, "--keep-proposal literal note", ""),
        )
        matched, _, _, err = pr_decline.parse_decline_command("/decline --force bad")
        self.assertTrue(matched)
        self.assertIn("Unsupported flag", err)
        matched2, _, _, err2 = pr_decline.parse_decline_command("/decline --keep-proposal --keep-proposal dup")
        self.assertTrue(matched2)
        self.assertIn("Duplicate", err2)

    def test_gate_authorizes_maintain_and_rejects_write_or_bad_flags(self):
        outputs: list[dict[str, str]] = []
        comments: list[str] = []
        reactions: list[str] = []

        def fake_api(path, token, method="GET", body=None):
            if "/reactions" in path:
                reactions.append(str((body or {}).get("content") or ""))
                return 201, {}
            if "/comments" in path:
                comments.append(str((body or {}).get("body") or ""))
                return 201, {}
            return 200, {}

        event = {
            "issue": {"number": 40, "pull_request": {"url": "https://api.github.com/repos/org/repo/pulls/40"}},
            "comment": {"id": 99, "user": {"login": "reviewer1"}, "body": "/decline Too easy"},
        }
        rc = pr_decline.run_gate(
            "org/repo",
            "issue_comment",
            event,
            "tok",
            api_fn=fake_api,
            is_land_maintainer_fn=lambda r, u, t: u == "maint1",
            write_output_fn=outputs.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(outputs[-1], {"should_run": "false"})
        self.assertEqual(reactions[-1], "-1")
        self.assertIn("not authorized", comments[-1])

        event["comment"]["user"]["login"] = "maint1"
        event["comment"]["body"] = "/decline --keep-proposal Reopen cleanly"
        rc2 = pr_decline.run_gate(
            "org/repo",
            "issue_comment",
            event,
            "tok",
            api_fn=fake_api,
            is_land_maintainer_fn=lambda r, u, t: u == "maint1",
            write_output_fn=outputs.append,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(
            outputs[-1],
            {
                "should_run": "true",
                "pr_number": "40",
                "keep_proposal": "true",
                "reason": "Reopen cleanly",
                "actor": "maint1",
            },
        )
        self.assertEqual(reactions[-1], "eyes")

        wd_rc = pr_decline.run_gate(
            "org/repo",
            "workflow_dispatch",
            {"inputs": {"pr_number": "40", "reason": "Below Frontier", "keep_proposal": "false"}},
            "tok",
            github_actor="maint1",
            api_fn=fake_api,
            is_land_maintainer_fn=lambda r, u, t: u == "maint1",
            write_output_fn=outputs.append,
        )
        self.assertEqual(wd_rc, 0)
        self.assertEqual(outputs[-1]["should_run"], "true")
        self.assertEqual(outputs[-1]["keep_proposal"], "false")
        self.assertEqual(outputs[-1]["reason"], "Below Frontier")


class PrDeclineExecutionTest(unittest.TestCase):
    def test_full_new_task_decline_closes_pr_proposal_hf_and_updates_discord(self):
        encoded_state = rubric_review.encode_discord_state({
            "decision": "Approved",
            "track": "track-a",
            "domain": "Building Services",
            "frontier_potential": "🟢 **Core Candidate**",
        })
        sticky_comment = {
            "body": (
                "<!-- frontierwork-proposal-review -->\n"
                "<!-- frontierwork-discord:msg=111222:thread=333444 -->\n"
                f"<!-- frontierwork-discord-state:{encoded_state} -->\n"
            )
        }
        h = _make_decline_harness(proposal_comments=[sticky_comment])
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "gh-secret-123456",
            reason="Solved 5/5 cleanly in black-box eval.",
            hf_write_token="hf-secret-987654",
            discord_webhook="https://discord.example/api/webhooks/123456/secret",
            run_url="https://github.com/org/repo/actions/runs/777",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
            list_files_fn=h["list_files"],
            existing_tasks_fn=h["existing_tasks"],
            discord_post_fn=h["discord_post"],
            discord_update_fn=h["discord_update"],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["pr_state"], "closed")
        self.assertEqual(h["state"]["pr_labels"], ["new task"])
        self.assertEqual(h["state"]["proposal_state"], "closed")
        self.assertEqual(h["state"]["proposal_state_reason"], "not_planned")
        self.assertIn("proposal:closed", h["state"]["proposal_labels"])
        self.assertNotIn("proposal:accepted", h["state"]["proposal_labels"])
        self.assertEqual(h["state"]["hf_status_updates"], ["closed"])
        self.assertEqual(len(h["state"]["hf_comments"]), 1)
        self.assertIn("GitHub PR #40", h["state"]["hf_comments"][0])
        self.assertEqual(len(h["state"]["pr_comments"]), 1)
        pr_summary = h["state"]["pr_comments"][0]
        self.assertIn(f"frontierwork-pr-declined:sha={HEAD_SHA}:by=maint1", pr_summary)
        self.assertIn("Closed linked Proposal Issue #35", pr_summary)
        self.assertIn("Closed paired HF PR `refs/pr/20`", pr_summary)
        self.assertNotIn("gh-secret-123456", pr_summary)
        self.assertNotIn("hf-secret-987654", pr_summary)
        self.assertEqual(len(h["state"]["discord_updates"]), 1)
        self.assertEqual(h["state"]["discord_updates"][0][1]["decision"], "Declined")
        self.assertEqual(h["state"]["discord_updates"][0][1]["message_id"], "111222")
        self.assertEqual(len(h["state"]["discord_posts"]), 1)
        self.assertEqual(h["state"]["discord_posts"][0][1], "333444")
        self.assertIn("PR Declined", h["state"]["discord_posts"][0][2]["title"])

    def test_keep_proposal_closes_only_pr_and_preserves_issue_and_hf(self):
        h = _make_decline_harness()
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "tok",
            reason="Reopen on a clean branch.",
            keep_proposal=True,
            hf_write_token="hf-tok",
            discord_webhook="",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
            list_files_fn=h["list_files"],
            existing_tasks_fn=h["existing_tasks"],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["pr_state"], "closed")
        self.assertEqual(h["state"]["proposal_state"], "open")
        self.assertIn("proposal:accepted", h["state"]["proposal_labels"])
        self.assertEqual(h["state"]["hf_status_updates"], [])
        self.assertIn("Kept linked Proposal Issue #35 open", h["state"]["pr_comments"][0])

    def test_refuses_merged_pr_without_closing_proposal_or_hf(self):
        h = _make_decline_harness(pr_state="closed", pr_merged=True)
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "tok",
            hf_write_token="hf-tok",
            discord_webhook="",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
            list_files_fn=h["list_files"],
            existing_tasks_fn=h["existing_tasks"],
        )
        self.assertEqual(rc, 1)
        self.assertEqual(h["state"]["proposal_state"], "open")
        self.assertEqual(h["state"]["hf_status_updates"], [])
        self.assertIn("already merged", h["state"]["pr_comments"][0])

    def test_cross_task_hf_pr_is_skipped_by_path_guard(self):
        h = _make_decline_harness(hf_compare_paths=["other-task/runtime.tar.zst"])
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "tok",
            hf_write_token="hf-tok",
            discord_webhook="",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
            list_files_fn=h["list_files"],
            existing_tasks_fn=h["existing_tasks"],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["pr_state"], "closed")
        self.assertEqual(h["state"]["proposal_state"], "closed")
        self.assertEqual(h["state"]["hf_status_updates"], [])
        self.assertIn("do not stay exclusively under `demo-task/`", h["state"]["pr_comments"][0])

    def test_idempotent_on_already_closed_pr_and_proposal_and_hf(self):
        h = _make_decline_harness(
            pr_state="closed",
            pr_merged=False,
            pr_labels=["new task"],
            proposal_state="closed",
            proposal_labels=["task-proposal", "track-a", "proposal:closed"],
            hf_pr_status="closed",
        )
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "tok",
            hf_write_token="hf-tok",
            discord_webhook="",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
            list_files_fn=h["list_files"],
            existing_tasks_fn=h["existing_tasks"],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["hf_status_updates"], [])
        self.assertEqual(len(h["state"]["proposal_comments"]), 0)
        summary = h["state"]["pr_comments"][0]
        self.assertIn("already closed (not merged)", summary)
        self.assertIn("already closed (`proposal:closed`)", summary)
        self.assertIn("already closed", summary)

    def test_non_new_task_pr_does_not_close_linked_proposal_or_hf(self):
        h = _make_decline_harness(
            pr_files=[{"filename": "tasks/demo-task/tests/checks.py", "status": "modified"}],
            existing_tasks={"demo-task"},
            pr_labels=["task fix", "waiting on reviewer"],
        )
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "tok",
            hf_write_token="hf-tok",
            discord_webhook="",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
            list_files_fn=h["list_files"],
            existing_tasks_fn=h["existing_tasks"],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["pr_state"], "closed")
        self.assertEqual(h["state"]["pr_labels"], ["task fix"])
        self.assertEqual(h["state"]["proposal_state"], "open")
        self.assertEqual(h["state"]["hf_status_updates"], [])

    def test_default_list_files_and_existing_tasks_hooks_work_without_mocks(self):
        h = _make_decline_harness()
        rc = pr_decline.execute_decline(
            "org/repo",
            40,
            "maint1",
            "tok",
            reason="Default hook integration check.",
            hf_write_token="hf-tok",
            discord_webhook="",
            api_fn=h["api"],
            hf_opener=h["hf_opener"],
            is_land_maintainer_fn=lambda r, u, t: True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(h["state"]["pr_state"], "closed")
        self.assertEqual(h["state"]["proposal_state"], "closed")
        self.assertEqual(h["state"]["hf_status_updates"], ["closed"])

    def test_pr_decline_workflow_enforces_two_job_production_land_boundary(self):
        wf_text = (REPO_ROOT / ".github" / "workflows" / "pr-decline.yml").read_text(encoding="utf-8")
        self.assertIn("environment: production-land", wf_text)
        self.assertIn("scripts/ci/pr_decline.py --mode gate", wf_text)
        self.assertIn("scripts/ci/pr_decline.py --mode decline", wf_text)
        self.assertIn("HF_WRITE_TOKEN", wf_text)
        self.assertNotIn("pull_request_target", wf_text)


if __name__ == "__main__":
    unittest.main()
