#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pr_overview


def _write_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip() + "\n")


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
    task_ids, pr_kind, labels = pr_overview.classify_pr(files, existing_tasks=existing)
    roots = pr_overview.task_roots_in_files(files)
    ok, status_msg = pr_overview.evaluate_proposal_link(repo, pr_body, pr_kind, token)
    return ok, pr_kind, status_msg, [f"{roots.get(t, 'tasks')}/{t}" for t in task_ids]


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        print("Missing GH_TOKEN, GITHUB_REPOSITORY, or GITHUB_EVENT_PATH", file=sys.stderr)
        return 1
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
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
