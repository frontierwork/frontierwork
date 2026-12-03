#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import gh_api, is_maintainer, resolve_workflow_run_prs

STATE_LABELS = ("waiting on reviewer", "waiting on author", "ready")


def _set_state_label(repo: str, pr_number: int, target: str | None, token: str) -> None:
    code, issue = gh_api(f"repos/{repo}/issues/{pr_number}", token)
    current = set()
    if code == 200 and isinstance(issue, dict):
        current = {str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
    for name in STATE_LABELS:
        if name != target and name in current:
            gh_api(
                f"repos/{repo}/issues/{pr_number}/labels/{urllib.parse.quote(name, safe='')}",
                token,
                method="DELETE",
            )
    if target and target not in current:
        gh_api(f"repos/{repo}/issues/{pr_number}/labels", token, method="POST", body={"labels": [target]})


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        return 0
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))

    if event_name == "pull_request_target":
        pr = event.get("pull_request") or {}
        pr_number = int(pr.get("number") or 0)
        if pr_number <= 0:
            return 0
        if pr.get("draft"):
            _set_state_label(repo, pr_number, None, token)
            return 0
        action = str(event.get("action") or "")
        if action in ("opened", "ready_for_review", "reopened", "synchronize"):
            _set_state_label(repo, pr_number, "waiting on reviewer", token)
        return 0

    if event_name == "pull_request_review":
        pr = event.get("pull_request") or {}
        review = event.get("review") or {}
        pr_number = int(pr.get("number") or 0)
        reviewer = str((review.get("user") or {}).get("login") or "")
        state = str(review.get("state") or "").lower()
        if pr_number <= 0 or pr.get("draft") or not is_maintainer(repo, reviewer, token):
            return 0
        if state == "changes_requested":
            _set_state_label(repo, pr_number, "waiting on author", token)
        elif state == "approved":
            _set_state_label(repo, pr_number, "ready", token)
        return 0

    if event_name == "workflow_run":
        wf = event.get("workflow_run") or {}
        conclusion = str(wf.get("conclusion") or "").lower()
        for pr in resolve_workflow_run_prs(repo, wf, token):
            pr_number = int(pr.get("number") or 0)
            if pr_number <= 0:
                continue
            if pr.get("draft"):
                _set_state_label(repo, pr_number, None, token)
                continue
            if conclusion in ("failure", "timed_out"):
                _set_state_label(repo, pr_number, "waiting on author", token)
            elif conclusion == "success":
                current = {
                    str(lbl.get("name", ""))
                    for lbl in (pr.get("labels") or [])
                    if isinstance(lbl, dict)
                }
                if not (current & set(STATE_LABELS)):
                    _set_state_label(repo, pr_number, "waiting on reviewer", token)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
