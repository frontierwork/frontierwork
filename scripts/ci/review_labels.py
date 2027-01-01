#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (
    SIGNOFF_MARKER,
    STATE_LABELS,
    evaluate_pr_reviews,
    extract_proposer_handle,
    find_proposal_discord_thread,
    find_provider_confirmation,
    format_signoff_marker,
    gh_api,
    has_signoff_marker_for_sha,
    is_land_maintainer,
    is_maintainer,
    resolve_workflow_run_prs,
    set_pr_state_label,
    upsert_sticky_comment,
)
import discord_notify
import pr_overview


def _set_state_label(repo: str, pr_number: int, target: str | None, token: str, *, api_fn=gh_api) -> None:
    set_pr_state_label(repo, pr_number, target, token, api_fn=api_fn)


def _current_labels(repo: str, pr_number: int, token: str, *, api_fn=gh_api) -> set[str]:
    code, issue = api_fn(f"repos/{repo}/issues/{pr_number}", token)
    if code != 200 or not isinstance(issue, dict):
        return set()
    return {str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}


def _classify_pr(
    repo: str,
    pr_number: int,
    token: str,
    *,
    api_fn=gh_api,
    list_files_fn=None,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
) -> tuple[list[str], str, dict[str, str], list[dict]]:
    files = (
        list_files_fn(repo, pr_number, token)
        if list_files_fn is not None
        else pr_overview._list_pr_files(repo, pr_number, token, api_fn=api_fn)
    )
    existing = existing_tasks_fn() if existing_tasks_fn is not None else None
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    roots = pr_overview.task_roots_in_files(files)
    if pr_kind == "new task":
        new_ids, _, _ = pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
        if new_ids:
            task_ids = new_ids
    return task_ids, pr_kind, roots, files


def render_provider_signoff_comment(
    *,
    pr_number: int,
    head_sha: str,
    task_id: str,
    reviewer: str,
    task_path: str = "",
    pr_author: str = "",
    proposer: str = "",
    proposal_number: int | None = None,
    hf_browse_url: str = "",
    hf_pr_url: str = "",
    hf_admit_pr_url: str = "",
) -> str:
    shown_path = task_path or f"tasks/{task_id}"
    mentions: list[str] = []
    seen: set[str] = set()
    for raw in (pr_author, proposer):
        handle = (raw or "").strip().lstrip("@")
        if handle and handle.lower() not in seen:
            seen.add(handle.lower())
            mentions.append(f"@{handle}")
    cc_line = f"cc {' '.join(mentions)}\n\n" if mentions else ""
    lines = [
        SIGNOFF_MARKER,
        format_signoff_marker(head_sha, reviewer),
        "### Provider Final Sign-Off Requested (`waiting on provider`)",
        "",
        f"{cc_line}Reviewer @{reviewer.lstrip('@')} approved PR #{pr_number} (`{shown_path}`) at commit `{head_sha}`.",
        "",
    ]
    if proposal_number:
        lines.append(f"- **Linked Proposal**: `#{proposal_number}`")
    lines.append(f"- **Reviewed Commit (`head_sha`)**: `{head_sha}`")
    if hf_browse_url or hf_pr_url or hf_admit_pr_url:
        bits = []
        if hf_browse_url:
            bits.append(f"[Browse `{shown_path}` payload on HF]({hf_browse_url})")
        if hf_pr_url:
            bits.append(f"([Runtime HF PR]({hf_pr_url}))" if hf_admit_pr_url else f"([HF PR]({hf_pr_url}))")
        if hf_admit_pr_url:
            bits.append(f"([Reference HF PR]({hf_admit_pr_url}))")
        lines.append("- **Hugging Face Data**: " + " ".join(bits))
    lines.extend([
        "",
        "**Please verify before confirming:**",
        "- [ ] **Privacy & desensitization**: No PII, credentials, API keys, or internal hostnames remain in Git files or HF archives.",
        "- [ ] **License & provenance**: Subtract-only desensitization is documented in `README.md` (`## Origin`) and all files are cleared for release.",
        "- [ ] **Task fidelity**: `instruction.md` and `tests/constraints.toml` faithfully match the original work and acceptance criteria.",
        "",
        f"Comment `/confirm` on this PR to approve commit `{head_sha[:7]}` and transition to `ready`.",
        "For Track B domain experts confirming via Discord, a collaborator may record sign-off with `/confirm --by <provider_name>`.",
        "Pushing any new commit automatically invalidates confirmation and resets the PR to `waiting on reviewer`.",
    ])
    return "\n".join(lines).strip() + "\n"


def _notify_provider_signoff(
    repo: str,
    pr: dict,
    task_id: str,
    reviewer: str,
    token: str,
    *,
    task_path: str = "",
    api_fn=gh_api,
    is_land_maintainer_fn=is_land_maintainer,
    discord_webhook: str | None = None,
    discord_post_fn=discord_notify.post_thread_embed,
) -> None:
    pr_number = int(pr.get("number") or 0)
    head_sha = str((pr.get("head") or {}).get("sha") or "")
    pr_title = str(pr.get("title") or f"PR #{pr_number}")
    pr_url = str(pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_number}")
    pr_body = str(pr.get("body") or "")
    pr_author = str((pr.get("user") or {}).get("login") or "")

    already_confirmed = find_provider_confirmation(
        repo,
        pr_number,
        head_sha,
        token,
        api_fn=api_fn,
        is_land_maintainer_fn=is_land_maintainer_fn,
    )
    refs_check = pr_overview.parse_hf_references(pr_body)
    if already_confirmed and not (refs_check.get("mode") == "dual" and not already_confirmed.get("hf_binding")):
        _set_state_label(repo, pr_number, "ready", token, api_fn=api_fn)
        return

    already_requested = has_signoff_marker_for_sha(
        repo,
        pr_number,
        head_sha,
        token,
        api_fn=api_fn,
        is_land_maintainer_fn=is_land_maintainer_fn,
    )
    _set_state_label(repo, pr_number, "waiting on provider", token, api_fn=api_fn)

    refs = pr_overview.parse_hf_references(pr_body)
    rt_ref = refs.get("runtime") or {}
    ad_ref = refs.get("admit") or {}
    hf_repo = str(rt_ref.get("repo") or pr_overview.DEFAULT_HF_REPO)
    hf_rev = str(rt_ref.get("rev") or "main")
    hf_pr_num = rt_ref.get("pr_num")
    hf_browse = ""
    hf_pr_link = ""
    hf_admit_pr_link = ""
    if hf_pr_num is not None:
        hf_browse = pr_overview.hf_browse_url(hf_repo, hf_rev, task_id)
        hf_pr_link = pr_overview.hf_pr_discussion_url(hf_repo, hf_pr_num)
    elif hf_repo != pr_overview.DEFAULT_HF_REPO:
        hf_browse = pr_overview.hf_browse_url(hf_repo, hf_rev, task_id)
    if ad_ref.get("pr_num") is not None:
        hf_admit_pr_link = pr_overview.hf_pr_discussion_url(ad_ref["repo"], ad_ref["pr_num"])

    proposal = pr_overview.find_linked_proposal(repo, pr_body, token, api_fn=api_fn)
    proposal_number = int(proposal["number"]) if isinstance(proposal, dict) and proposal.get("number") else None
    proposer = ""
    if isinstance(proposal, dict):
        proposer = extract_proposer_handle(str(proposal.get("body") or ""))
        if not proposer:
            issue_author = str((proposal.get("user") or {}).get("login") or "")
            if issue_author and not issue_author.endswith("[bot]"):
                proposer = f"@{issue_author}"

    if head_sha:
        comment_md = render_provider_signoff_comment(
            pr_number=pr_number,
            head_sha=head_sha,
            task_id=task_id,
            task_path=task_path,
            reviewer=reviewer,
            pr_author=pr_author,
            proposer=proposer,
            proposal_number=proposal_number,
            hf_browse_url=hf_browse,
            hf_pr_url=hf_pr_link,
            hf_admit_pr_url=hf_admit_pr_link,
        )
        upsert_sticky_comment(repo, pr_number, SIGNOFF_MARKER, comment_md, token, api_fn=api_fn)

    if already_requested or not proposal_number:
        return
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "") if discord_webhook is None else discord_webhook
    if not webhook.strip():
        return
    _, thread_id = find_proposal_discord_thread(repo, proposal_number, token, api_fn=api_fn)
    if not thread_id:
        return
    embed = discord_notify.build_provider_signoff_embed(
        pr_number=pr_number,
        pr_title=pr_title,
        pr_url=pr_url,
        head_sha=head_sha,
        task_id=task_id,
        task_path=task_path,
        reviewer=reviewer,
        hf_browse_url=hf_browse,
        hf_pr_url=hf_pr_link,
        proposer=proposer,
    )
    discord_post_fn(webhook, thread_id=thread_id, embed=embed)


def process_event(
    repo: str,
    event_name: str,
    event: dict,
    token: str,
    *,
    api_fn=gh_api,
    list_files_fn=None,
    is_maintainer_fn=is_maintainer,
    is_land_maintainer_fn=is_land_maintainer,
    resolve_prs_fn=resolve_workflow_run_prs,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
    discord_webhook: str | None = None,
    discord_post_fn=discord_notify.post_thread_embed,
) -> None:
    if event_name in ("pull_request", "pull_request_target"):
        pr = event.get("pull_request") or {}
        pr_number = int(pr.get("number") or 0)
        if pr_number <= 0:
            return
        action = str(event.get("action") or "")
        pr_state = str(pr.get("state") or "open").lower()
        if action == "closed" or pr_state != "open" or pr.get("draft"):
            _set_state_label(repo, pr_number, None, token, api_fn=api_fn)
            return
        if action in ("opened", "ready_for_review", "reopened", "synchronize"):
            task_ids, _, _, _ = _classify_pr(
                repo,
                pr_number,
                token,
                api_fn=api_fn,
                list_files_fn=list_files_fn,
                existing_tasks_fn=existing_tasks_fn,
            )
            if task_ids:
                _set_state_label(repo, pr_number, "waiting on reviewer", token, api_fn=api_fn)
            elif action == "synchronize":
                current = _current_labels(repo, pr_number, token, api_fn=api_fn)
                if current & {"waiting on provider", "ready"}:
                    _set_state_label(repo, pr_number, "waiting on reviewer", token, api_fn=api_fn)
        return

    if event_name == "pull_request_review":
        pr = event.get("pull_request") or {}
        review = event.get("review") or {}
        pr_number = int(pr.get("number") or 0)
        reviewer = str((review.get("user") or {}).get("login") or "")
        state = str(review.get("state") or "").lower()
        pr_state = str(pr.get("state") or "open").lower()
        if pr_number <= 0 or pr_state != "open" or pr.get("draft"):
            return
        if not is_maintainer_fn(repo, reviewer, token):
            return
        task_ids, pr_kind, roots, _ = _classify_pr(
            repo,
            pr_number,
            token,
            api_fn=api_fn,
            list_files_fn=list_files_fn,
            existing_tasks_fn=existing_tasks_fn,
        )
        if state == "changes_requested":
            _set_state_label(repo, pr_number, "waiting on author", token, api_fn=api_fn)
            return
        if state == "approved":
            rev_summary = evaluate_pr_reviews(
                repo,
                pr_number,
                token,
                api_fn=api_fn,
                is_maintainer_fn=is_maintainer_fn,
            )
            if rev_summary["available"] and rev_summary["changes_requested_by"]:
                _set_state_label(repo, pr_number, "waiting on author", token, api_fn=api_fn)
                return
            if pr_kind == "new task" and task_ids:
                primary_id = task_ids[0]
                primary_path = f"{roots.get(primary_id, 'tasks')}/{primary_id}"
                _notify_provider_signoff(
                    repo,
                    pr,
                    primary_id,
                    reviewer,
                    token,
                    task_path=primary_path,
                    api_fn=api_fn,
                    is_land_maintainer_fn=is_land_maintainer_fn,
                    discord_webhook=discord_webhook,
                    discord_post_fn=discord_post_fn,
                )
            else:
                _set_state_label(repo, pr_number, "ready", token, api_fn=api_fn)
        return

    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        try:
            pr_number = int(str(inputs.get("pr_number") or "0").strip())
        except ValueError:
            return
        if pr_number <= 0:
            return
        code, pr = api_fn(f"repos/{repo}/pulls/{pr_number}", token)
        if code != 200 or not isinstance(pr, dict):
            return
        pr_state = str(pr.get("state") or "open").lower()
        if pr_state != "open" or pr.get("draft"):
            _set_state_label(repo, pr_number, None, token, api_fn=api_fn)
            return
        task_ids, pr_kind, roots, _ = _classify_pr(
            repo,
            pr_number,
            token,
            api_fn=api_fn,
            list_files_fn=list_files_fn,
            existing_tasks_fn=existing_tasks_fn,
        )
        rev_summary = evaluate_pr_reviews(
            repo,
            pr_number,
            token,
            api_fn=api_fn,
            is_maintainer_fn=is_maintainer_fn,
        )
        if rev_summary["available"] and rev_summary["changes_requested_by"]:
            _set_state_label(repo, pr_number, "waiting on author", token, api_fn=api_fn)
            return
        if rev_summary["available"] and rev_summary["approvers"]:
            if pr_kind == "new task" and task_ids:
                primary_id = task_ids[0]
                primary_path = f"{roots.get(primary_id, 'tasks')}/{primary_id}"
                _notify_provider_signoff(
                    repo,
                    pr,
                    primary_id,
                    rev_summary["approvers"][-1],
                    token,
                    task_path=primary_path,
                    api_fn=api_fn,
                    is_land_maintainer_fn=is_land_maintainer_fn,
                    discord_webhook=discord_webhook,
                    discord_post_fn=discord_post_fn,
                )
            else:
                _set_state_label(repo, pr_number, "ready", token, api_fn=api_fn)
            return
        if task_ids:
            _set_state_label(repo, pr_number, "waiting on reviewer", token, api_fn=api_fn)
        return

    if event_name == "workflow_run":
        wf = event.get("workflow_run") or {}
        conclusion = str(wf.get("conclusion") or "").lower()
        if conclusion == "cancelled":
            return
        wf_name = str(wf.get("name") or "").strip().lower()
        wf_sha = str(wf.get("head_sha") or "").strip()
        for pr in resolve_prs_fn(repo, wf, token):
            pr_number = int(pr.get("number") or 0)
            if pr_number <= 0:
                continue
            pr_head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
            if wf_sha and pr_head_sha and wf_sha != pr_head_sha:
                continue
            pr_state = str(pr.get("state") or "open").lower()
            if pr_state != "open":
                _set_state_label(repo, pr_number, None, token, api_fn=api_fn)
                continue
            task_ids, pr_kind, _, _ = _classify_pr(
                repo,
                pr_number,
                token,
                api_fn=api_fn,
                list_files_fn=list_files_fn,
                existing_tasks_fn=existing_tasks_fn,
            )
            current = {
                str(lbl.get("name", ""))
                for lbl in (pr.get("labels") or [])
                if isinstance(lbl, dict)
            }
            eff_conclusion = conclusion
            if wf_name == "proposal gate" and pr_kind == "new task":
                prop_ok, _ = pr_overview.evaluate_proposal_link(
                    repo,
                    str(pr.get("body") or ""),
                    pr_kind,
                    token,
                    api_fn=api_fn,
                )
                eff_conclusion = "success" if prop_ok else "failure"
            if not task_ids:
                if eff_conclusion in ("failure", "timed_out"):
                    labels_now = current or _current_labels(repo, pr_number, token, api_fn=api_fn)
                    if labels_now & {"waiting on provider", "ready"}:
                        _set_state_label(repo, pr_number, "waiting on author", token, api_fn=api_fn)
                continue
            if pr.get("draft"):
                _set_state_label(repo, pr_number, None, token, api_fn=api_fn)
                continue
            if eff_conclusion in ("failure", "timed_out"):
                _set_state_label(repo, pr_number, "waiting on author", token, api_fn=api_fn)
            elif eff_conclusion == "success":
                if pr_kind == "new task" and pr_head_sha and (current & {"waiting on provider", "ready"}):
                    confirmed = find_provider_confirmation(
                        repo,
                        pr_number,
                        pr_head_sha,
                        token,
                        api_fn=api_fn,
                        is_land_maintainer_fn=is_land_maintainer_fn,
                    )
                    if confirmed:
                        if "ready" not in current:
                            _set_state_label(repo, pr_number, "ready", token, api_fn=api_fn)
                    elif has_signoff_marker_for_sha(
                        repo,
                        pr_number,
                        pr_head_sha,
                        token,
                        api_fn=api_fn,
                        is_land_maintainer_fn=is_land_maintainer_fn,
                    ):
                        if "waiting on provider" not in current:
                            _set_state_label(repo, pr_number, "waiting on provider", token, api_fn=api_fn)
                    else:
                        _set_state_label(repo, pr_number, "waiting on reviewer", token, api_fn=api_fn)
                elif not (current & set(STATE_LABELS)):
                    _set_state_label(repo, pr_number, "waiting on reviewer", token, api_fn=api_fn)
        return


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        return 0
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    process_event(repo, event_name, event, token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
