#!/usr/bin/env python3
from __future__ import annotations

import argparse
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
    extract_proposer_handle,
    find_proposal_discord_thread,
    gh_api,
    is_land_maintainer,
    list_issue_comments,
    post_canary_comment,
    sanitize_marker_value,
    scrub_secrets,
    set_pr_state_label,
    strip_markdown_blocks,
)
import discord_notify
import gdrive_intake
import pr_land
import pr_overview
import proposal_handler
import rubric_review

DEFAULT_HF_REPO = pr_overview.DEFAULT_HF_REPO
FLAG_TOKEN_RE = re.compile(r"^--[A-Za-z][A-Za-z0-9_-]*$")
MAX_REASON_LEN = 1000


def parse_decline_command(body: str) -> tuple[bool, bool, str, str]:
    cleaned = strip_markdown_blocks(body or "")
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line.startswith("/"):
            continue
        tokens = line.split()
        if not tokens or tokens[0].lower() != "/decline":
            continue
        rest = tokens[1:]
        keep_proposal = False
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            low = tok.lower()
            if tok == "--":
                idx += 1
                break
            if low == "--keep-proposal":
                if keep_proposal:
                    return True, False, "", "Duplicate `--keep-proposal` flag. Usage: `/decline [--keep-proposal] [reason]`."
                keep_proposal = True
                idx += 1
                continue
            if FLAG_TOKEN_RE.match(tok):
                return True, False, "", f"Unsupported flag `{tok}`. Usage: `/decline [--keep-proposal] [reason]`."
            break
        reason = " ".join(rest[idx:]).strip()[:MAX_REASON_LEN]
        return True, keep_proposal, reason, ""
    return False, False, "", ""


def _write_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT", "")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for key, val in values.items():
            clean_val = " ".join(str(val).splitlines()).strip()
            fh.write(f"{key}={clean_val}\n")


def _react(repo: str, comment_id: int | None, content: str, token: str, *, api_fn=gh_api) -> None:
    if comment_id:
        api_fn(
            f"repos/{repo}/issues/comments/{comment_id}/reactions",
            token,
            method="POST",
            body={"content": content},
        )


def run_gate(
    repo: str,
    event_name: str,
    event: dict,
    token: str,
    *,
    github_actor: str = "",
    api_fn=gh_api,
    is_land_maintainer_fn=None,
    write_output_fn=_write_output,
) -> int:
    land_auth = is_land_maintainer_fn or (lambda r, u, t: is_land_maintainer(r, u, t, api_fn=api_fn))

    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        raw_pr = str(inputs.get("pr_number") or "").strip()
        keep_proposal = str(inputs.get("keep_proposal") or "false").strip().lower() == "true"
        reason = " ".join(str(inputs.get("reason") or "").split()).strip()[:MAX_REASON_LEN]
        actor = (github_actor or str((event.get("sender") or {}).get("login") or "")).strip()
        if not raw_pr.isdigit() or int(raw_pr) <= 0:
            write_output_fn({"should_run": "false"})
            return 0
        pr_number = int(raw_pr)
        if not land_auth(repo, actor, token):
            post_canary_comment(
                repo,
                pr_number,
                (
                    "### `/decline` Rejected\n\n"
                    f"@{actor or 'unknown'} is not authorized to run `/decline` on PRs. "
                    "Only repository maintainers with `maintain` or `admin` permission may decline PRs.\n"
                ),
                token,
                api_fn=api_fn,
            )
            write_output_fn({"should_run": "false"})
            return 0
        write_output_fn({
            "should_run": "true",
            "pr_number": str(pr_number),
            "keep_proposal": "true" if keep_proposal else "false",
            "reason": reason,
            "actor": actor,
        })
        return 0

    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        comment = event.get("comment") or {}
        if issue.get("pull_request") is None:
            write_output_fn({"should_run": "false"})
            return 0
        matched, keep_proposal, reason, parse_err = parse_decline_command(str(comment.get("body") or ""))
        if not matched:
            write_output_fn({"should_run": "false"})
            return 0
        pr_number = int(issue.get("number") or 0)
        actor = str((comment.get("user") or {}).get("login") or "").strip()
        comment_id = comment.get("id")
        if pr_number <= 0:
            write_output_fn({"should_run": "false"})
            return 0
        if not land_auth(repo, actor, token):
            _react(repo, comment_id, "-1", token, api_fn=api_fn)
            post_canary_comment(
                repo,
                pr_number,
                (
                    "### `/decline` Rejected\n\n"
                    f"@{actor} is not authorized to run `/decline` on PRs. "
                    "Only repository maintainers with `maintain` or `admin` permission may decline PRs.\n"
                ),
                token,
                api_fn=api_fn,
            )
            write_output_fn({"should_run": "false"})
            return 0
        if parse_err:
            _react(repo, comment_id, "confused", token, api_fn=api_fn)
            post_canary_comment(
                repo,
                pr_number,
                f"### `/decline` Rejected\n\n{parse_err}\n",
                token,
                api_fn=api_fn,
            )
            write_output_fn({"should_run": "false"})
            return 0
        _react(repo, comment_id, "eyes", token, api_fn=api_fn)
        write_output_fn({
            "should_run": "true",
            "pr_number": str(pr_number),
            "keep_proposal": "true" if keep_proposal else "false",
            "reason": reason,
            "actor": actor,
        })
        return 0

    write_output_fn({"should_run": "false"})
    return 0


def _find_proposal_sticky_state(repo: str, issue_number: int, token: str, *, api_fn=gh_api) -> tuple[str, str, dict]:
    comments = list_issue_comments(repo, issue_number, token, api_fn=api_fn)
    for item in comments:
        body = str(item.get("body") or "")
        if proposal_handler.STICKY_MARKER not in body:
            continue
        match = proposal_handler.DISCORD_MARKER_RE.search(body)
        state_match = proposal_handler.DISCORD_STATE_RE.search(body)
        saved = rubric_review.decode_discord_state(state_match.group(1)) if state_match else {}
        if match:
            return match.group(1), match.group(2), saved
        return "", "", saved
    return "", "", {}


def close_paired_hf_pr(
    hf_repo: str,
    hf_pr_num: int,
    task_id: str,
    hf_token: str,
    *,
    pr_number: int = 0,
    proposal_number: int | None = None,
    reason: str = "",
    opener=None,
) -> tuple[str, str]:
    if not hf_token:
        return "skipped", f"Skipped closing HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (`HF_WRITE_TOKEN` not configured)."
    code, detail = pr_land.get_hf_pr_status(hf_repo, hf_pr_num, hf_token, opener=opener)
    if code != 200 or not isinstance(detail, dict):
        return "error", f"Could not inspect HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (HTTP {code})."
    if not detail.get("isPullRequest"):
        return "skipped", f"Skipped HF discussion `#{hf_pr_num}` on `{hf_repo}` (not a pull request)."
    status = str(detail.get("status") or "").lower()
    if status == "closed":
        return "already_closed", f"Paired HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` was already closed."
    if status == "merged":
        return "skipped", f"Skipped HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (already merged into `main`)."
    if status != "open":
        return "skipped", f"Skipped HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (status `{status}`)."

    if task_id:
        prefix = f"{task_id}/"
        commits = [
            ev.get("data")
            for ev in (detail.get("events") or [])
            if isinstance(ev, dict) and ev.get("type") == "commit" and isinstance(ev.get("data"), dict)
        ]
        if not commits:
            return "skipped", f"Skipped HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (could not verify task path `{prefix}`)."
        parents = commits[0].get("parents") or []
        head_oid = str(commits[-1].get("oid") or "").strip()
        base_oid = str(parents[0] if parents else "").strip()
        if not base_oid or not head_oid:
            return "skipped", f"Skipped HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (incomplete commit ancestry for `{prefix}`)."
        ccode, raw_cmp = pr_land._hf_get_text(
            f"{pr_land.HF_API_ENDPOINT}/api/datasets/{hf_repo}/compare/"
            f"{urllib.parse.quote(base_oid, safe='')}..{urllib.parse.quote(head_oid, safe='')}?raw=true",
            token=hf_token,
            opener=opener,
        )
        if ccode != 200:
            return "skipped", f"Skipped HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (compare API HTTP {ccode})."
        paths = pr_land._parse_hf_compare_paths(raw_cmp)
        if not paths or not all(p.startswith(prefix) for p in paths):
            return (
                "skipped",
                f"Skipped HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (diff paths do not stay exclusively under `{prefix}`).",
            )

    note = f"Closing paired HF PR #{hf_pr_num}: GitHub PR #{pr_number}"
    if task_id:
        note += f" (`{task_id}`)"
    if proposal_number:
        note += f" and Proposal Issue #{proposal_number}"
    note += " declined."
    if reason:
        note += f" Reason: {reason}"

    pr_land.hf_api_request(
        f"{pr_land.HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions/{hf_pr_num}/comment",
        method="POST",
        token=hf_token,
        body={"comment": note},
        opener=opener,
    )
    scode, _ = pr_land.hf_api_request(
        f"{pr_land.HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions/{hf_pr_num}/status",
        method="POST",
        token=hf_token,
        body={"status": "closed"},
        opener=opener,
    )
    if 200 <= scode < 300:
        return "closed", f"Closed paired HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}`."
    return "error", f"Failed to close HF PR `refs/pr/{hf_pr_num}` on `{hf_repo}` (HTTP {scode})."


def execute_decline(
    repo: str,
    pr_number: int,
    actor: str,
    token: str,
    *,
    reason: str = "",
    keep_proposal: bool = False,
    hf_write_token: str = "",
    discord_webhook: str | None = None,
    run_url: str = "",
    api_fn=gh_api,
    hf_opener=None,
    is_land_maintainer_fn=None,
    list_files_fn=None,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
    close_hf_fn=close_paired_hf_pr,
    discord_post_fn=discord_notify.post_thread_embed,
    discord_update_fn=discord_notify.send_or_update,
) -> int:
    clean_reason = " ".join((reason or "").split()).strip()[:MAX_REASON_LEN]
    secrets_to_scrub = [
        token,
        hf_write_token,
        discord_webhook or "",
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
        os.environ.get("GDRIVE_BRIDGE_URL", ""),
        os.environ.get("GDRIVE_BRIDGE_SECRET", ""),
    ]

    def _post_err(title: str, detail: str) -> None:
        safe = scrub_secrets(detail, secrets_to_scrub)
        body = f"### {title}\n\n{safe}\n"
        if run_url:
            body += f"\n<sub>[Workflow run]({run_url})</sub>\n"
        post_canary_comment(repo, pr_number, body, token, api_fn=api_fn)

    land_auth = is_land_maintainer_fn or (lambda r, u, t: is_land_maintainer(r, u, t, api_fn=api_fn))
    if not land_auth(repo, actor, token):
        _post_err(
            f"`/decline` Rejected — PR #{pr_number}",
            f"@{actor or 'unknown'} is not authorized to run `/decline` on PRs (`maintain` or `admin` required).",
        )
        return 1

    code, pr = api_fn(f"repos/{repo}/pulls/{pr_number}", token)
    if code != 200 or not isinstance(pr, dict):
        _post_err(f"`/decline` Failed — PR #{pr_number}", f"Could not fetch PR #{pr_number} (HTTP {code}).")
        return 1

    if pr.get("merged"):
        _post_err(
            f"`/decline` Refused — PR #{pr_number}",
            f"PR #{pr_number} is already merged and cannot be declined.",
        )
        return 1

    pr_title = str(pr.get("title") or f"PR #{pr_number}")
    pr_body = str(pr.get("body") or "")
    pr_url = str(pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_number}")
    pr_author = str((pr.get("user") or {}).get("login") or "").strip()
    pr_state = str(pr.get("state") or "open").lower()
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    base_ref = str((pr.get("base") or {}).get("ref") or "main").strip() or "main"

    files = (
        list_files_fn(repo, pr_number, token)
        if list_files_fn is not None
        else pr_overview._list_pr_files(repo, pr_number, token, api_fn=api_fn)
    )
    existing = existing_tasks_fn() if existing_tasks_fn is not None else None
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    primary_task_id = ""
    if pr_kind == "new task" and task_ids:
        new_ids, _, _ = pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
        if len(new_ids) == 1:
            primary_task_id = new_ids[0]
    elif len(task_ids) == 1:
        primary_task_id = task_ids[0]

    proposal = pr_overview.find_linked_proposal(repo, pr_body, token, api_fn=api_fn)
    proposal_number = int(proposal["number"]) if isinstance(proposal, dict) and proposal.get("number") else None

    completed_steps: list[str] = []
    warnings: list[str] = []

    if pr_state == "open":
        close_code, close_resp = api_fn(
            f"repos/{repo}/pulls/{pr_number}",
            token,
            method="PATCH",
            body={"state": "closed"},
        )
        if not (200 <= close_code < 300):
            msg = close_resp.get("message") if isinstance(close_resp, dict) else str(close_resp)
            _post_err(f"`/decline` Failed — PR #{pr_number}", f"Could not close PR #{pr_number} (HTTP {close_code}): `{msg}`")
            return 1
        completed_steps.append(f"Closed PR #{pr_number}.")
    else:
        completed_steps.append(f"PR #{pr_number} was already closed (not merged).")

    try:
        set_pr_state_label(repo, pr_number, None, token, api_fn=api_fn)
        completed_steps.append("Cleared PR review-state labels.")
    except Exception:
        warnings.append("Could not clear PR review-state labels.")

    proposal_closed_now = False
    proposal_status_summary = ""
    if keep_proposal:
        if proposal_number:
            completed_steps.append(f"Kept linked Proposal Issue #{proposal_number} open (`--keep-proposal`).")
            proposal_status_summary = f"Kept Proposal #{proposal_number} open (`--keep-proposal`)"
    elif pr_kind == "new task" and isinstance(proposal, dict) and proposal_number:
        prop_labels = {
            str(lbl.get("name", "")).lower()
            for lbl in (proposal.get("labels") or [])
            if isinstance(lbl, dict)
        }
        if "task-proposal" in prop_labels:
            prop_state = str(proposal.get("state") or "open").lower()
            already_declined = (
                prop_state == "closed"
                and "proposal:closed" in prop_labels
                and "proposal:accepted" not in prop_labels
                and "proposal:revise" not in prop_labels
            )
            if already_declined:
                completed_steps.append(f"Linked Proposal Issue #{proposal_number} was already closed (`proposal:closed`).")
                proposal_status_summary = f"Proposal #{proposal_number} already `proposal:closed`"
            else:
                if "proposal:closed" not in prop_labels:
                    api_fn(
                        f"repos/{repo}/issues/{proposal_number}/labels",
                        token,
                        method="POST",
                        body={"labels": ["proposal:closed"]},
                    )
                for old_label in ("proposal:accepted", "proposal:revise"):
                    if old_label in prop_labels:
                        api_fn(
                            f"repos/{repo}/issues/{proposal_number}/labels/{urllib.parse.quote(old_label, safe='')}",
                            token,
                            method="DELETE",
                        )
                pclose_code, _ = api_fn(
                    f"repos/{repo}/issues/{proposal_number}",
                    token,
                    method="PATCH",
                    body={"state": "closed", "state_reason": "not_planned"},
                )
                if 200 <= pclose_code < 300:
                    prop_body = str(proposal.get("body") or "")
                    proposer = extract_proposer_handle(prop_body)
                    note_text = f"Linked implementation PR #{pr_number} was declined by @{actor.lstrip('@')}."
                    if clean_reason:
                        note_text += f" {clean_reason}"
                    post_canary_comment(
                        repo,
                        proposal_number,
                        rubric_review.render_decline_comment(note_text, proposer=proposer),
                        token,
                        api_fn=api_fn,
                    )
                    proposal_closed_now = True
                    completed_steps.append(
                        f"Closed linked Proposal Issue #{proposal_number} (`proposal:closed`, `not_planned`)."
                    )
                    proposal_status_summary = f"Closed Proposal #{proposal_number} (`proposal:closed`)"
                else:
                    warnings.append(f"Failed to close linked Proposal Issue #{proposal_number} (HTTP {pclose_code}).")
        try:
            revoke_res = gdrive_intake.revoke_intake_folder(
                proposal_number,
                reason=f"declined via PR #{pr_number}",
            )
            if revoke_res.get("ok") and revoke_res.get("status") == "revoked":
                completed_steps.append(
                    f"Revoked external Google Drive intake access on `{revoke_res.get('folder_name') or f'issue-{proposal_number}'}`."
                )
        except Exception:
            pass

    hf_summary = ""
    if not keep_proposal and pr_kind == "new task":
        refs = pr_overview.parse_hf_references(pr_body)
        hf_targets = []
        if refs.get("mode") == "error":
            warnings.append(str(refs.get("error") or "Conflicting HF PR references in PR body; skipped HF PR cleanup."))
        elif not primary_task_id:
            warnings.append("Skipped HF PR cleanup because PR did not map to a single unique task ID.")
        else:
            rt_ref = refs.get("runtime") or {}
            ad_ref = refs.get("admit") or {}
            if rt_ref.get("pr_num") is not None and rt_ref.get("repo") == DEFAULT_HF_REPO:
                hf_targets.append((rt_ref["repo"], int(rt_ref["pr_num"])))
            if ad_ref.get("pr_num") is not None and ad_ref.get("repo") == pr_overview.DEFAULT_HF_ADMIT_REPO:
                hf_targets.append((ad_ref["repo"], int(ad_ref["pr_num"])))
        summaries = []
        for target_repo, target_pr in hf_targets:
            safe_reason = "" if target_repo == pr_overview.DEFAULT_HF_ADMIT_REPO else clean_reason
            hf_status, hf_detail = close_hf_fn(
                target_repo,
                target_pr,
                primary_task_id,
                hf_write_token,
                pr_number=pr_number,
                proposal_number=proposal_number,
                reason=safe_reason,
                opener=hf_opener,
            )
            summaries.append(hf_detail)
            if hf_status in ("closed", "already_closed"):
                completed_steps.append(hf_detail)
            else:
                warnings.append(hf_detail)
        hf_summary = " · ".join(summaries)

    decline_marker = f"<!-- frontierwork-pr-declined:sha={head_sha or 'unknown'}:by={sanitize_marker_value(actor, 64)} -->"
    summary_lines = [
        decline_marker,
        f"### PR #{pr_number} Declined",
        "",
        f"Declined by @{actor.lstrip('@')} (`{pr_kind}`).",
    ]
    if clean_reason:
        summary_lines.extend(["", f"**Maintainer note**: {clean_reason}"])
    summary_lines.extend(["", *[f"- ✅ {step}" for step in completed_steps]])
    for warn in warnings:
        summary_lines.append(f"- ⚠️ {warn}")
    if pr_author and pr_author.lower() != actor.lstrip("@").lower():
        summary_lines.extend(["", f"cc @{pr_author}"])
    if run_url:
        summary_lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    post_canary_comment(
        repo,
        pr_number,
        scrub_secrets("\n".join(summary_lines).strip() + "\n", secrets_to_scrub),
        token,
        api_fn=api_fn,
    )

    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "") if discord_webhook is None else discord_webhook
    if webhook.strip() and isinstance(proposal, dict) and proposal_number:
        msg_id, thread_id, saved = _find_proposal_sticky_state(repo, proposal_number, token, api_fn=api_fn)
        if not thread_id:
            _, thread_id = find_proposal_discord_thread(repo, proposal_number, token, api_fn=api_fn)
        if proposal_closed_now and msg_id:
            prop_title = str(proposal.get("title") or "")
            prop_body = str(proposal.get("body") or "")
            prop_url = str(proposal.get("html_url") or f"https://github.com/{repo}/issues/{proposal_number}")
            prop_label_names = [
                str(lbl.get("name", ""))
                for lbl in (proposal.get("labels") or [])
                if isinstance(lbl, dict)
            ]
            track = rubric_review.detect_track(f"{prop_title}\n{prop_body}", prop_label_names)
            domain = saved.get("domain") or proposal_handler._extract_domain_from_body(prop_body) or "Closed Proposal"
            assignees = proposal_handler._issue_assignees(proposal)
            discord_update_fn(
                webhook,
                issue_number=proposal_number,
                title=prop_title,
                url=prop_url,
                decision="Declined",
                track=saved.get("track") or track,
                domain=domain,
                summary=clean_reason or f"Declined via PR #{pr_number} by @{actor.lstrip('@')}.",
                frontier_potential=saved.get("frontier_potential", ""),
                author_fit=saved.get("author_fit", ""),
                coi=saved.get("coi", ""),
                assigned_reviewers=assignees,
                status_note=f"PR #{pr_number} declined; Proposal #{proposal_number} labeled `proposal:closed` and closed.",
                message_id=msg_id,
                thread_id=thread_id,
            )
        if thread_id:
            embed = discord_notify.build_pr_declined_embed(
                pr_number=pr_number,
                pr_title=pr_title,
                pr_url=pr_url,
                actor=actor,
                reason=clean_reason,
                task_id=primary_task_id,
                proposal_status=proposal_status_summary,
                hf_status=hf_summary,
            )
            discord_post_fn(webhook, thread_id=thread_id, embed=embed)

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pr_decline.py")
    parser.add_argument("--mode", choices=("gate", "decline"), required=True)
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        print("Missing GH_TOKEN or GITHUB_REPOSITORY", file=sys.stderr)
        return 1

    if args.mode == "gate":
        event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
        event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
        if not event_path:
            _write_output({"should_run": "false"})
            return 0
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        return run_gate(
            repo,
            event_name,
            event,
            token,
            github_actor=os.environ.get("GITHUB_ACTOR", "").strip(),
        )

    pr_number = int(os.environ.get("PR_NUMBER", "0").strip() or "0")
    keep_proposal = os.environ.get("KEEP_PROPOSAL", "false").strip().lower() == "true"
    reason = os.environ.get("DECLINE_REASON", "").strip()
    actor = os.environ.get("DECLINE_ACTOR", "").strip()
    hf_write_token = os.environ.get("HF_WRITE_TOKEN", "").strip()
    run_url = os.environ.get("RUN_URL", "").strip()
    if pr_number <= 0:
        print("Missing PR_NUMBER", file=sys.stderr)
        return 1
    return execute_decline(
        repo,
        pr_number,
        actor,
        token,
        reason=reason,
        keep_proposal=keep_proposal,
        hf_write_token=hf_write_token,
        run_url=run_url,
    )


if __name__ == "__main__":
    raise SystemExit(main())
