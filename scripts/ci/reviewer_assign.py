#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import gh_api, is_maintainer

SLOTS = frozenset({"domain", "technical", "final"})
DEFAULT_POOL_PATH = REPO_ROOT / ".github" / "reviewer-pool.yml"
HANDLE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")


def clean_handle(raw: str) -> str:
    text = (raw or "").strip().strip(",;:.()[]{}")
    if text.startswith("@"):
        text = text[1:]
    return text if HANDLE_RE.match(text) else ""


def parse_assign_args(tokens: list[str]) -> tuple[str, list[str]]:
    slot = ""
    rest = list(tokens or [])
    if rest and rest[0].lower() in SLOTS:
        slot = rest.pop(0).lower()
    targets: list[str] = []
    seen: set[str] = set()
    for tok in rest:
        if "=" in tok:
            continue
        handle = clean_handle(tok)
        if handle and handle.lower() not in seen:
            seen.add(handle.lower())
            targets.append(handle)
    return slot, targets


def _parse_inline_list(val: str) -> list[str]:
    inner = val.strip()
    if inner.startswith("[") and inner.endswith("]"):
        inner = inner[1:-1]
    out: list[str] = []
    for part in inner.split(","):
        handle = clean_handle(part.strip().strip("'\""))
        if handle:
            out.append(handle)
    return out


def load_reviewer_pool(path: Path = DEFAULT_POOL_PATH) -> dict:
    if not path.is_file():
        return {}
    pool: dict = {"by_domain": {}, "domain_backup": [], "technical": [], "final": []}
    section = ""
    subkey = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0 and ":" in stripped:
            key, val = stripped.split(":", 1)
            key = key.strip().lower()
            val = val.strip()
            subkey = ""
            if key in ("reviewers_by_domain", "reviewers_by_field"):
                section = "by_domain"
            elif key in ("reviewers_domain_backup", "domain_backup"):
                section = "domain_backup"
                if val:
                    pool["domain_backup"].extend(_parse_inline_list(val))
            elif key in ("reviewers_technical", "technical"):
                section = "technical"
                if val:
                    pool["technical"].extend(_parse_inline_list(val))
            elif key in ("reviewers_final", "final"):
                section = "final"
                if val:
                    pool["final"].extend(_parse_inline_list(val))
            else:
                section = ""
        elif section == "by_domain" and indent > 0 and ":" in stripped and not stripped.startswith("-"):
            key, val = stripped.split(":", 1)
            subkey = key.strip().lower()
            pool["by_domain"].setdefault(subkey, [])
            if val.strip():
                pool["by_domain"][subkey].extend(_parse_inline_list(val))
        elif stripped.startswith("-") and section:
            handle = clean_handle(stripped[1:].strip().strip("'\""))
            if not handle:
                continue
            if section == "by_domain" and subkey:
                pool["by_domain"].setdefault(subkey, []).append(handle)
            elif section in ("domain_backup", "technical", "final"):
                pool[section].append(handle)
    return pool


def _domain_candidates(pool: dict, domain_hint: str) -> list[str]:
    by_domain = pool.get("by_domain") or {}
    hint = (domain_hint or "").strip().lower()
    if hint:
        if hint in by_domain and by_domain[hint]:
            return list(by_domain[hint])
        slug = re.sub(r"[^a-z0-9]+", "-", hint).strip("-")
        if slug in by_domain and by_domain[slug]:
            return list(by_domain[slug])
        for key, members in by_domain.items():
            if members and (key in hint or key in slug or any(w in key for w in slug.split("-") if len(w) >= 4)):
                return list(members)
    if pool.get("domain_backup"):
        return list(pool["domain_backup"])
    return list(pool.get("technical") or [])


def _open_assigned_count(repo: str, login: str, token: str) -> int:
    q = urllib.parse.quote(login, safe="")
    code, items = gh_api(f"repos/{repo}/issues?state=open&assignee={q}&per_page=100", token)
    if code == 200 and isinstance(items, list):
        return len(items)
    return 999


def pick_from_pool(
    repo: str,
    *,
    slot: str = "domain",
    domain_hint: str = "",
    exclude: set[str] | None = None,
    token: str = "",
    pool_path: Path = DEFAULT_POOL_PATH,
) -> str:
    pool = load_reviewer_pool(pool_path)
    if not pool:
        return ""
    chosen_slot = slot or "domain"
    if chosen_slot == "technical":
        raw_candidates = list(pool.get("technical") or [])
    elif chosen_slot == "final":
        raw_candidates = list(pool.get("final") or [])
    else:
        raw_candidates = _domain_candidates(pool, domain_hint)
    blocked = {x.lower() for x in (exclude or set()) if x}
    deduped: list[str] = []
    seen: set[str] = set()
    for user in raw_candidates:
        low = user.lower()
        if low in blocked or low in seen:
            continue
        seen.add(low)
        if token and not is_maintainer(repo, user, token):
            continue
        deduped.append(user)
    if not deduped:
        return ""
    if not token or len(deduped) == 1:
        return deduped[0]
    scored = [(_open_assigned_count(repo, u, token), idx, u) for idx, u in enumerate(deduped)]
    scored.sort()
    return scored[0][2]


def get_current_assignees(repo: str, number: int, token: str) -> list[str]:
    code, issue = gh_api(f"repos/{repo}/issues/{number}", token)
    if code != 200 or not isinstance(issue, dict):
        return []
    out: list[str] = []
    for item in issue.get("assignees") or []:
        if isinstance(item, dict) and item.get("login"):
            out.append(str(item["login"]))
    return out


def assign_reviewers(
    repo: str,
    number: int,
    targets: list[str],
    *,
    is_pr: bool,
    author_login: str,
    slot: str,
    token: str,
) -> dict:
    eligible: list[str] = []
    rejected: list[str] = []
    for user in targets:
        if is_maintainer(repo, user, token):
            eligible.append(user)
        else:
            rejected.append(user)

    skipped_self: list[str] = []
    if eligible:
        gh_api(
            f"repos/{repo}/issues/{number}/assignees",
            token,
            method="POST",
            body={"assignees": eligible},
        )
        if is_pr:
            pr_reviewers: list[str] = []
            for user in eligible:
                if author_login and user.lower() == author_login.lower():
                    skipped_self.append(user)
                else:
                    pr_reviewers.append(user)
            if pr_reviewers:
                gh_api(
                    f"repos/{repo}/pulls/{number}/requested_reviewers",
                    token,
                    method="POST",
                    body={"reviewers": pr_reviewers},
                )

    current = get_current_assignees(repo, number, token)
    return {
        "assigned": eligible,
        "rejected": rejected,
        "skipped_self": skipped_self,
        "current_assignees": current,
        "slot": slot,
    }


def unassign_reviewers(
    repo: str,
    number: int,
    targets: list[str],
    *,
    is_pr: bool,
    token: str,
) -> dict:
    if targets:
        gh_api(
            f"repos/{repo}/issues/{number}/assignees",
            token,
            method="DELETE",
            body={"assignees": targets},
        )
        if is_pr:
            gh_api(
                f"repos/{repo}/pulls/{number}/requested_reviewers",
                token,
                method="DELETE",
                body={"reviewers": targets},
            )
    current = get_current_assignees(repo, number, token)
    return {
        "removed": list(targets),
        "current_assignees": current,
    }


def render_assign_comment(
    result: dict,
    *,
    is_pr: bool,
    actor: str,
    pool_missing: bool = False,
) -> str:
    slot = str(result.get("slot") or "").strip()
    slot_tag = f" (`{slot}` slot)" if slot else ""
    assigned = result.get("assigned") or []
    rejected = result.get("rejected") or []
    skipped_self = result.get("skipped_self") or []

    lines: list[str] = []
    if pool_missing and not assigned and not rejected:
        lines.append(
            "No `.github/reviewer-pool.yml` is configured yet (or no eligible unassigned candidate matched). "
            "Specify one or more eligible reviewers explicitly, for example `/assign @handle`."
        )
        return "\n".join(lines) + "\n"

    if assigned:
        mentions = ", ".join(f"@{u}" for u in assigned)
        if is_pr:
            lines.append(f"### Reviewer Assigned{slot_tag}")
            lines.append("")
            lines.append(f"Assigned {mentions} (by @{actor}).")
            lines.append("")
            lines.append(
                "Next steps: run `/review` for Harbor rubric checks, inspect the task files (`REVIEWING.md`), "
                "and submit a formal GitHub Review (`Approve` or `Request changes`)."
            )
        else:
            lines.append(f"### Proposal Reviewer Assigned{slot_tag}")
            lines.append("")
            lines.append(f"Assigned {mentions} (by @{actor}) for Stage 1 proposal review.")
            lines.append("")
            lines.append(
                "Please evaluate workflow authenticity, workspace coupling, and verifiability, ask any clarifying "
                "questions, and decide via `/approve` (or `/approve @engineer` for Track B) or `/decline <reason>` "
                "(use `/review` to re-run the automated pre-screen after updates)."
            )
    if skipped_self:
        who = ", ".join(f"@{u}" for u in skipped_self)
        lines.append("")
        lines.append(f"> Note: {who} was added as an Assignee, but GitHub does not allow requesting a PR review from the PR author.")
    if rejected:
        who = ", ".join(f"@{u}" for u in rejected)
        if lines:
            lines.append("")
        lines.append(
            f"⚠️ Could not assign {who}: reviewer commands require `write`, `maintain`, or `admin` repository access "
            "(add them to `@frontierwork/reviewers` first)."
        )
    return "\n".join(lines).strip() + "\n"


def render_unassign_comment(result: dict, *, actor: str) -> str:
    removed = result.get("removed") or []
    if not removed:
        return "Specify one or more handles to unassign, for example `/unassign @handle`.\n"
    who = ", ".join(f"@{u}" for u in removed)
    remaining = result.get("current_assignees") or []
    rem_text = ", ".join(f"@{u}" for u in remaining) if remaining else "none"
    return f"Unassigned {who} (by @{actor}). Current assignees: {rem_text}.\n"
