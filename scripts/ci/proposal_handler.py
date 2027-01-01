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
    evaluate_pr_reviews,
    evaluate_required_checks,
    extract_proposer_handle,
    gh_api,
    is_maintainer,
    list_open_pulls,
    parse_kv_args,
    parse_slash_command,
    scrub_secrets,
    set_pr_state_label,
    upsert_sticky_comment,
)
import discord_notify
import gdrive_intake
import pr_overview
import proposal_gate
import reviewer_assign
import rubric_review

STICKY_MARKER = "<!-- frontierwork-proposal-review -->"
DISCORD_MARKER_RE = re.compile(r"<!--\s*frontierwork-discord:msg=([^:\s>]*):thread=([^\s>]*)\s*-->")
DISCORD_STATE_RE = re.compile(r"<!--\s*frontierwork-discord-state:([A-Za-z0-9_=-]+)\s*-->")


def _find_sticky_state(repo: str, issue_number: int, token: str) -> tuple[bool, str, str, dict]:
    code, comments = gh_api(f"repos/{repo}/issues/{issue_number}/comments?per_page=100", token)
    if code != 200 or not isinstance(comments, list):
        return False, "", "", {}
    for item in comments:
        if not isinstance(item, dict):
            continue
        body = str(item.get("body") or "")
        if STICKY_MARKER in body:
            match = DISCORD_MARKER_RE.search(body)
            state_match = DISCORD_STATE_RE.search(body)
            saved_state = rubric_review.decode_discord_state(state_match.group(1)) if state_match else {}
            if match:
                return True, match.group(1), match.group(2), saved_state
            return True, "", "", saved_state
    return False, "", "", {}


def _issue_assignees(issue: dict) -> list[str]:
    out: list[str] = []
    for item in issue.get("assignees") or []:
        if isinstance(item, dict) and item.get("login"):
            out.append(str(item["login"]))
    return out


def _extract_domain_from_body(body: str) -> str:
    match = re.search(r"-\s*\*\*Domain:\*\*\s*(.+)", body or "")
    return match.group(1).strip() if match else ""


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

    exists, msg_id, thread_id, _ = _find_sticky_state(repo, issue_number, token)
    if exists and not force:
        print(f"Sticky proposal review already exists on #{issue_number}; skipping duplicate opened trigger.")
        return 0
    current_assignees = _issue_assignees(issue)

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
        pot_info = result.get("frontier_potential") or {}
        pot_label = rubric_review.FRONTIER_POTENTIAL_BADGES.get(pot_info.get("rating", "uncertain"), "⚪ **Uncertain**")
        fit_info = result.get("author_fit") or {}
        fit_label = rubric_review.AUTHOR_FIT_BADGES.get(fit_info.get("rating", "unknown"), "⚪ **Unknown**")
        coi_info = result.get("coi") or {}
        coi_label = rubric_review.COI_BADGES.get(coi_info.get("status", "unknown"), "⚪ **Not Provided**")
        discord_state = {
            "decision": result["decision"],
            "track": result["track"],
            "domain": result["domain"],
            "summary": result["summary"][:600],
            "frontier_potential": pot_label,
            "author_fit": fit_label,
            "coi": coi_label,
            "highlights": [h[:240] for h in highlights],
        }
        discord_res = discord_notify.send_or_update(
            webhook,
            issue_number=issue_number,
            title=title,
            url=url,
            decision=result["decision"],
            track=result["track"],
            domain=result["domain"],
            summary=result["summary"],
            frontier_potential=pot_label,
            author_fit=fit_label,
            coi=coi_label,
            assigned_reviewers=current_assignees,
            highlights=highlights,
            message_id=msg_id,
            thread_id=thread_id,
        )
        new_msg_id = discord_res.get("message_id") or msg_id
        new_thread_id = discord_res.get("thread_id") or thread_id
        proposer = extract_proposer_handle(body)
        comment_md = rubric_review.render_proposal_comment(
            result,
            discord_msg_id=new_msg_id,
            discord_thread_id=new_thread_id,
            discord_state=discord_state,
            run_url=run_url,
            proposer=proposer,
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


def _refresh_linked_prs_proposal_gate(
    repo: str,
    issue_number: int,
    token: str,
    *,
    run_url: str = "",
    base_root: Path = SCRIPT_DIR.parents[1],
    api_fn=None,
) -> list[dict]:
    call = api_fn or gh_api
    refreshed: list[dict] = []
    for pr in list_open_pulls(repo, token, api_fn=call):
        pr_body = str(pr.get("body") or "")
        linked_nums = pr_overview.extract_proposal_issue_numbers(pr_body, repo=repo)
        if issue_number not in linked_nums:
            continue
        res = proposal_gate.publish_proposal_gate(
            repo=repo,
            pr=pr,
            token=token,
            base_root=base_root,
            run_url=run_url,
            api_fn=call,
        )
        pr_number = int(pr.get("number") or 0)
        head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
        if pr_number > 0 and not pr.get("draft"):
            current = {
                str(lbl.get("name", ""))
                for lbl in (pr.get("labels") or [])
                if isinstance(lbl, dict)
            }
            if res["ok"] and "waiting on author" in current and head_sha:
                chk = evaluate_required_checks(
                    repo,
                    head_sha,
                    token,
                    api_fn=call,
                    required=(("check", ("check",)),),
                )
                rev = evaluate_pr_reviews(repo, pr_number, token, api_fn=call)
                if chk["ok"] and (not rev["available"] or not rev["changes_requested_by"]):
                    set_pr_state_label(repo, pr_number, "waiting on reviewer", token, api_fn=call)
            elif not res["ok"]:
                set_pr_state_label(repo, pr_number, "waiting on author", token, api_fn=call)
        refreshed.append(res)
    return refreshed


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

    run_url = ""
    if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    _refresh_linked_prs_proposal_gate(repo, issue_number, token, run_url=run_url)

    proposer = extract_proposer_handle(body)
    intake_res = gdrive_intake.provision_intake_folder(
        issue_number=issue_number,
        title=title,
        body=body,
        track=track,
        issue_url=url,
    )
    if intake_res.get("status") == "error":
        print(f"GDrive intake provision failed for #{issue_number}: {intake_res.get('error')}", file=sys.stderr)
    intake_note = gdrive_intake.render_intake_approval_note(intake_res)
    author_email = gdrive_intake.extract_author_info(body).get("author_email", "")
    comment_body = scrub_secrets(
        ensure_canary(
            rubric_review.render_approval_comment(
                track,
                issue_number,
                repo,
                assignee,
                proposer=proposer,
                intake_note=intake_note,
            )
        ),
        [
            os.environ.get("GDRIVE_BRIDGE_URL", ""),
            os.environ.get("GDRIVE_BRIDGE_SECRET", ""),
            author_email,
        ],
    )
    gh_api(f"repos/{repo}/issues/{issue_number}/comments", token, method="POST", body={"body": comment_body})

    _, msg_id, thread_id, saved = _find_sticky_state(repo, issue_number, token)
    current_assignees = _issue_assignees(issue)
    discord_notify.send_or_update(
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
        issue_number=issue_number,
        title=title,
        url=url,
        decision="Approved",
        track=track,
        domain=saved.get("domain") or _extract_domain_from_body(body) or "Approved Proposal",
        summary=f"Approved by @{actor}" + (f" · paired with {assignee}" if assignee else ""),
        frontier_potential=saved.get("frontier_potential", ""),
        author_fit=saved.get("author_fit", ""),
        coi=saved.get("coi", ""),
        assigned_reviewers=current_assignees,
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

    run_url = ""
    if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    _refresh_linked_prs_proposal_gate(repo, issue_number, token, run_url=run_url)

    proposer = extract_proposer_handle(body)
    revoke_res = gdrive_intake.revoke_intake_folder(issue_number, reason=reason or f"declined by @{actor}")
    if revoke_res.get("status") == "error":
        print(f"GDrive intake revoke failed for #{issue_number}: {revoke_res.get('error')}", file=sys.stderr)
    comment_body = ensure_canary(rubric_review.render_decline_comment(reason, proposer=proposer))
    gh_api(f"repos/{repo}/issues/{issue_number}/comments", token, method="POST", body={"body": comment_body})
    gh_api(f"repos/{repo}/issues/{issue_number}", token, method="PATCH", body={"state": "closed"})

    _, msg_id, thread_id, saved = _find_sticky_state(repo, issue_number, token)
    current_assignees = _issue_assignees(issue)
    discord_notify.send_or_update(
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
        issue_number=issue_number,
        title=title,
        url=url,
        decision="Declined",
        track=track,
        domain=saved.get("domain") or _extract_domain_from_body(body) or "Closed Proposal",
        summary=reason or f"Declined by @{actor}.",
        frontier_potential=saved.get("frontier_potential", ""),
        author_fit=saved.get("author_fit", ""),
        coi=saved.get("coi", ""),
        assigned_reviewers=current_assignees,
        status_note="Labeled `proposal:closed` and closed on GitHub.",
        message_id=msg_id,
        thread_id=thread_id,
    )
    return 0


def _handle_assign(repo: str, issue: dict, tokens: list[str], actor: str, token: str) -> int:
    issue_number = int(issue["number"])
    title = str(issue.get("title") or "")
    body = str(issue.get("body") or "")
    url = str(issue.get("html_url") or f"https://github.com/{repo}/issues/{issue_number}")
    labels = [str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)]
    track = rubric_review.detect_track(f"{title}\n{body}", labels)
    author_login = str((issue.get("user") or {}).get("login") or "")
    slot, targets = reviewer_assign.parse_assign_args(tokens)
    _, msg_id, thread_id, saved = _find_sticky_state(repo, issue_number, token)
    domain = saved.get("domain") or _extract_domain_from_body(body) or "Unclassified"

    pool_missing = False
    if not targets:
        exclude = set(_issue_assignees(issue))
        proposer = extract_proposer_handle(body).lstrip("@")
        if proposer:
            exclude.add(proposer)
        picked = reviewer_assign.pick_from_pool(
            repo,
            slot=slot or "domain",
            domain_hint=domain,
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
            issue_number,
            targets,
            is_pr=False,
            author_login=author_login,
            slot=slot,
            token=token,
        )
        if targets
        else {"assigned": [], "rejected": [], "skipped_self": [], "current_assignees": _issue_assignees(issue), "slot": slot}
    )
    comment_body = ensure_canary(
        reviewer_assign.render_assign_comment(result, is_pr=False, actor=actor, pool_missing=pool_missing)
    )
    gh_api(f"repos/{repo}/issues/{issue_number}/comments", token, method="POST", body={"body": comment_body})

    if result.get("assigned") and msg_id:
        assigned_text = ", ".join(f"@{u}" for u in result["assigned"])
        discord_notify.send_or_update(
            os.environ.get("DISCORD_WEBHOOK_URL", ""),
            issue_number=issue_number,
            title=title,
            url=url,
            decision=saved.get("decision") or "Needs Clarification",
            track=saved.get("track") or track,
            domain=domain,
            summary=saved.get("summary") or f"Assigned to {assigned_text} for Stage 1 proposal review.",
            frontier_potential=saved.get("frontier_potential", ""),
            author_fit=saved.get("author_fit", ""),
            coi=saved.get("coi", ""),
            assigned_reviewers=result.get("current_assignees") or result["assigned"],
            highlights=saved.get("highlights"),
            status_note=f"Assigned {assigned_text} (by @{actor}) for Stage 1 proposal review.",
            message_id=msg_id,
            thread_id=thread_id,
        )
    return 0


def _handle_unassign(repo: str, issue: dict, tokens: list[str], actor: str, token: str) -> int:
    issue_number = int(issue["number"])
    title = str(issue.get("title") or "")
    body = str(issue.get("body") or "")
    url = str(issue.get("html_url") or f"https://github.com/{repo}/issues/{issue_number}")
    labels = [str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)]
    track = rubric_review.detect_track(f"{title}\n{body}", labels)
    _, targets = reviewer_assign.parse_assign_args(tokens)
    result = reviewer_assign.unassign_reviewers(repo, issue_number, targets, is_pr=False, token=token)
    comment_body = ensure_canary(reviewer_assign.render_unassign_comment(result, actor=actor))
    gh_api(f"repos/{repo}/issues/{issue_number}/comments", token, method="POST", body={"body": comment_body})

    _, msg_id, thread_id, saved = _find_sticky_state(repo, issue_number, token)
    if targets and msg_id:
        removed_text = ", ".join(f"@{u}" for u in targets)
        discord_notify.send_or_update(
            os.environ.get("DISCORD_WEBHOOK_URL", ""),
            issue_number=issue_number,
            title=title,
            url=url,
            decision=saved.get("decision") or "Needs Clarification",
            track=saved.get("track") or track,
            domain=saved.get("domain") or _extract_domain_from_body(body) or "Unclassified",
            summary=saved.get("summary") or f"Updated proposal reviewer assignment on #{issue_number}.",
            frontier_potential=saved.get("frontier_potential", ""),
            author_fit=saved.get("author_fit", ""),
            coi=saved.get("coi", ""),
            assigned_reviewers=result.get("current_assignees") or [],
            highlights=saved.get("highlights"),
            status_note=f"Unassigned {removed_text} (by @{actor}).",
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
        cmd, tokens = parse_slash_command(body, ("/review", "/approve", "/decline", "/assign", "/unassign"))
        if not cmd:
            return 0
        if not is_maintainer(repo, actor, token):
            print(f"Ignoring {cmd} from non-maintainer @{actor}")
            return 0
        comment_id = comment.get("id")
        if comment_id:
            reaction = "rocket" if cmd == "/approve" else ("+1" if cmd in ("/assign", "/unassign") else "eyes")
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
        if cmd == "/assign":
            return _handle_assign(repo, issue, tokens, actor, token)
        if cmd == "/unassign":
            return _handle_unassign(repo, issue, tokens, actor, token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
