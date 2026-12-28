#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import gh_api, publish_check_run, resolve_workflow_run_prs
import pr_overview


def _write_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip() + "\n")


def _list_pr_files_strict(repo: str, pr_number: int, token: str, *, api_fn=None) -> tuple[bool, list[dict], str]:
    call = api_fn or gh_api
    found: list[dict] = []
    page = 1
    while page <= 10:
        code, items = call(f"repos/{repo}/pulls/{pr_number}/files?per_page=100&page={page}", token)
        if code != 200 or not isinstance(items, list):
            return False, [], f"Could not list PR #{pr_number} files (GitHub API HTTP {code})"
        if not items:
            break
        found.extend(x for x in items if isinstance(x, dict))
        if len(items) < 100:
            break
        page += 1
    return True, found, ""


def _evaluate_proposal_link_strict(
    repo: str,
    pr_body: str,
    pr_kind: str,
    token: str,
    *,
    api_fn=None,
) -> tuple[bool, str, str]:
    call = api_fn or gh_api
    if pr_kind != "new task":
        ok, msg = pr_overview.evaluate_proposal_link(repo, pr_body, pr_kind, token, api_fn=call)
        return ok, msg, "ok"
    nums = pr_overview.extract_proposal_issue_numbers(pr_body, repo=repo)
    if not nums:
        return False, "❌ Blocked: missing `Proposal: #<issue>` reference in PR description", "missing"
    approved: list[int] = []
    for num in nums[:8]:
        code, issue = call(f"repos/{repo}/issues/{num}", token)
        if code in (401, 403) or code >= 500 or code == 0:
            return False, f"❌ Error: GitHub Issues API returned HTTP {code} for proposal `#{num}`", "api_error"
        if code != 200 or not isinstance(issue, dict) or issue.get("pull_request"):
            return (
                False,
                f"❌ Blocked: declared proposal `#{num}` is not an approved `task-proposal` (`proposal:accepted`)",
                "invalid",
            )
        labels = {str(lbl.get("name", "")).lower() for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
        if "proposal:closed" in labels:
            return False, f"❌ Blocked: linked proposal `#{num}` is closed (`proposal:closed`)", "closed"
        if "proposal:accepted" not in labels:
            if "task-proposal" in labels:
                return False, f"❌ Blocked: linked proposal `#{num}` is not labeled `proposal:accepted` yet", "pending_approval"
            return (
                False,
                f"❌ Blocked: declared issue `#{num}` is not an approved `task-proposal` (`proposal:accepted`)",
                "invalid",
            )
        approved.append(num)
    return True, f"✅ Approved proposal `#{approved[0]}` (`proposal:accepted`)", "ok"


def run_gate(
    *,
    repo: str,
    pr_number: int,
    pr_body: str,
    token: str,
    base_root: Path = REPO_ROOT,
) -> tuple[bool, str, str, list[str]]:
    files = pr_overview._list_pr_files(repo, pr_number, token)
    existing = pr_overview.existing_tasks_on_base(base_root)
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    roots = pr_overview.task_roots_in_files(files)
    ok, status_msg = pr_overview.evaluate_proposal_link(repo, pr_body, pr_kind, token)
    return ok, pr_kind, status_msg, [f"{roots.get(t, 'tasks')}/{t}" for t in task_ids]


def evaluate_pr_proposal_gate(
    *,
    repo: str,
    pr: dict,
    token: str,
    base_root: Path = REPO_ROOT,
    api_fn=None,
) -> dict:
    call = api_fn or gh_api
    pr_number = int(pr.get("number") or 0)
    pr_body = str(pr.get("body") or "")
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    is_draft = bool(pr.get("draft"))

    files_ok, files, files_err = _list_pr_files_strict(repo, pr_number, token, api_fn=call)
    if not files_ok:
        return {
            "ok": False,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "is_draft": is_draft,
            "pr_kind": "unknown",
            "task_paths": [],
            "status_msg": f"❌ Error: {files_err}",
            "reason": "api_error",
            "conclusion": "failure",
            "should_fail_workflow": True,
            "title": "Proposal gate error",
        }

    existing = pr_overview.existing_tasks_on_base(base_root)
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    roots = pr_overview.task_roots_in_files(files)
    task_paths = [f"{roots.get(t, 'tasks')}/{t}" for t in task_ids]
    ok, status_msg, reason = _evaluate_proposal_link_strict(repo, pr_body, pr_kind, token, api_fn=call)

    if ok:
        conclusion = "success"
        should_fail_workflow = False
        title = f"Proposal gate passed ({pr_kind})"
    elif reason == "api_error":
        conclusion = "failure"
        should_fail_workflow = True
        title = "Proposal gate API error"
    elif is_draft:
        conclusion = "action_required"
        should_fail_workflow = False
        title = "Proposal gate waiting (draft PR)"
    elif reason == "pending_approval":
        conclusion = "action_required"
        should_fail_workflow = False
        title = "Proposal awaiting approval (proposal:accepted)"
    else:
        conclusion = "failure"
        should_fail_workflow = False
        title = "Proposal gate blocked"

    return {
        "ok": ok,
        "pr_number": pr_number,
        "head_sha": head_sha,
        "is_draft": is_draft,
        "pr_kind": pr_kind,
        "task_paths": task_paths,
        "status_msg": status_msg,
        "reason": reason,
        "conclusion": conclusion,
        "should_fail_workflow": should_fail_workflow,
        "title": title,
    }


def render_summary(res: dict, *, run_url: str = "") -> list[str]:
    task_paths = res.get("task_paths") or []
    tasks_note = ", ".join(f"`{p}`" for p in task_paths) if task_paths else "none"
    lines = [
        "### Proposal Gate",
        "",
        f"- **PR Kind**: `{res.get('pr_kind') or 'unknown'}`",
        f"- **Draft**: `{'true' if res.get('is_draft') else 'false'}`",
        f"- **Affected Tasks**: {tasks_note}",
        f"- **Result**: {res.get('status_msg') or ''}",
        f"- **Check Conclusion**: `{res.get('conclusion') or 'failure'}`",
    ]
    if not res.get("ok"):
        lines.extend([
            "",
            "New task PRs require an approved Proposal Issue labeled `proposal:accepted` before merge. "
            "Submit a proposal via the intake form, obtain `/approve`, and reference `Proposal: #<issue>` in this PR description.",
        ])
    if run_url:
        lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    return lines


def publish_proposal_gate(
    *,
    repo: str,
    pr: dict,
    token: str,
    base_root: Path = REPO_ROOT,
    run_url: str = "",
    api_fn=None,
    sleep_fn=time.sleep,
) -> dict:
    call = api_fn or gh_api
    res = evaluate_pr_proposal_gate(repo=repo, pr=pr, token=token, base_root=base_root, api_fn=call)
    summary_lines = render_summary(res, run_url=run_url)
    res["summary_lines"] = summary_lines
    head_sha = res["head_sha"]
    if not head_sha:
        res["publish_ok"] = False
        res["should_fail_workflow"] = True
        res["publish_error"] = "Missing head_sha on pull request"
        return res
    pub_ok, pub_code, _ = publish_check_run(
        repo,
        name="proposal-gate",
        head_sha=head_sha,
        conclusion=res["conclusion"],
        title=res["title"],
        summary="\n".join(summary_lines),
        token=token,
        api_fn=call,
        sleep_fn=sleep_fn,
    )
    res["publish_ok"] = pub_ok
    res["publish_code"] = pub_code
    if not pub_ok:
        res["should_fail_workflow"] = True
        res["publish_error"] = f"Failed to publish proposal-gate check run (HTTP {pub_code})"
    return res


def _resolve_target_prs(repo: str, event_name: str, event: dict, token: str, *, api_fn=None) -> list[dict]:
    call = api_fn or gh_api
    if event_name == "workflow_run":
        wf = event.get("workflow_run") or {}
        if str(wf.get("conclusion") or "").lower() == "cancelled":
            return []
        return resolve_workflow_run_prs(repo, wf, token, api_fn=call)
    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        try:
            pr_number = int(str(inputs.get("pr_number") or "0").strip())
        except ValueError:
            return []
        if pr_number <= 0:
            return []
        code, pr = call(f"repos/{repo}/pulls/{pr_number}", token)
        return [pr] if code == 200 and isinstance(pr, dict) else []
    pr = event.get("pull_request") or {}
    return [pr] if isinstance(pr, dict) and pr.get("number") else []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="proposal_gate.py")
    parser.add_argument("--publish-check", action="store_true")
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        print("Missing GH_TOKEN, GITHUB_REPOSITORY, or GITHUB_EVENT_PATH", file=sys.stderr)
        return 1
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))

    run_url = ""
    if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"

    if args.publish_check:
        prs = _resolve_target_prs(repo, event_name, event, token)
        if not prs:
            print(f"No open target PRs resolved for event={event_name}.")
            return 0
        any_fail = False
        for pr in prs:
            res = publish_proposal_gate(repo=repo, pr=pr, token=token, run_url=run_url)
            _write_summary(res["summary_lines"])
            tag = res["conclusion"].upper()
            print(f"{tag} [PR #{res['pr_number']} {res['pr_kind']}]: {res['status_msg']}")
            if res.get("publish_error"):
                print(res["publish_error"], file=sys.stderr)
            if res["should_fail_workflow"]:
                any_fail = True
        return 1 if any_fail else 0

    pr = event.get("pull_request") or {}
    if not pr:
        return 0
    pr_number = int(pr["number"])
    pr_body = str(pr.get("body") or "")

    ok, pr_kind, status_msg, task_paths = run_gate(
        repo=repo,
        pr_number=pr_number,
        pr_body=pr_body,
        token=token,
    )
    tasks_note = ", ".join(f"`{p}`" for p in task_paths) if task_paths else "none"
    summary_lines = [
        "### Proposal Gate",
        "",
        f"- **PR Kind**: `{pr_kind}`",
        f"- **Affected Tasks**: {tasks_note}",
        f"- **Result**: {status_msg}",
    ]
    if not ok:
        summary_lines.extend([
            "",
            "New task PRs require an approved Proposal Issue labeled `proposal:accepted` before merge. "
            "Submit a proposal via the intake form, obtain `/approve`, and reference `Proposal: #<issue>` in this PR description.",
        ])
    _write_summary(summary_lines)

    if ok:
        print(f"PASS [{pr_kind}]: {status_msg}")
        return 0
    print(f"FAIL [{pr_kind}]: {status_msg}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
