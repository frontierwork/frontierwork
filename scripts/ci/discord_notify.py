#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import USER_AGENT

DECISION_STYLES = {
    "Accept": ("🟢", 0x57F287),
    "Lean Accept": ("🟢", 0x57F287),
    "Approved": ("✅", 0x2ECC71),
    "Needs Clarification": ("🟡", 0xFEE75C),
    "Lean Reject": ("🟠", 0xE67E22),
    "Reject": ("🔴", 0xED4245),
    "Declined": ("⚪", 0x95A5A6),
    "Unavailable": ("⚠️", 0xF1C40F),
}


def _truncate(text: str, limit: int, preserve_newlines: bool = False) -> str:
    if preserve_newlines:
        lines = [" ".join(line.split()) for line in (text or "").splitlines() if line.strip()]
        clean = "\n".join(lines)
    else:
        clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 3)].rstrip() + "..."


def build_embed_payload(
    *,
    issue_number: int,
    title: str,
    url: str,
    decision: str,
    track: str,
    domain: str,
    summary: str,
    frontier_potential: str = "",
    author_fit: str = "",
    coi: str = "",
    assigned_reviewers: list[str] | None = None,
    highlights: list[str] | None = None,
    status_note: str = "",
    include_thread_name: bool = True,
) -> dict:
    emoji, color = DECISION_STYLES.get(decision, ("⚪", 0x95A5A6))
    track_label = {
        "track-a": "Track A (Independent Engineering)",
        "track-b": "Track B (Domain Expert Co-Creation)",
    }.get(track, track or "Unspecified")
    fields = [
        {"name": "Track", "value": _truncate(track_label, 1024), "inline": True},
        {"name": "Domain", "value": _truncate(domain or "Unclassified", 1024), "inline": True},
        {"name": "Review Signal", "value": f"{emoji} **{decision}**", "inline": True},
    ]
    if frontier_potential:
        fields.append({"name": "Frontier Potential", "value": _truncate(frontier_potential, 1024), "inline": True})
    if author_fit:
        fields.append({"name": "Author–Task Fit (Advisory)", "value": _truncate(author_fit, 1024), "inline": True})
    if coi:
        fields.append({"name": "COI (Advisory)", "value": _truncate(coi, 1024), "inline": True})
    if assigned_reviewers:
        who = ", ".join(f"@{u.lstrip('@')}" for u in assigned_reviewers if u)
        if who:
            fields.append({"name": "Assigned Reviewer", "value": _truncate(who, 1024), "inline": True})
    if summary:
        fields.append({"name": "Summary", "value": _truncate(summary, 1024), "inline": False})
    if highlights:
        bullet_text = "\n".join(f"- {item}" for item in highlights[:5] if item)
        if bullet_text:
            fields.append({"name": "Key Points / Clarifications", "value": _truncate(bullet_text, 1024, preserve_newlines=True), "inline": False})
    if track == "track-b":
        fields.append({
            "name": "Track B Maintainer Note",
            "value": "Private Supporting Files links live in the intake Google Sheet. Claim this thread to pair with the domain expert.",
            "inline": False,
        })
    if status_note:
        fields.append({"name": "Status Update", "value": _truncate(status_note, 1024), "inline": False})
    fields.append({"name": "GitHub Issue", "value": f"[Open Proposal #{issue_number}]({url})", "inline": False})

    embed = {
        "title": _truncate(f"#{issue_number} {title}", 256),
        "url": url,
        "color": color,
        "fields": fields,
    }
    payload: dict = {"embeds": [embed]}
    if include_thread_name:
        short_track = "Track B" if track == "track-b" else ("Track A" if track == "track-a" else "Proposal")
        thread_title = f"[#{issue_number}] {title} ({short_track})"
        payload["thread_name"] = _truncate(thread_title, 100)
    return payload


def _http_json(url: str, method: str, payload: dict, opener=None, timeout: int = 20) -> tuple[int, dict | None]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method=method,
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = {"message": raw}
        return exc.code, parsed


def _append_query(url: str, params: dict[str, str]) -> str:
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query))
    query.update(params)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment))


def send_or_update(
    webhook_url: str,
    *,
    issue_number: int,
    title: str,
    url: str,
    decision: str,
    track: str,
    domain: str,
    summary: str,
    frontier_potential: str = "",
    author_fit: str = "",
    coi: str = "",
    assigned_reviewers: list[str] | None = None,
    highlights: list[str] | None = None,
    status_note: str = "",
    message_id: str = "",
    thread_id: str = "",
    opener=None,
) -> dict[str, str]:
    base_url = (webhook_url or "").strip().split("?", 1)[0].rstrip("/")
    if not base_url:
        return {"message_id": message_id, "thread_id": thread_id, "skipped": "true"}

    if message_id:
        patch_payload = build_embed_payload(
            issue_number=issue_number,
            title=title,
            url=url,
            decision=decision,
            track=track,
            domain=domain,
            summary=summary,
            frontier_potential=frontier_potential,
            author_fit=author_fit,
            coi=coi,
            assigned_reviewers=assigned_reviewers,
            highlights=highlights,
            status_note=status_note,
            include_thread_name=False,
        )
        patch_url = f"{base_url}/messages/{urllib.parse.quote(message_id)}"
        if thread_id:
            patch_url = _append_query(patch_url, {"thread_id": thread_id})
        status, _ = _http_json(patch_url, "PATCH", patch_payload, opener=opener)
        if 200 <= status < 300:
            return {"message_id": message_id, "thread_id": thread_id}
        if status != 404:
            if thread_id:
                status2, _ = _http_json(
                    f"{base_url}/messages/{urllib.parse.quote(message_id)}",
                    "PATCH",
                    patch_payload,
                    opener=opener,
                )
                if 200 <= status2 < 300:
                    return {"message_id": message_id, "thread_id": ""}
            return {"message_id": message_id, "thread_id": thread_id, "error": f"patch_http_{status}"}

    post_url = _append_query(base_url, {"wait": "true"})
    forum_payload = build_embed_payload(
        issue_number=issue_number,
        title=title,
        url=url,
        decision=decision,
        track=track,
        domain=domain,
        summary=summary,
        frontier_potential=frontier_potential,
        author_fit=author_fit,
        coi=coi,
        assigned_reviewers=assigned_reviewers,
        highlights=highlights,
        status_note=status_note,
        include_thread_name=True,
    )
    status, data = _http_json(post_url, "POST", forum_payload, opener=opener)
    if status == 400 and isinstance(data, dict) and data.get("code") != 220001:
        text_payload = dict(forum_payload)
        text_payload.pop("thread_name", None)
        status, data = _http_json(post_url, "POST", text_payload, opener=opener)
        if 200 <= status < 300 and isinstance(data, dict):
            return {"message_id": str(data.get("id", "")), "thread_id": ""}
    if 200 <= status < 300 and isinstance(data, dict):
        msg_id = str(data.get("id", ""))
        ch_id = str(data.get("channel_id", ""))
        resolved_thread = ch_id if ch_id and ch_id == msg_id else ""
        return {"message_id": msg_id, "thread_id": resolved_thread}
    return {"message_id": "", "thread_id": "", "error": f"post_http_{status}"}


def build_provider_signoff_embed(
    *,
    pr_number: int,
    pr_title: str,
    pr_url: str,
    head_sha: str,
    task_id: str,
    reviewer: str,
    task_path: str = "",
    hf_browse_url: str = "",
    hf_pr_url: str = "",
    proposer: str = "",
) -> dict:
    shown_path = task_path or f"tasks/{task_id}"
    fields = [
        {"name": "Pull Request", "value": _truncate(f"[PR #{pr_number}]({pr_url}) — {pr_title}", 1024), "inline": False},
        {"name": "Commit (`head_sha`)", "value": f"`{head_sha}`", "inline": True},
        {"name": "Task / Approved By", "value": _truncate(f"`{shown_path}` · @{reviewer.lstrip('@')}", 1024), "inline": True},
    ]
    if proposer:
        fields.append({"name": "Provider / Proposer", "value": _truncate(proposer, 1024), "inline": True})
    if hf_browse_url:
        hf_val = f"[Browse HF Data]({hf_browse_url})"
        if hf_pr_url:
            hf_val += f" · [HF PR]({hf_pr_url})"
        fields.append({"name": "Hugging Face Data", "value": hf_val, "inline": False})
    checklist = "\n".join([
        "- Privacy & desensitization: no PII, credentials, API keys, or internal hostnames remain in Git or HF archives.",
        "- License & provenance: subtract-only desensitization is documented in `README.md` (`## Origin`) and all files are cleared for release.",
        "- Task fidelity: `instruction.md` and `tests/constraints.toml` accurately reflect the original work and acceptance criteria.",
    ])
    fields.append({"name": "Final Sign-Off Checklist", "value": _truncate(checklist, 1024, preserve_newlines=True), "inline": False})
    how_to = (
        f"Comment `/confirm` on [PR #{pr_number}]({pr_url}) to approve commit `{head_sha[:7]}` for landing. "
        "For Track B experts confirming in Discord, reply here and your paired maintainer will run `/confirm --by <provider_name>`. "
        "Any subsequent push invalidates confirmation."
    )
    fields.append({"name": "How to Confirm", "value": _truncate(how_to, 1024), "inline": False})
    return {
        "title": _truncate(f"Provider Final Sign-Off Requested — PR #{pr_number}", 256),
        "url": pr_url,
        "color": 0xF39C12,
        "fields": fields,
    }


def build_provider_confirmed_embed(
    *,
    pr_number: int,
    pr_url: str,
    head_sha: str,
    actor: str,
    delegate: str = "",
    task_id: str = "",
    task_path: str = "",
) -> dict:
    who = f"@{actor.lstrip('@')}"
    if delegate:
        who = f"{who} (on behalf of {delegate})"
    fields = [
        {"name": "Pull Request", "value": f"[PR #{pr_number}]({pr_url})", "inline": True},
        {"name": "Confirmed Commit", "value": f"`{head_sha}`", "inline": True},
        {"name": "Confirmed By", "value": _truncate(who, 1024), "inline": True},
    ]
    shown_path = task_path or (f"tasks/{task_id}" if task_id else "")
    if shown_path:
        fields.append({"name": "Task", "value": f"`{shown_path}`", "inline": True})
    fields.append({
        "name": "Next Step",
        "value": "State label switched to `ready`. Maintainers (`maintain`/`admin`) can run `/land --dry-run`, `/land`, or `/land --lite` on the PR.",
        "inline": False,
    })
    return {
        "title": _truncate(f"Provider Confirmed — PR #{pr_number} Ready to Land", 256),
        "url": pr_url,
        "color": 0x2ECC71,
        "fields": fields,
    }


def build_pr_landed_embed(
    *,
    pr_number: int,
    pr_title: str,
    pr_url: str,
    merge_sha: str,
    actor: str,
    task_id: str = "",
    task_path: str = "",
    release: str = "admitted",
    hf_status: str = "",
) -> dict:
    is_lite = release == "lite"
    status_text = "✅ **Merged / Lite (0 pts)**" if is_lite else "✅ **Merged / Admitted**"
    title_prefix = "Merged to Lite" if is_lite else "Merged & Admitted"
    shown_path = task_path or (f"{'lite' if is_lite else 'tasks'}/{task_id}" if task_id else "")
    fields = [
        {"name": "Pull Request", "value": _truncate(f"[PR #{pr_number}]({pr_url}) — {pr_title}", 1024), "inline": False},
        {"name": "Status", "value": status_text, "inline": True},
        {"name": "Merge Commit", "value": f"`{merge_sha[:12]}`" if merge_sha else "merged", "inline": True},
        {"name": "Landed By", "value": f"@{actor.lstrip('@')}", "inline": True},
    ]
    if shown_path:
        fields.append({"name": "Task", "value": f'`{shown_path}` (`release = "{release}"`)', "inline": True})
    if hf_status:
        fields.append({"name": "Hugging Face Data", "value": _truncate(hf_status, 1024), "inline": False})
    return {
        "title": _truncate(f"{title_prefix} — PR #{pr_number}", 256),
        "url": pr_url,
        "color": 0x57F287,
        "fields": fields,
    }


def build_pr_declined_embed(
    *,
    pr_number: int,
    pr_title: str,
    pr_url: str,
    actor: str,
    reason: str = "",
    task_id: str = "",
    proposal_status: str = "",
    hf_status: str = "",
) -> dict:
    fields = [
        {"name": "Pull Request", "value": _truncate(f"[PR #{pr_number}]({pr_url}) — {pr_title}", 1024), "inline": False},
        {"name": "Status", "value": "⚪ **Declined & Closed**", "inline": True},
        {"name": "Declined By", "value": f"@{actor.lstrip('@')}", "inline": True},
    ]
    if task_id:
        fields.append({"name": "Task", "value": f"`{task_id}`", "inline": True})
    if reason:
        fields.append({"name": "Reason", "value": _truncate(reason, 1024), "inline": False})
    if proposal_status:
        fields.append({"name": "Proposal Issue", "value": _truncate(proposal_status, 1024), "inline": False})
    if hf_status:
        fields.append({"name": "Hugging Face Data", "value": _truncate(hf_status, 1024), "inline": False})
    return {
        "title": _truncate(f"PR Declined — PR #{pr_number}", 256),
        "url": pr_url,
        "color": 0x95A5A6,
        "fields": fields,
    }


def post_thread_embed(
    webhook_url: str,
    *,
    thread_id: str,
    embed: dict,
    opener=None,
) -> dict[str, str]:
    base_url = (webhook_url or "").strip().split("?", 1)[0].rstrip("/")
    clean_thread = (thread_id or "").strip()
    if not base_url or not clean_thread:
        return {"message_id": "", "thread_id": clean_thread, "skipped": "true"}
    post_url = _append_query(base_url, {"wait": "true", "thread_id": clean_thread})
    try:
        status, data = _http_json(post_url, "POST", {"embeds": [embed]}, opener=opener)
    except Exception as exc:
        return {"message_id": "", "thread_id": clean_thread, "error": f"post_exc_{type(exc).__name__}"}
    if 200 <= status < 300 and isinstance(data, dict):
        return {"message_id": str(data.get("id", "")), "thread_id": clean_thread}
    return {"message_id": "", "thread_id": clean_thread, "error": f"post_http_{status}"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="discord_notify.py")
    parser.add_argument("--issue-number", type=int, required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--decision", required=True)
    parser.add_argument("--track", default="unknown")
    parser.add_argument("--domain", default="Unclassified")
    parser.add_argument("--summary", default="")
    parser.add_argument("--status-note", default="")
    parser.add_argument("--message-id", default="")
    parser.add_argument("--thread-id", default="")
    args = parser.parse_args(argv)
    result = send_or_update(
        os.environ.get("DISCORD_WEBHOOK_URL", ""),
        issue_number=args.issue_number,
        title=args.title,
        url=args.url,
        decision=args.decision,
        track=args.track,
        domain=args.domain,
        summary=args.summary,
        status_note=args.status_note,
        message_id=args.message_id,
        thread_id=args.thread_id,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
