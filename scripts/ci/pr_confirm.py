#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (
    evaluate_pr_reviews,
    evaluate_required_checks,
    extract_proposer_handle,
    find_proposal_discord_thread,
    format_confirm_marker,
    gh_api,
    is_maintainer,
    post_canary_comment,
    sanitize_marker_value,
    set_pr_state_label,
    strip_markdown_quotes,
)
import discord_notify
import pr_overview


def parse_confirm_command(body: str) -> tuple[bool, str, str]:
    cleaned = strip_markdown_quotes(body or "")
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line.startswith("/"):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()
        if not tokens or tokens[0].lower() != "/confirm":
            continue
        rest = tokens[1:]
        if not rest:
            return True, "", ""
        raw_delegate = ""
        if rest[0] == "--by":
            if len(rest) < 2:
                return True, "", "Missing provider name after `--by`. Usage: `/confirm` or `/confirm --by <provider_name>`."
            if any(tok.startswith("--") for tok in rest[1:]):
                return True, "", "Unsupported flag after `--by`. Usage: `/confirm` or `/confirm --by <provider_name>`."
            raw_delegate = " ".join(rest[1:])
        elif rest[0].startswith("--by="):
            first = rest[0][len("--by=") :]
            tail = rest[1:]
            if any(tok.startswith("--") for tok in tail):
                return True, "", "Unsupported flag after `--by`. Usage: `/confirm` or `/confirm --by <provider_name>`."
            raw_delegate = " ".join([p for p in [first, *tail] if p])
        else:
            return True, "", "Unsupported arguments. Usage: `/confirm` or `/confirm --by <provider_name>`."
        delegate = sanitize_marker_value(raw_delegate, 80)
        if not delegate:
            return True, "", "Invalid provider name after `--by`. Usage: `/confirm` or `/confirm --by <provider_name>`."
        return True, delegate, ""
    return False, "", ""


def _react(repo: str, comment_id: int | None, content: str, token: str, *, api_fn=gh_api) -> None:
    if comment_id:
        api_fn(
            f"repos/{repo}/issues/comments/{comment_id}/reactions",
            token,
            method="POST",
            body={"content": content},
        )


def _proposal_author_logins(proposal: dict | None) -> set[str]:
    if not isinstance(proposal, dict):
        return set()
    logins: set[str] = set()
    issue_user = str((proposal.get("user") or {}).get("login") or "").strip()
    if issue_user and not issue_user.endswith("[bot]"):
        logins.add(issue_user.lower())
    proposer = extract_proposer_handle(str(proposal.get("body") or "")).lstrip("@").strip()
    if proposer:
        logins.add(proposer.lower())
    return logins


def render_confirm_comment(
    *,
    pr_number: int,
    head_sha: str,
    actor: str,
    delegate: str = "",
    task_id: str = "",
    task_path: str = "",
    proposal_number: int | None = None,
    hf_binding: str = "",
) -> str:
    marker = format_confirm_marker(head_sha, actor, delegate, hf_binding=hf_binding)
    who = f"@{actor.lstrip('@')}"
    if delegate:
        who = f"{who} (on behalf of **{delegate}**)"
    lines = [
        marker,
        "### Provider Final Sign-Off Recorded (`ready`)",
        "",
        f"Provider confirmation recorded by {who} for PR #{pr_number} at exact commit `{head_sha}`.",
        "",
    ]
    shown_path = task_path or (f"tasks/{task_id}" if task_id else "")
    if shown_path:
        lines.append(f"- **Task**: `{shown_path}`")
    if proposal_number:
        lines.append(f"- **Linked Proposal**: `#{proposal_number}`")
    lines.extend([
        f"- **Confirmed Commit (`head_sha`)**: `{head_sha}`",
        "- **State Label**: `ready`",
        "",
        "Maintainers (`maintain`/`admin`) can now run `/land --dry-run`, `/land`, or `/land --lite` to execute the atomic merge workflow. "
        "Pushing any new commit to this PR automatically invalidates this confirmation.",
    ])
    return "\n".join(lines).strip() + "\n"


def process_confirm_event(
    repo: str,
    event: dict,
    token: str,
    *,
    api_fn=gh_api,
    is_maintainer_fn=None,
    list_files_fn=None,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
    hf_token: str | None = None,
    hf_opener=None,
    discord_webhook: str | None = None,
    discord_post_fn=discord_notify.post_thread_embed,
) -> int:
    issue = event.get("issue") or {}
    comment = event.get("comment") or {}
    if not issue.get("pull_request"):
        return 0
    body = str(comment.get("body") or "")
    matched, delegate, parse_err = parse_confirm_command(body)
    if not matched:
        return 0

    pr_number = int(issue.get("number") or 0)
    actor = str((comment.get("user") or {}).get("login") or "").strip()
    comment_id = comment.get("id")
    if pr_number <= 0 or not actor:
        return 0

    code, pr = api_fn(f"repos/{repo}/pulls/{pr_number}", token)
    if code != 200 or not isinstance(pr, dict):
        post_canary_comment(
            repo,
            pr_number,
            f"### Provider Confirmation Failed\n\nCould not fetch PR #{pr_number} details (HTTP {code}).\n",
            token,
            api_fn=api_fn,
        )
        return 1

    pr_body = str(pr.get("body") or "")
    pr_author = str((pr.get("user") or {}).get("login") or "").strip()
    pr_url = str(pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_number}")
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()

    proposal = pr_overview.find_linked_proposal(repo, pr_body, token, api_fn=api_fn)
    proposal_number = int(proposal["number"]) if isinstance(proposal, dict) and proposal.get("number") else None
    proposal_authors = _proposal_author_logins(proposal)

    maint_fn = is_maintainer_fn or (lambda r, u, t: is_maintainer(r, u, t, api_fn=api_fn))
    is_pr_author = bool(pr_author and actor.lower() == pr_author.lower())
    is_proposal_author = actor.lower() in proposal_authors
    is_collab = bool(maint_fn(repo, actor, token))

    if not (is_pr_author or is_proposal_author or is_collab):
        _react(repo, comment_id, "-1", token, api_fn=api_fn)
        post_canary_comment(
            repo,
            pr_number,
            (
                "### Provider Confirmation Rejected\n\n"
                f"@{actor} is not authorized to run `/confirm` on PR #{pr_number}. "
                "Allowed callers: the PR author, the linked Proposal Issue author (`Proposal: #N`), "
                "or a repository collaborator (`write`/`maintain`/`admin`).\n"
            ),
            token,
            api_fn=api_fn,
        )
        return 0

    if parse_err:
        _react(repo, comment_id, "confused", token, api_fn=api_fn)
        post_canary_comment(
            repo,
            pr_number,
            f"### Provider Confirmation Rejected\n\n{parse_err}\n",
            token,
            api_fn=api_fn,
        )
        return 0

    if delegate and not is_collab:
        _react(repo, comment_id, "confused", token, api_fn=api_fn)
        post_canary_comment(
            repo,
            pr_number,
            (
                "### Provider Confirmation Rejected\n\n"
                f"@{actor} cannot use `--by` delegated confirmation. "
                "Only collaborators with `write`, `maintain`, or `admin` access may record delegated Track B confirmations.\n"
            ),
            token,
            api_fn=api_fn,
        )
        return 0

    failures: list[str] = []
    if str(pr.get("state") or "").lower() != "open":
        failures.append(f"PR #{pr_number} is not open (`state={pr.get('state')}`).")
    if pr.get("draft"):
        failures.append(f"PR #{pr_number} is still a draft; mark it ready for review first.")
    if not head_sha:
        failures.append("Could not resolve current `head_sha` for this PR.")

    rev = evaluate_pr_reviews(repo, pr_number, token, api_fn=api_fn, is_maintainer_fn=maint_fn)
    if not rev["available"]:
        failures.append("Could not fetch formal GitHub reviews for this PR.")
    else:
        if rev["changes_requested_by"]:
            blockers = ", ".join(f"@{u}" for u in rev["changes_requested_by"])
            failures.append(f"Unresolved `CHANGES_REQUESTED` review(s) from {blockers}.")
        if not rev["approvers"]:
            failures.append("Latest formal review is not `APPROVED` by a collaborator (`write`/`maintain`/`admin`).")

    if head_sha:
        checks = evaluate_required_checks(repo, head_sha, token, api_fn=api_fn)
        for name, info in checks["checks"].items():
            if not info["ok"]:
                failures.append(f"Required check `{name}` is `{info['status']}` on commit `{head_sha[:7]}` (expected `success`).")

    if failures:
        _react(repo, comment_id, "confused", token, api_fn=api_fn)
        bullets = "\n".join(f"- {item}" for item in failures)
        post_canary_comment(
            repo,
            pr_number,
            f"### Provider Confirmation Blocked\n\nCannot record `/confirm` on commit `{head_sha[:7]}`:\n\n{bullets}\n",
            token,
            api_fn=api_fn,
        )
        return 0

    if list_files_fn is not None:
        files = list_files_fn(repo, pr_number, token)
    else:
        files, files_err = pr_overview._list_pr_files_strict(repo, pr_number, token, api_fn=api_fn)
        if files_err:
            _react(repo, comment_id, "confused", token, api_fn=api_fn)
            post_canary_comment(
                repo,
                pr_number,
                f"### Provider Confirmation Blocked\n\n{files_err}\n",
                token,
                api_fn=api_fn,
            )
            return 0
    existing = existing_tasks_fn() if existing_tasks_fn is not None else None
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    roots = pr_overview.task_roots_in_files(files)
    if pr_kind == "new task":
        new_task_ids, _, _ = pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
        task_id = new_task_ids[0] if len(new_task_ids) == 1 else (task_ids[0] if task_ids else "")
    else:
        task_id = task_ids[0] if task_ids else ""
    task_path = f"{roots.get(task_id, 'tasks')}/{task_id}" if task_id else ""

    hf_binding = ""
    eff_hf_token = (os.environ.get("HF_TOKEN", "") if hf_token is None else hf_token).strip()
    pr_lists_data = any(
        str(item.get("filename") or "") == f"{task_path}/data.json"
        or str(item.get("previous_filename") or "") == f"{task_path}/data.json"
        for item in (files or [])
    )
    if task_id and task_path and head_sha:
        d_status, data_text, d_err = pr_overview._fetch_file_strict(
            repo, f"{task_path}/data.json", head_sha, token, api_fn=api_fn
        )
        if d_status == "error" or (d_status == "missing" and pr_lists_data) or (d_status == "ok" and not (data_text or "").strip()):
            _react(repo, comment_id, "confused", token, api_fn=api_fn)
            reason_msg = d_err or f"`{task_path}/data.json` is missing, empty, or was removed at `{head_sha[:7]}`."
            post_canary_comment(
                repo,
                pr_number,
                f"### Provider Confirmation Blocked\n\nCould not read `{task_path}/data.json`: {reason_msg}\n",
                token,
                api_fn=api_fn,
            )
            return 0
        if d_status == "ok" and data_text is not None:
            try:
                dobj = json.loads(data_text)
            except Exception as exc:
                _react(repo, comment_id, "confused", token, api_fn=api_fn)
                post_canary_comment(
                    repo,
                    pr_number,
                    f"### Provider Confirmation Blocked\n\nMalformed `{task_path}/data.json` ({type(exc).__name__}).\n",
                    token,
                    api_fn=api_fn,
                )
                return 0
            if eff_hf_token:
                ok_hf, msg_hf, hf_meta = pr_overview.verify_hf_dual_manifests(
                    task_id, dobj, pr_body, eff_hf_token, verify_blobs=True, opener=hf_opener
                )
                hf_binding = str(hf_meta.get("binding") or "") if ok_hf else ""
                if not ok_hf or not hf_binding:
                    _react(repo, comment_id, "confused", token, api_fn=api_fn)
                    post_canary_comment(
                        repo,
                        pr_number,
                        (
                            f"### Provider Confirmation Blocked\n\n"
                            f"Cannot record `/confirm` on commit `{head_sha[:7]}` because Hugging Face payload "
                            f"verification failed:\n\n- {msg_hf or 'Missing HF archive digest binding.'}\n"
                        ),
                        token,
                        api_fn=api_fn,
                    )
                    return 0
            else:
                refs = pr_overview.parse_hf_references(pr_body)
                if refs.get("mode") == "dual":
                    _react(repo, comment_id, "confused", token, api_fn=api_fn)
                    post_canary_comment(
                        repo,
                        pr_number,
                        (
                            f"### Provider Confirmation Blocked\n\n"
                            f"Cannot bind dual-repo HF digests for `/confirm` because `HF_TOKEN` is not configured in workflow.\n"
                        ),
                        token,
                        api_fn=api_fn,
                    )
                    return 0

    _react(repo, comment_id, "+1", token, api_fn=api_fn)
    confirm_md = render_confirm_comment(
        pr_number=pr_number,
        head_sha=head_sha,
        actor=actor,
        delegate=delegate,
        task_id=task_id,
        task_path=task_path,
        proposal_number=proposal_number,
        hf_binding=hf_binding,
    )
    post_canary_comment(repo, pr_number, confirm_md, token, api_fn=api_fn)
    set_pr_state_label(repo, pr_number, "ready", token, api_fn=api_fn)

    if proposal_number:
        webhook = os.environ.get("DISCORD_WEBHOOK_URL", "") if discord_webhook is None else discord_webhook
        if webhook.strip():
            _, thread_id = find_proposal_discord_thread(repo, proposal_number, token, api_fn=api_fn)
            if thread_id:
                embed = discord_notify.build_provider_confirmed_embed(
                    pr_number=pr_number,
                    pr_url=pr_url,
                    head_sha=head_sha,
                    actor=actor,
                    delegate=delegate,
                    task_id=task_id,
                    task_path=task_path,
                )
                discord_post_fn(webhook, thread_id=thread_id, embed=embed)
    return 0


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        return 0
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    return process_confirm_event(repo, event, token)


if __name__ == "__main__":
    raise SystemExit(main())
