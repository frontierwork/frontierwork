#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (
    ensure_canary,
    gh_api,
    is_maintainer,
    parse_kv_args,
    parse_slash_command,
    read_llm_config,
    upsert_sticky_comment,
)
import pr_overview
import reviewer_assign

RUBRIC_MARKER = "<!-- frontierwork-pr-rubric-review -->"
TASK_PATH_RE = pr_overview.TASK_PATH_RE
ALLOWED_AGENTS = frozenset({"codex", "claude-code", "terminus-2", "gemini-cli"})
ALLOWED_EFFORTS = frozenset({"", "low", "medium", "high", "xhigh", "max"})


def normalize_model_for_agent(agent: str, model: str) -> str:
    slug = (model or "").strip()
    if not slug:
        return slug
    if agent == "codex":
        for prefix in ("openai/", "openai-responses/", "openai_responses/"):
            if slug.startswith(prefix):
                return slug[len(prefix) :]
        return slug
    if agent == "terminus-2" and "/" not in slug:
        low = slug.lower()
        if low.startswith(("gpt-", "o1", "o3", "o4")):
            return f"openai/{slug}"
        if low.startswith("claude-"):
            return f"anthropic/{slug}"
        if low.startswith("gemini-"):
            return f"gemini/{slug}"
    return slug


def _write_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip() + "\n")


def _write_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT", "")
    lines = [f"{k}={v}" for k, v in values.items()]
    if out_path:
        with Path(out_path).open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
    else:
        print(json.dumps(values, sort_keys=True))


def _detect_single_task(
    repo: str,
    pr_number: int,
    token: str,
    *,
    api_fn=gh_api,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
) -> tuple[str, str]:
    files: list[dict] = []
    page = 1
    while page <= 10:
        code, items = api_fn(f"repos/{repo}/pulls/{pr_number}/files?per_page=100&page={page}", token)
        if code != 200 or not isinstance(items, list):
            return "", f"Could not list PR files (HTTP {code})"
        if not items:
            break
        files.extend(item for item in items if isinstance(item, dict))
        if len(items) < 100:
            break
        page += 1

    existing = existing_tasks_fn() if existing_tasks_fn is not None else None
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    if not task_ids:
        return "", "No files under `tasks/<task-id>/` or `lite/<task-id>/` modified in this PR."
    roots = pr_overview.task_roots_in_files(files)
    if pr_kind == "new task":
        new_ids, _, disallowed = pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
        if len(new_ids) != 1:
            joined = ", ".join(f"{roots.get(t, 'tasks')}/{t}" for t in new_ids)
            return "", f"PR adds multiple new tasks ({joined}); split into one task per PR."
        if disallowed:
            bad_desc = "; ".join(
                f"{roots.get(tid, 'tasks')}/{tid} ({', '.join(paths[:4])})"
                for tid, paths in sorted(disallowed.items())
            )
            return "", f"PR modifies non-readmission files on existing sibling tasks ({bad_desc}); split into one task per PR."
        tid = new_ids[0]
        return f"{roots.get(tid, 'tasks')}/{tid}", ""
    if len(task_ids) > 1:
        joined = ", ".join(f"{roots.get(t, 'tasks')}/{t}" for t in task_ids)
        return "", f"PR modifies multiple tasks ({joined}); split into one task per PR."
    tid = task_ids[0]
    return f"{roots.get(tid, 'tasks')}/{tid}", ""


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    cfg = read_llm_config(REPO_ROOT / ".github" / "llm-config.yml").get("pr_review", {})

    agent = (os.environ.get("FW_PR_REVIEW_AGENT") or cfg.get("agent") or "codex").strip()
    model = (os.environ.get("FW_PR_REVIEW_MODEL") or cfg.get("model") or "gpt-6.3-astra").strip()
    effort = (os.environ.get("FW_PR_REVIEW_EFFORT") or cfg.get("reasoning_effort") or "medium").strip()
    harbor_version = (cfg.get("harbor_version") or "0.28.0").strip()

    if not token or not repo or not event_path:
        _write_output({"should_run": "false"})
        return 0
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))

    pr_number = 0
    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        pr_number = int(str(inputs.get("pr_number") or "0"))
        if inputs.get("agent"):
            agent = str(inputs["agent"]).strip()
        if inputs.get("model"):
            model = str(inputs["model"]).strip()
        if inputs.get("effort"):
            effort = str(inputs["effort"]).strip()
    elif event_name == "issue_comment":
        issue = event.get("issue") or {}
        comment = event.get("comment") or {}
        if not issue.get("pull_request"):
            _write_output({"should_run": "false"})
            return 0
        cmd, tokens = parse_slash_command(str(comment.get("body") or ""), ("/review", "/assign", "/unassign"))
        if not cmd:
            _write_output({"should_run": "false"})
            return 0
        actor = str((comment.get("user") or {}).get("login") or "")
        if not is_maintainer(repo, actor, token):
            print(f"Ignoring {cmd} from non-maintainer @{actor}")
            _write_output({"should_run": "false"})
            return 0
        pr_number = int(issue.get("number") or 0)
        if comment.get("id"):
            reaction = "+1" if cmd in ("/assign", "/unassign") else "eyes"
            gh_api(
                f"repos/{repo}/issues/comments/{comment['id']}/reactions",
                token,
                method="POST",
                body={"content": reaction},
            )
        if cmd in ("/assign", "/unassign"):
            author_login = str((issue.get("user") or {}).get("login") or "")
            slot, targets = reviewer_assign.parse_assign_args(tokens)
            if cmd == "/assign":
                pool_missing = False
                if not targets:
                    exclude = {author_login} | set(reviewer_assign.get_current_assignees(repo, pr_number, token))
                    picked = reviewer_assign.pick_from_pool(
                        repo,
                        slot=slot or "domain",
                        domain_hint=str(issue.get("title") or ""),
                        exclude=exclude,
                        token=token,
                    )
                    if picked:
                        targets = [picked]
                    else:
                        pool_missing = True
                result = (
                    reviewer_assign.assign_reviewers(
                        repo,
                        pr_number,
                        targets,
                        is_pr=True,
                        author_login=author_login,
                        slot=slot,
                        token=token,
                    )
                    if targets
                    else {"assigned": [], "rejected": [], "skipped_self": [], "current_assignees": [], "slot": slot}
                )
                reply = ensure_canary(
                    reviewer_assign.render_assign_comment(result, is_pr=True, actor=actor, pool_missing=pool_missing)
                )
            else:
                result = reviewer_assign.unassign_reviewers(repo, pr_number, targets, is_pr=True, token=token)
                reply = ensure_canary(reviewer_assign.render_unassign_comment(result, actor=actor))
            gh_api(f"repos/{repo}/issues/{pr_number}/comments", token, method="POST", body={"body": reply})
            _write_output({"should_run": "false"})
            return 0
        kv, _ = parse_kv_args(tokens)
        if kv.get("agent"):
            agent = kv["agent"]
        if kv.get("model"):
            model = kv["model"]
        if kv.get("effort"):
            effort = kv["effort"]
    else:
        _write_output({"should_run": "false"})
        return 0

    if pr_number <= 0:
        _write_output({"should_run": "false"})
        return 0
    if agent not in ALLOWED_AGENTS:
        agent = "codex"
    if effort not in ALLOWED_EFFORTS:
        effort = "medium"
    model = normalize_model_for_agent(agent, model)

    code, pr = gh_api(f"repos/{repo}/pulls/{pr_number}", token)
    if code != 200 or not isinstance(pr, dict):
        _write_output({"should_run": "false"})
        return 0
    head_sha = str((pr.get("head") or {}).get("sha") or "")

    task_path, skip_reason = _detect_single_task(repo, pr_number, token)
    if not task_path:
        upsert_sticky_comment(
            repo,
            pr_number,
            RUBRIC_MARKER,
            f"{RUBRIC_MARKER}\n### FrontierWork Task Implementation Review\n\n⚪ Skipped: {skip_reason}\n",
            token,
        )
        _write_output({"should_run": "false"})
        return 0

    run_url = ""
    if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    summary_lines = [
        f"### FrontierWork Task Implementation Review — `{task_path}` ⏳",
        "",
        f"Running Harbor rubric check on PR #{pr_number} (`agent={agent}`, `model={model}`, `effort={effort or 'default'}`) at `{head_sha[:7]}`...",
    ]
    if run_url:
        summary_lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    _write_summary(summary_lines)

    _write_output({
        "should_run": "true",
        "pr_number": str(pr_number),
        "head_sha": head_sha,
        "head_short": head_sha[:7],
        "task_path": task_path,
        "agent": agent,
        "model": model,
        "effort": effort,
        "harbor_version": harbor_version,
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
