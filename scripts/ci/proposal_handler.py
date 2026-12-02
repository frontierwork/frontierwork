#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (
    ensure_canary,
    gh_api,
    is_maintainer,
    parse_kv_args,
    parse_slash_command,
    scrub_secrets,
    upsert_sticky_comment,
)
import discord_notify
import rubric_review

STICKY_MARKER = "<!-- frontierwork-proposal-review -->"
DISCORD_MARKER_RE = re.compile(r"<!--\s*frontierwork-discord:msg=([^:\s>]*):thread=([^\s>]*)\s*-->")


def _find_sticky_state(repo: str, issue_number: int, token: str) -> tuple[bool, str, str]:
    code, comments = gh_api(f"repos/{repo}/issues/{issue_number}/comments?per_page=100", token)
    if code != 200 or not isinstance(comments, list):
        return False, "", ""
    for item in comments:
        if not isinstance(item, dict):
            continue
        body = str(item.get("body") or "")
        if STICKY_MARKER in body:
            match = DISCORD_MARKER_RE.search(body)
            if match:
                return True, match.group(1), match.group(2)
            return True, "", ""
    return False, "", ""


def _add_labels(repo: str, issue_number: int, labels: list[str], token: str) -> None:
    if labels:
        gh_api(f"repos/{repo}/issues/{issue_number}/labels", token, method="POST", body={"labels": labels})


def _remove_label(repo: str, issue_number: int, label: str, token: str) -> None:
    gh_api(
        f"repos/{repo}/issues/{issue_number}/labels/{urllib.parse.quote(label, safe='')}",
        token,
        method="DELETE",
    )


def _run_screen(
    repo: str,
    issue: dict,
    token: str,
    *,
    force: bool,
    provider: str = "",
    model: str = "",
    effort: str = "",
) -> int:
    issue_number = int(issue["number"])
    title = str(issue.get("title") or "")
    body = str(issue.get("body") or "")
    url = str(issue.get("html_url") or f"https://github.com/{repo}/issues/{issue_number}")
    labels = [str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)]

    exists, msg_id, thread_id = _find_sticky_state(repo, issue_number, token)
    if exists and not force:
        print(f"Sticky proposal review already exists on #{issue_number}; skipping duplicate opened trigger.")
        return 0

    run_url = ""
    if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"

    secrets_to_scrub = [
        os.environ.get("FW_PROPOSAL_API_KEY", ""),
        os.environ.get("FW_PROPOSAL_BASE_URL", ""),
        os.environ.get("OPENAI_API_KEY", ""),
        os.environ.get("OPENAI_BASE_URL", ""),
        os.environ.get("ANTHROPIC_API_KEY", ""),
        os.environ.get("ANTHROPIC_BASE_URL", ""),
        os.environ.get("GEMINI_API_KEY", ""),
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
    ]

    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "")
    track_hint = rubric_review.detect_track(f"{title}\n{body}", labels)

    try:
        result = rubric_review.review_proposal(
            title=title,
            body=body,
            labels=labels,
            provider=provider,
            model=model,
            effort=effort,
        )
        highlights = (result.get("clarifications") or [])[:3] or (result.get("engineering_risks") or [])[:3]
        fit_info = result.get("author_fit") or {}
        fit_label = rubric_review.AUTHOR_FIT_BADGES.get(fit_info.get("rating", "unknown"), "⚪ **Unknown**")
        coi_info = result.get("coi") or {}
        coi_label = rubric_review.COI_BADGES.get(coi_info.get("status", "unknown"), "⚪ **Not Provided**")
        discord_res = discord_notify.send_or_update(
            webhook,
            issue_number=issue_number,
            title=title,
            url=url,
            decision=result["decision"],
            track=result["track"],
            domain=result["domain"],
            summary=result["summary"],
            author_fit=fit_label,
            coi=coi_label,
            highlights=highlights,
            message_id=msg_id,
            thread_id=thread_id,
        )
        new_msg_id = discord_res.get("message_id") or msg_id
        new_thread_id = discord_res.get("thread_id") or thread_id
        comment_md = rubric_review.render_proposal_comment(
            result,
            discord_msg_id=new_msg_id,
            discord_thread_id=new_thread_id,
            run_url=run_url,
        )
        upsert_sticky_comment(repo, issue_number, STICKY_MARKER, scrub_secrets(comment_md, secrets_to_scrub), token)
        return 0
    except Exception as exc:
        safe_err = scrub_secrets(f"{type(exc).__name__}: {exc}", secrets_to_scrub)
        discord_res = discord_notify.send_or_update(
            webhook,
            issue_number=issue_number,
            title=title,
            url=url,
            decision="Unavailable",
            track=track_hint,
            domain="Unclassified",
            summary="Automated proposal pre-screen failed. Comment `/review` on GitHub to retry.",
            message_id=msg_id,
            thread_id=thread_id,
        )
        new_msg_id = discord_res.get("message_id") or msg_id
        new_thread_id = discord_res.get("thread_id") or thread_id
        comment_md = rubric_review.render_unavailable_comment(
            safe_err,
            discord_msg_id=new_msg_id,
            discord_thread_id=new_thread_id,
            run_url=run_url,
        )
        upsert_sticky_comment(repo, issue_number, STICKY_MARKER, comment_md, token)
        print(f"Proposal review failed cleanly: {safe_err}", file=sys.stderr)
        return 0


def _handle_approve(repo: str, issue: dict, tokens: list[str], actor: str, token: str) -> int:
    issue_number = int(issue["number"])
    title = str(issue.get("title") or "")
    body = str(issue.get("body") or "")
    url = str(issue.get("html_url") or f"https://github.com/{repo}/issues/{issue_number}")
    labels = [str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)]
    track = rubric_review.detect_track(f"{title}\n{body}", labels)
    assignee = next((t for t in tokens if t.startswith("@")), "")

    _add_labels(repo, issue_number, ["proposal:accepted"], token)
    _remove_label(repo, issue_number, "proposal:revise", token)
    _remove_label(repo, issue_number, "proposal:closed", token)

    comment_body = ensure_canary(rubric_review.render_approval_comment(track, issue_number, repo, assignee))
    gh_api(f"repos/{repo}/issues/{issue_number}/comments", token, method="POST", body={"body": comment_body})

    _, msg_id, thread_id = _find_sticky_state(repo, issue_number, token)
    discord_notify.send_or_update(
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
        issue_number=issue_number,
        title=title,
        url=url,
        decision="Approved",
        track=track,
        domain="Approved Proposal",
        summary=f"Approved by @{actor}" + (f" · paired with {assignee}" if assignee else ""),
        status_note="Labeled `proposal:accepted` on GitHub.",
        message_id=msg_id,
        thread_id=thread_id,
    )
    return 0


def _handle_decline(repo: str, issue: dict, tokens: list[str], actor: str, token: str) -> int:
    issue_number = int(issue["number"])
    title = str(issue.get("title") or "")
    body = str(issue.get("body") or "")
    url = str(issue.get("html_url") or f"https://github.com/{repo}/issues/{issue_number}")
    labels = [str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)]
    track = rubric_review.detect_track(f"{title}\n{body}", labels)
    reason = " ".join(tokens).strip()

    _add_labels(repo, issue_number, ["proposal:closed"], token)
    _remove_label(repo, issue_number, "proposal:accepted", token)
    _remove_label(repo, issue_number, "proposal:revise", token)

    comment_body = ensure_canary(rubric_review.render_decline_comment(reason))
    gh_api(f"repos/{repo}/issues/{issue_number}/comments", token, method="POST", body={"body": comment_body})
    gh_api(f"repos/{repo}/issues/{issue_number}", token, method="PATCH", body={"state": "closed"})

    _, msg_id, thread_id = _find_sticky_state(repo, issue_number, token)
    discord_notify.send_or_update(
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
        issue_number=issue_number,
        title=title,
        url=url,
        decision="Declined",
        track=track,
        domain="Closed Proposal",
        summary=reason or f"Declined by @{actor}.",
        status_note="Labeled `proposal:closed` and closed on GitHub.",
        message_id=msg_id,
        thread_id=thread_id,
    )
    return 0


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        print("Missing GH_TOKEN, GITHUB_REPOSITORY, or GITHUB_EVENT_PATH", file=sys.stderr)
        return 1
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))

    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        issue_num = int(str(inputs.get("issue_number") or "0"))
        if issue_num <= 0:
            print("Invalid issue_number input", file=sys.stderr)
            return 1
        code, issue = gh_api(f"repos/{repo}/issues/{issue_num}", token)
        if code != 200 or not isinstance(issue, dict):
            print(f"Could not fetch issue #{issue_num} (HTTP {code})", file=sys.stderr)
            return 1
        return _run_screen(
            repo,
            issue,
            token,
            force=True,
            provider=str(inputs.get("provider") or ""),
            model=str(inputs.get("model") or ""),
            effort=str(inputs.get("effort") or ""),
        )

    issue = event.get("issue") or {}
    if not issue or issue.get("pull_request"):
        return 0
    labels = {str(lbl.get("name", "")).lower() for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
    if "task-proposal" not in labels:
        return 0

    if event_name == "issues":
        return _run_screen(repo, issue, token, force=False)

    if event_name == "issue_comment":
        comment = event.get("comment") or {}
        actor = str((comment.get("user") or {}).get("login") or "")
        body = str(comment.get("body") or "")
        cmd, tokens = parse_slash_command(body, ("/review", "/approve", "/decline"))
        if not cmd:
            return 0
        if not is_maintainer(repo, actor, token):
            print(f"Ignoring {cmd} from non-maintainer @{actor}")
            return 0
        comment_id = comment.get("id")
        if comment_id:
            reaction = "rocket" if cmd == "/approve" else "eyes"
            gh_api(
                f"repos/{repo}/issues/comments/{comment_id}/reactions",
                token,
                method="POST",
                body={"content": reaction},
            )
        if cmd == "/review":
            kv, _ = parse_kv_args(tokens)
            return _run_screen(
                repo,
                issue,
                token,
                force=True,
                provider=kv.get("provider", ""),
                model=kv.get("model", ""),
                effort=kv.get("effort", ""),
            )
        if cmd == "/approve":
            return _handle_approve(repo, issue, tokens, actor, token)
        if cmd == "/decline":
            return _handle_decline(repo, issue, tokens, actor, token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
