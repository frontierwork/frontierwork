#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from common import scrub_secrets

AUTHOR_RE = re.compile(r"^\s*-\s*\*\*Author:\*\*\s*(.+?)\s*$", re.M)
EMAIL_LINE_RE = re.compile(r"^\s*-\s*\*\*Email:\*\*\s*(.+?)\s*$", re.M)
PLAIN_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PROPOSAL_PREFIX_RE = re.compile(r"^\[proposal\]\s*", re.I)


def extract_author_info(body: str) -> dict[str, str]:
    text = body or ""
    author_match = AUTHOR_RE.search(text)
    email_line = EMAIL_LINE_RE.search(text)
    author_name = author_match.group(1).strip() if author_match else ""
    author_email = ""
    if email_line:
        found = PLAIN_EMAIL_RE.search(email_line.group(1))
        if found:
            author_email = found.group(0).strip().lower()
    if author_name.lower() in ("n/a", "none", "unknown", "-"):
        author_name = ""
    return {"author_name": author_name, "author_email": author_email}


def slugify_proposal_title(title: str, max_len: int = 36) -> str:
    cleaned = PROPOSAL_PREFIX_RE.sub("", (title or "").strip()).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "task"


def is_configured(bridge_url: str | None = None, bridge_secret: str | None = None) -> bool:
    url = os.environ.get("GDRIVE_BRIDGE_URL", "") if bridge_url is None else bridge_url
    secret = os.environ.get("GDRIVE_BRIDGE_SECRET", "") if bridge_secret is None else bridge_secret
    return bool(url.strip() and secret.strip())


def _post_bridge(
    payload: dict,
    *,
    bridge_url: str | None = None,
    bridge_secret: str | None = None,
    opener=None,
    timeout: int = 30,
) -> dict:
    url = (os.environ.get("GDRIVE_BRIDGE_URL", "") if bridge_url is None else bridge_url).strip()
    secret = (os.environ.get("GDRIVE_BRIDGE_SECRET", "") if bridge_secret is None else bridge_secret).strip()
    if not url or not secret:
        return {"ok": False, "status": "disabled", "error": "bridge_not_configured"}

    body_dict = dict(payload)
    body_dict["secret"] = secret
    raw = json.dumps(body_dict).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "frontierwork-ci",
        },
        method="POST",
    )
    scrub_values = [url, secret, str(payload.get("author_email") or "")]
    call = opener or urllib.request.urlopen
    try:
        with call(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(text) if text.strip() else {}
        if not isinstance(parsed, dict):
            return {"ok": False, "status": "error", "error": "invalid_bridge_response"}
        return parsed
    except urllib.error.HTTPError as exc:
        detail = scrub_secrets(f"HTTP {exc.code}: {exc.reason}", scrub_values)
        return {"ok": False, "status": "error", "error": detail}
    except Exception as exc:
        detail = scrub_secrets(f"{type(exc).__name__}: {exc}", scrub_values)
        return {"ok": False, "status": "error", "error": detail}


def provision_intake_folder(
    *,
    issue_number: int,
    title: str,
    body: str,
    track: str,
    issue_url: str = "",
    engineer_emails: list[str] | None = None,
    bridge_url: str | None = None,
    bridge_secret: str | None = None,
    opener=None,
) -> dict:
    if not is_configured(bridge_url, bridge_secret):
        return {"ok": False, "status": "disabled"}
    info = extract_author_info(body)
    payload = {
        "action": "provision",
        "issue_number": int(issue_number),
        "title": PROPOSAL_PREFIX_RE.sub("", (title or "").strip()).strip() or f"Proposal #{issue_number}",
        "slug": slugify_proposal_title(title),
        "track": "track-a" if track == "track-a" else "track-b",
        "issue_url": issue_url,
        "author_name": info["author_name"],
        "author_email": info["author_email"],
        "engineer_emails": [e.strip() for e in (engineer_emails or []) if e and e.strip()],
    }
    return _post_bridge(
        payload,
        bridge_url=bridge_url,
        bridge_secret=bridge_secret,
        opener=opener,
    )


def revoke_intake_folder(
    issue_number: int,
    *,
    reason: str = "",
    bridge_url: str | None = None,
    bridge_secret: str | None = None,
    opener=None,
) -> dict:
    if not is_configured(bridge_url, bridge_secret):
        return {"ok": False, "status": "disabled"}
    payload = {
        "action": "revoke",
        "issue_number": int(issue_number),
        "reason": (reason or "").strip()[:240],
    }
    return _post_bridge(
        payload,
        bridge_url=bridge_url,
        bridge_secret=bridge_secret,
        opener=opener,
    )


def render_intake_approval_note(result: dict) -> str:
    if not isinstance(result, dict) or not result.get("ok"):
        return ""
    status = str(result.get("status") or "").strip().lower()
    folder_name = str(result.get("folder_name") or "").strip()
    folder_label = f"`{folder_name}`" if folder_name else "your task intake folder"
    if status in ("shared", "already_shared"):
        return (
            f"**Private Upload Folder:** Folder {folder_label} has been created and shared privately "
            "with your registered proposal email—please check your inbox for the direct Google Drive link "
            "and upload instructions."
        )
    if status == "waiting_gmail":
        return (
            f"**Private Upload Folder:** Folder {folder_label} is ready. Because your registered proposal "
            "email is not linked to a Google Account, we sent a short email asking you to reply with "
            "your Gmail address so access can be granted automatically."
        )
    if status == "no_email":
        return (
            f"**Private Upload Folder:** Folder {folder_label} is ready. Please DM your Gmail / Google "
            "Account email to a maintainer on Discord (or email `jeffzhizhouw@hkust-gz.edu.cn`) to receive "
            "private upload access."
        )
    return ""
