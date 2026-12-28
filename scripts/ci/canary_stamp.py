#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import CANARY_GUID, ensure_canary, gh_api, resolve_workflow_run_prs


def _stamp_endpoint(endpoint: str, body: str, token: str, method: str = "PATCH", field: str = "body") -> bool:
    if CANARY_GUID in (body or ""):
        return False
    code, _ = gh_api(endpoint, token, method=method, body={field: ensure_canary(body)})
    if code == 422:
        return False
    return 200 <= code < 300


def _backfill(repo: str, token: str, max_writes: int) -> int:
    writes = 0
    code, issues = gh_api(f"repos/{repo}/issues?state=all&per_page=100", token)
    if code == 200 and isinstance(issues, list):
        for issue in issues:
            if writes >= max_writes or not isinstance(issue, dict):
                break
            num = issue.get("number")
            body = str(issue.get("body") or "")
            if num and _stamp_endpoint(f"repos/{repo}/issues/{num}", body, token):
                writes += 1
    code, comments = gh_api(f"repos/{repo}/issues/comments?per_page=100", token)
    if code == 200 and isinstance(comments, list):
        for comment in comments:
            if writes >= max_writes or not isinstance(comment, dict):
                break
            cid = comment.get("id")
            body = str(comment.get("body") or "")
            if cid and _stamp_endpoint(f"repos/{repo}/issues/comments/{cid}", body, token):
                writes += 1
    print(f"Canary backfill stamped {writes} record(s).")
    return 0


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        return 0
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))

    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        max_writes = int(str(inputs.get("max_writes") or "100"))
        return _backfill(repo, token, max_writes)

    if event_name == "issues":
        issue = event.get("issue") or {}
        if issue.get("number"):
            _stamp_endpoint(f"repos/{repo}/issues/{issue['number']}", str(issue.get("body") or ""), token)
    elif event_name == "workflow_run":
        wf = event.get("workflow_run") or {}
        if str(wf.get("conclusion") or "").lower() == "cancelled":
            return 0
        for pr in resolve_workflow_run_prs(repo, wf, token):
            if pr.get("number"):
                _stamp_endpoint(f"repos/{repo}/pulls/{pr['number']}", str(pr.get("body") or ""), token)
    elif event_name == "issue_comment":
        comment = event.get("comment") or {}
        if comment.get("id"):
            _stamp_endpoint(f"repos/{repo}/issues/comments/{comment['id']}", str(comment.get("body") or ""), token)
    elif event_name == "pull_request_review_comment":
        comment = event.get("comment") or {}
        if comment.get("id"):
            _stamp_endpoint(f"repos/{repo}/pulls/comments/{comment['id']}", str(comment.get("body") or ""), token)
    elif event_name == "pull_request_review":
        review = event.get("review") or {}
        pr = event.get("pull_request") or {}
        body = str(review.get("body") or "")
        if body.strip() and review.get("id") and pr.get("number"):
            _stamp_endpoint(
                f"repos/{repo}/pulls/{pr['number']}/reviews/{review['id']}",
                body,
                token,
                method="PUT",
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
