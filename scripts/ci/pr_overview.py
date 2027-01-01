#!/usr/bin/env python3
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (
    STATE_LABELS,
    USER_AGENT,
    cancel_stale_rubric_runs,
    gh_api,
    resolve_workflow_run_prs,
    strip_markdown_blocks,
    upsert_sticky_comment,
)

OVERVIEW_MARKER = "<!-- frontierwork-pr-overview -->"
HF_ENDPOINT = "https://huggingface.co"
DEFAULT_HF_REPO = "frontierwork/frontierwork-data"
DEFAULT_HF_ADMIT_REPO = "frontierwork/frontierwork-reference"
RUNTIME_PARTS = frozenset({"environment/workspace", "tests/data"})
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TASK_ROOTS = ("tasks", "lite")
TASK_PATH_RE = re.compile(r"^(tasks|lite)/([a-z0-9][a-z0-9-]*)/")
SIBLING_READMIT_FILES = frozenset({"environment/Dockerfile", "admission.json"})
ISSUE_REF_RE = re.compile(r"(?:https://github\.com/[^/\s]+/[^/\s]+/issues/|#)(\d+)\b")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
PROPOSAL_DECL_RE = re.compile(
    r"(?im)^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?Proposal(?:[ \t]+(?:issue|link|id|number))?(?:\*\*)?"
    r"(?:[ \t]*\([^)\n]*\))?(?:\*\*)?[ \t]*:[ \t]*(?:\*\*)?[ \t]*`?"
    r"(?:"
    r"\[[^\]\n]*\]\(https://github\.com/([^/\s)]+/[^/\s)]+)/issues/(\d+)\)"
    r"|(?:issue[ \t]+)?(?:https://github\.com/([^/\s`)\]]+/[^/\s`)\]]+)/issues/|#)(\d+)\b"
    r")"
)
HF_PR_RE = re.compile(r"\b(refs/pr/(\d+))\b")
HF_DISCUSSION_URL_RE = re.compile(r"https://huggingface\.co/datasets/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/discussions/(\d+)\b")
HF_REPO_RE = re.compile(r"(?:--repo\s+|dataset[^:\n]*:\s*`?|https://huggingface\.co/datasets/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")


def _fetch_file_strict(repo: str, path: str, ref: str, token: str, *, api_fn=None) -> tuple[str, str | None, str]:
    call = api_fn or gh_api
    encoded = urllib.parse.quote(path, safe="/")
    code, data = call(f"repos/{repo}/contents/{encoded}?ref={urllib.parse.quote(ref)}", token)
    if code == 404:
        return "missing", None, ""
    if code != 200 or not isinstance(data, dict):
        return "error", None, f"GitHub API HTTP {code} fetching `{path}` at `{ref[:7]}`"
    content = data.get("content")
    if not isinstance(content, str):
        return "error", None, f"Missing base64 content for `{path}` at `{ref[:7]}`"
    try:
        return "ok", base64.b64decode(content).decode("utf-8", errors="replace"), ""
    except Exception as exc:
        return "error", None, f"Failed to decode `{path}` ({type(exc).__name__})"


def _fetch_file(repo: str, path: str, ref: str, token: str, *, api_fn=None) -> str | None:
    status, text, _ = _fetch_file_strict(repo, path, ref, token, api_fn=api_fn)
    return text if status == "ok" else None


def _list_pr_files_strict(repo: str, pr_number: int, token: str, *, api_fn=None) -> tuple[list[dict], str]:
    call = api_fn or gh_api
    found: list[dict] = []
    page = 1
    while page <= 10:
        code, items = call(f"repos/{repo}/pulls/{pr_number}/files?per_page=100&page={page}", token)
        if code != 200 or not isinstance(items, list):
            return [], f"GitHub API HTTP {code} listing files for PR #{pr_number}"
        if not items:
            break
        found.extend(x for x in items if isinstance(x, dict))
        if len(items) < 100:
            break
        page += 1
    return found, ""


def _list_pr_files(repo: str, pr_number: int, token: str, *, api_fn=None) -> list[dict]:
    files, _ = _list_pr_files_strict(repo, pr_number, token, api_fn=api_fn)
    return files


def parse_task_path(filename: str) -> tuple[str, str, str] | None:
    match = TASK_PATH_RE.match(filename or "")
    if not match:
        return None
    root, tid = match.group(1), match.group(2)
    return root, tid, filename[match.end() :]


def existing_task_roots_on_base(base_root: Path = REPO_ROOT) -> dict[str, str]:
    found: dict[str, str] = {}
    for root_name in TASK_ROOTS:
        tasks_dir = base_root / root_name
        if not tasks_dir.is_dir():
            continue
        for p in sorted(tasks_dir.iterdir()):
            if p.is_dir() and (p / "task.toml").is_file() and p.name not in found:
                found[p.name] = root_name
    return found


def existing_tasks_on_base(base_root: Path = REPO_ROOT) -> set[str]:
    return set(existing_task_roots_on_base(base_root))


def task_roots_in_files(files: list[dict]) -> dict[str, str]:
    active: dict[str, str] = {}
    fallback: dict[str, str] = {}
    for item in files:
        parsed = parse_task_path(str(item.get("filename") or ""))
        if not parsed:
            continue
        root, tid, _ = parsed
        status = str(item.get("status") or "")
        if status == "removed":
            fallback.setdefault(tid, root)
        else:
            active[tid] = root
    for tid, root in fallback.items():
        active.setdefault(tid, root)
    return active


def classify_pr(files: list[dict], *, existing_tasks: set[str] | None = None) -> tuple[list[str], str, list[str]]:
    task_ids: set[str] = set()
    non_task = False
    added_task_toml: set[str] = set()
    removed_task_toml: set[str] = set()
    new_task_dirs: set[str] = set()
    for item in files:
        filename = str(item.get("filename") or "")
        status = str(item.get("status") or "")
        parsed = parse_task_path(filename)
        if parsed:
            _, tid, rel = parsed
            task_ids.add(tid)
            if rel == "task.toml" and status == "added":
                added_task_toml.add(tid)
            elif rel == "task.toml" and status == "removed":
                removed_task_toml.add(tid)
            if existing_tasks is not None and tid not in existing_tasks:
                new_task_dirs.add(tid)
        else:
            non_task = True
    sorted_tasks = sorted(task_ids)
    if not sorted_tasks:
        return [], "tooling/ci", ["tooling/ci"]
    has_new = bool(new_task_dirs) if existing_tasks is not None else bool(added_task_toml - removed_task_toml)
    if has_new:
        labels = ["new task"]
        if non_task:
            labels.append("tooling/ci")
        return sorted_tasks, "new task", labels
    labels = ["task fix"]
    if non_task:
        labels.append("tooling/ci")
    return sorted_tasks, "task fix", labels


def split_new_and_sibling_tasks(
    files: list[dict],
    task_ids: list[str],
    existing_tasks: set[str] | None,
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    added_toml: set[str] = set()
    removed_toml: set[str] = set()
    per_task_entries: dict[str, list[tuple[str, str]]] = {}
    for item in files:
        filename = str(item.get("filename") or "")
        status = str(item.get("status") or "")
        parsed = parse_task_path(filename)
        if not parsed:
            continue
        _, tid, rel = parsed
        per_task_entries.setdefault(tid, []).append((rel, status))
        if rel == "task.toml" and status == "added":
            added_toml.add(tid)
        elif rel == "task.toml" and status == "removed":
            removed_toml.add(tid)

    if existing_tasks is None:
        fresh = added_toml - removed_toml
        new_ids = [tid for tid in task_ids if tid in fresh] if fresh else list(task_ids)
    else:
        new_ids = [tid for tid in task_ids if tid not in existing_tasks]
        if not new_ids:
            new_ids = list(task_ids)

    new_set = set(new_ids)
    sibling_ids = [tid for tid in task_ids if tid not in new_set]
    disallowed: dict[str, list[str]] = {}
    for tid in sibling_ids:
        bad = sorted({
            rel
            for rel, status in per_task_entries.get(tid, [])
            if rel not in SIBLING_READMIT_FILES or status == "removed"
        })
        if bad:
            disallowed[tid] = bad
    return new_ids, sibling_ids, disallowed


def extract_proposal_issue_numbers(pr_body: str, *, repo: str = "") -> list[int]:
    cleaned = HTML_COMMENT_RE.sub("", strip_markdown_blocks(pr_body or ""))
    nums: list[int] = []
    expected_repo = repo.strip().lower()
    for match in PROPOSAL_DECL_RE.finditer(cleaned):
        url_repo = (match.group(1) or match.group(3) or "").strip().lower()
        raw_num = match.group(2) or match.group(4)
        if not raw_num:
            continue
        if url_repo and expected_repo and url_repo != expected_repo:
            continue
        num = int(raw_num)
        if num not in nums:
            nums.append(num)
    return nums


def evaluate_proposal_link(
    repo: str,
    pr_body: str,
    pr_kind: str,
    token: str,
    *,
    api_fn=None,
) -> tuple[bool, str]:
    call = api_fn or gh_api
    if pr_kind == "new task":
        nums = extract_proposal_issue_numbers(pr_body, repo=repo)
        if not nums:
            return False, "❌ Blocked: missing `Proposal: #<issue>` reference in PR description"
        approved: list[int] = []
        for num in nums[:8]:
            code, issue = call(f"repos/{repo}/issues/{num}", token)
            if code != 200 or not isinstance(issue, dict) or issue.get("pull_request"):
                return False, f"❌ Blocked: declared proposal `#{num}` is not an approved `task-proposal` (`proposal:accepted`)"
            labels = {str(lbl.get("name", "")).lower() for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
            if "proposal:closed" in labels:
                return False, f"❌ Blocked: linked proposal `#{num}` is closed (`proposal:closed`)"
            if "proposal:accepted" not in labels:
                if "task-proposal" in labels:
                    return False, f"❌ Blocked: linked proposal `#{num}` is not labeled `proposal:accepted` yet"
                return False, f"❌ Blocked: declared issue `#{num}` is not an approved `task-proposal` (`proposal:accepted`)"
            approved.append(num)
        return True, f"✅ Approved proposal `#{approved[0]}` (`proposal:accepted`)"

    nums = extract_proposal_issue_numbers(pr_body, repo=repo)
    if not nums:
        cleaned = HTML_COMMENT_RE.sub("", strip_markdown_blocks(pr_body or ""))
        for match in ISSUE_REF_RE.finditer(cleaned):
            num = int(match.group(1))
            if num not in nums:
                nums.append(num)
    if not nums:
        return True, "— (not required for non-task PR)"
    for num in nums[:8]:
        code, issue = call(f"repos/{repo}/issues/{num}", token)
        if code != 200 or not isinstance(issue, dict) or issue.get("pull_request"):
            continue
        return True, f"✅ Linked issue `#{num}`"
    return True, "—"


def find_linked_proposal(repo: str, pr_body: str, token: str, *, api_fn=None) -> dict | None:
    call = api_fn or gh_api
    nums = extract_proposal_issue_numbers(pr_body, repo=repo)
    fallback: dict | None = None
    for num in nums[:8]:
        code, issue = call(f"repos/{repo}/issues/{num}", token)
        if code != 200 or not isinstance(issue, dict) or issue.get("pull_request"):
            continue
        labels = {str(lbl.get("name", "")).lower() for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
        if "proposal:accepted" in labels and "proposal:closed" not in labels:
            return issue
        if "task-proposal" in labels and fallback is None:
            fallback = issue
    return fallback


def check_proposal_link(repo: str, pr_body: str, pr_kind: str, token: str) -> str:
    _, msg = evaluate_proposal_link(repo, pr_body, pr_kind, token)
    return msg


def parse_hf_reference(pr_body: str) -> tuple[str, str, int | None]:
    cleaned = strip_markdown_blocks(pr_body or "")
    rev_match = HF_PR_RE.search(cleaned)
    disc_match = HF_DISCUSSION_URL_RE.search(cleaned)
    repo_match = HF_REPO_RE.search(cleaned)
    hf_repo = DEFAULT_HF_REPO
    hf_rev = "main"
    pr_num: int | None = None
    if rev_match:
        hf_rev = rev_match.group(1)
        pr_num = int(rev_match.group(2))
        if disc_match:
            cand = disc_match.group(1).strip("`.,)")
            if cand != "frontierwork/frontierwork" and not cand.startswith("<"):
                hf_repo = cand
    elif disc_match:
        cand = disc_match.group(1).strip("`.,)")
        if cand != "frontierwork/frontierwork" and not cand.startswith("<"):
            hf_repo = cand
        pr_num = int(disc_match.group(2))
        hf_rev = f"refs/pr/{pr_num}"
    elif repo_match:
        cand = repo_match.group(1).strip("`.,)")
        if cand != "frontierwork/frontierwork" and not cand.startswith("<"):
            hf_repo = cand
    return hf_repo, hf_rev, pr_num


EXPLICIT_REPO_PR_RE = re.compile(
    r"(frontierwork/frontierwork-(?:data|reference))(?:(?!frontierwork/frontierwork-)[^\n]){0,140}?(?:refs/pr/|/discussions/)(\d+)\b"
)

def _strip_comments_and_blocks(text: str) -> str:
    return HTML_COMMENT_RE.sub("", strip_markdown_blocks(text or ""))


def parse_hf_references(pr_body: str) -> dict:
    cleaned = _strip_comments_and_blocks(pr_body or "")
    rt_nums: list[int] = []
    ad_nums: list[int] = []
    for match in EXPLICIT_REPO_PR_RE.finditer(cleaned):
        repo_name = match.group(1)
        num = int(match.group(2))
        if repo_name == DEFAULT_HF_REPO and num not in rt_nums:
            rt_nums.append(num)
        elif repo_name == DEFAULT_HF_ADMIT_REPO and num not in ad_nums:
            ad_nums.append(num)
    if len(rt_nums) > 1 or len(ad_nums) > 1:
        return {
            "mode": "error",
            "error": f"Conflicting duplicate HF PR references in PR body (runtime={rt_nums}, reference={ad_nums})",
            "runtime": {"repo": DEFAULT_HF_REPO, "rev": "main", "pr_num": None},
            "admit": None,
        }
    rt_ref = {"repo": DEFAULT_HF_REPO, "rev": f"refs/pr/{rt_nums[0]}", "pr_num": rt_nums[0]} if rt_nums else None
    ad_ref = {"repo": DEFAULT_HF_ADMIT_REPO, "rev": f"refs/pr/{ad_nums[0]}", "pr_num": ad_nums[0]} if ad_nums else None
    if ad_ref is not None:
        return {
            "mode": "dual",
            "runtime": rt_ref or {"repo": DEFAULT_HF_REPO, "rev": "main", "pr_num": None},
            "admit": ad_ref,
        }
    if rt_ref is not None:
        return {
            "mode": "single",
            "runtime": rt_ref,
            "admit": None,
        }
    hf_repo, hf_rev, pr_num = parse_hf_reference(cleaned)
    return {
        "mode": "single",
        "runtime": {"repo": hf_repo, "rev": hf_rev, "pr_num": pr_num},
        "admit": None,
    }


def required_tiers(data_json: dict) -> tuple[bool, bool]:
    parts = data_json.get("parts") if isinstance(data_json, dict) else None
    if not isinstance(parts, dict):
        return False, False
    has_rt = any(rel in RUNTIME_PARTS for rel in parts)
    has_ad = any(rel not in RUNTIME_PARTS for rel in parts)
    return has_rt, has_ad


def hf_binding_digest(
    runtime_remote: dict | None,
    admit_remote: dict | None = None,
    *,
    runtime_repo: str = DEFAULT_HF_REPO,
    admit_repo: str = DEFAULT_HF_ADMIT_REPO,
) -> str:
    rt_sha = ""
    ad_sha = ""
    if isinstance(runtime_remote, dict):
        arcs = runtime_remote.get("archives") or {}
        rt_sha = str(((arcs.get("runtime.tar.zst") or {}).get("sha256")) or "")
        if admit_remote is None:
            ad_sha = str(((arcs.get("admit.tar.zst") or {}).get("sha256")) or "")
    if isinstance(admit_remote, dict):
        arcs = admit_remote.get("archives") or {}
        ad_sha = str(((arcs.get("admit.tar.zst") or {}).get("sha256")) or "")
    if not rt_sha and not ad_sha:
        return ""
    payload = {
        "runtime_repo": runtime_repo if rt_sha else "",
        "runtime_sha256": rt_sha,
        "admit_repo": (admit_repo if admit_remote is not None else runtime_repo) if ad_sha else "",
        "admit_sha256": ad_sha,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def hf_browse_url(hf_repo: str, hf_rev: str, task_id: str) -> str:
    encoded_rev = urllib.parse.quote(hf_rev, safe="")
    return f"{HF_ENDPOINT}/datasets/{hf_repo}/tree/{encoded_rev}/{task_id}"


def hf_pr_discussion_url(hf_repo: str, pr_num: int | None) -> str:
    if pr_num is None or pr_num <= 0:
        return ""
    return f"{HF_ENDPOINT}/datasets/{hf_repo}/discussions/{pr_num}"


def _validate_manifest_archives(remote: dict, expected_parts: dict, *, tier: str) -> str:
    if remote.get("format") != 1:
        return f"unsupported manifest format `{remote.get('format')}`"
    archives = remote.get("archives")
    if not isinstance(archives, dict) or not archives:
        return "missing non-empty `archives` object"
    rt_expected = sorted(rel for rel in expected_parts if rel in RUNTIME_PARTS)
    ad_expected = sorted(rel for rel in expected_parts if rel not in RUNTIME_PARTS)
    required_arcs: list[tuple[str, list[str]]] = []
    if rt_expected:
        required_arcs.append(("runtime.tar.zst", rt_expected))
    if ad_expected:
        required_arcs.append(("admit.tar.zst", ad_expected))
    if tier == "admit":
        if remote.get("tier") != "admit":
            return f"manifest tier is `{remote.get('tier')}`, expected `admit`"
        if set(archives.keys()) != {"admit.tar.zst"}:
            return f"admit manifest archives must be `['admit.tar.zst']`, got `{sorted(archives)}`"
    elif tier == "runtime":
        if remote.get("tier") not in (None, "runtime"):
            return f"manifest tier is `{remote.get('tier')}`, expected `runtime`"
        if remote.get("tier") == "runtime" and set(archives.keys()) != {"runtime.tar.zst"}:
            return f"runtime manifest archives must be `['runtime.tar.zst']`, got `{sorted(archives)}`"
    for arc, exp_parts in required_arcs:
        meta = archives.get(arc)
        if not isinstance(meta, dict):
            return f"missing archive entry `{arc}`"
        if not SHA256_RE.match(str(meta.get("sha256") or "")):
            return f"missing or invalid sha256 for `{arc}`"
        raw_bytes = meta.get("bytes")
        if not isinstance(raw_bytes, int) or isinstance(raw_bytes, bool) or raw_bytes <= 0:
            return f"missing or non-positive bytes for `{arc}`"
        declared = meta.get("parts")
        if not isinstance(declared, list) or sorted(declared) != exp_parts:
            return f"archive `{arc}` parts `{declared}` do not match expected `{exp_parts}`"
    return ""


class _SafeHeadRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        old_parts = urllib.parse.urlsplit(req.full_url)
        new_parts = urllib.parse.urlsplit(resolved)
        same_origin = (
            old_parts.scheme.lower() == new_parts.scheme.lower()
            and old_parts.netloc.lower() == new_parts.netloc.lower()
        )
        new_headers = {
            k: v for k, v in req.header_items()
            if k.lower() != "host" and (same_origin or k.lower() != "authorization")
        }
        return urllib.request.Request(resolved, headers=new_headers, method=req.get_method())


def _safe_head_open(req, timeout=20):
    return urllib.request.build_opener(_SafeHeadRedirectHandler()).open(req, timeout=timeout)


def _verify_hf_archive_blobs(
    task_id: str,
    remote: dict,
    expected_parts: dict,
    hf_repo: str,
    hf_rev: str,
    hf_token: str,
    *,
    opener=None,
) -> tuple[bool, str]:
    archives = remote.get("archives") or {}
    needed = []
    if any(rel in RUNTIME_PARTS for rel in expected_parts):
        needed.append("runtime.tar.zst")
    if any(rel not in RUNTIME_PARTS for rel in expected_parts):
        needed.append("admit.tar.zst")
    open_fn = opener if opener is not None else _safe_head_open
    headers = {"User-Agent": USER_AGENT, "Cache-Control": "no-cache"}
    if hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"
    for arc in needed:
        expected_bytes = int((archives.get(arc) or {}).get("bytes") or 0)
        url = f"{HF_ENDPOINT}/datasets/{hf_repo}/resolve/{urllib.parse.quote(hf_rev, safe='')}/{task_id}/{arc}"
        req = urllib.request.Request(url, headers=headers, method="HEAD")
        try:
            with open_fn(req, timeout=20) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    return False, f"❌ Archive `{arc}` returned HTTP {status} at `{hf_repo}` @ `{hf_rev}`"
                resp_headers = getattr(resp, "headers", None) or {}
                cl = resp_headers.get("Content-Length") if hasattr(resp_headers, "get") else None
                if cl is None or not str(cl).strip().isdigit():
                    return (
                        False,
                        f"❌ Archive `{arc}` missing valid Content-Length at `{hf_repo}` @ `{hf_rev}` ({cl!r})",
                    )
                if int(str(cl).strip()) != expected_bytes:
                    return (
                        False,
                        f"❌ Archive `{arc}` byte size mismatch at `{hf_repo}` @ `{hf_rev}` ({int(str(cl).strip())} != {expected_bytes})",
                    )
        except urllib.error.HTTPError as exc:
            return False, f"❌ Archive `{arc}` not accessible at `{hf_repo}` @ `{hf_rev}` (HTTP {exc.code})"
        except Exception as exc:
            return False, f"❌ Could not verify archive `{arc}` at `{hf_repo}` @ `{hf_rev}` ({type(exc).__name__})"
    return True, ""


def verify_hf_manifest(
    task_id: str,
    data_json: dict,
    hf_repo: str,
    hf_rev: str,
    hf_token: str,
    *,
    tier: str = "both",
    verify_blobs: bool = False,
    opener=None,
) -> tuple[bool, str, dict | None]:
    url = f"{HF_ENDPOINT}/datasets/{hf_repo}/resolve/{urllib.parse.quote(hf_rev, safe='')}/{task_id}/manifest.json"
    headers = {"User-Agent": USER_AGENT, "Cache-Control": "no-cache"}
    if hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    open_fn = opener if opener is not None else _safe_head_open
    try:
        with open_fn(req, timeout=20) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return False, f"⚠️ Unexpected HTTP {status} from `{hf_repo}` @ `{hf_rev}`", None
            remote = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403) and not hf_token:
            return False, f"⚪ Skipped (`{hf_repo}` @ `{hf_rev}` requires `HF_TOKEN`)", None
        return (
            False,
            f"⚠️ Not found at `{hf_repo}` @ `{hf_rev}` (HTTP {exc.code}; verify `skills/sync-data/sync.py push` or share `.tar.zst` with reviewer)",
            None,
        )
    except Exception as exc:
        return False, f"⚠️ Remote check skipped ({type(exc).__name__})", None

    local_parts = data_json.get("parts")
    remote_parts = remote.get("parts") if isinstance(remote, dict) else None
    if not isinstance(local_parts, dict) or not local_parts:
        return False, f"❌ Malformed local `data.json` (missing non-empty `parts`)", None
    if not isinstance(remote_parts, dict) or not remote_parts:
        return False, f"❌ Malformed `manifest.json` at `{hf_repo}` @ `{hf_rev}`", None

    if tier == "runtime":
        expected_parts = {rel: entry for rel, entry in local_parts.items() if rel in RUNTIME_PARTS}
    elif tier == "admit":
        expected_parts = {rel: entry for rel, entry in local_parts.items() if rel not in RUNTIME_PARTS}
    else:
        expected_parts = local_parts

    if not expected_parts:
        return False, f"❌ Local `data.json` has no parts for tier `{tier}`", remote

    legacy_combined_runtime = tier == "runtime" and remote.get("tier") is None
    if not legacy_combined_runtime and set(expected_parts) != set(remote_parts):
        missing = sorted(set(expected_parts) - set(remote_parts))
        extra = sorted(set(remote_parts) - set(expected_parts))
        diff_bits = []
        if missing:
            diff_bits.append("missing: " + ", ".join(missing[:4]))
        if extra:
            diff_bits.append("extra: " + ", ".join(extra[:4]))
        return False, f"❌ Part set mismatch at `{hf_repo}` @ `{hf_rev}` ({'; '.join(diff_bits)})", remote

    mismatches = [
        rel
        for rel, entry in sorted(expected_parts.items())
        if not isinstance(entry, dict)
        or not isinstance(remote_parts.get(rel), dict)
        or remote_parts[rel].get("sha256") != entry.get("sha256")
        or not entry.get("sha256")
    ]
    if mismatches:
        return False, f"❌ SHA-256 mismatch at `{hf_repo}` @ `{hf_rev}` for: {', '.join(mismatches[:4])}", remote

    if remote.get("task_id") != task_id:
        return False, f"❌ Task ID mismatch at `{hf_repo}` @ `{hf_rev}` (`{remote.get('task_id')}` != `{task_id}`)", remote

    arc_err = _validate_manifest_archives(remote, expected_parts, tier=tier)
    if arc_err:
        return False, f"❌ Malformed `manifest.json` at `{hf_repo}` @ `{hf_rev}` ({arc_err})", remote
    if verify_blobs:
        blob_ok, blob_err = _verify_hf_archive_blobs(
            task_id, remote, expected_parts, hf_repo, hf_rev, hf_token, opener=opener
        )
        if not blob_ok:
            return False, blob_err, remote
    archives = remote.get("archives") or {}
    if tier == "runtime":
        rt_mb = (archives.get("runtime.tar.zst") or {}).get("bytes", 0) / (1024 * 1024)
        return True, f"✅ Verified runtime at `{hf_repo}` @ `{hf_rev}` (`runtime` {rt_mb:.1f} MiB)", remote
    if tier == "admit":
        ad_mb = (archives.get("admit.tar.zst") or {}).get("bytes", 0) / (1024 * 1024)
        return True, f"✅ Verified reference at `{hf_repo}` @ `{hf_rev}` (`admit` {ad_mb:.1f} MiB)", remote
    rt_mb = (archives.get("runtime.tar.zst") or {}).get("bytes", 0) / (1024 * 1024)
    ad_mb = (archives.get("admit.tar.zst") or {}).get("bytes", 0) / (1024 * 1024)
    return True, f"✅ Verified at `{hf_repo}` @ `{hf_rev}` (`runtime` {rt_mb:.1f} MiB, `admit` {ad_mb:.1f} MiB)", remote


def verify_hf_dual_manifests(
    task_id: str,
    data_json: dict,
    pr_body: str,
    hf_token: str,
    *,
    force_main: bool = False,
    verify_blobs: bool = False,
    opener=None,
) -> tuple[bool, str, dict]:
    need_rt, need_ad = required_tiers(data_json)
    if force_main:
        msgs = []
        rt_rem = None
        ad_rem = None
        all_ok = True
        if need_rt:
            ok_rt, msg_rt, rt_rem = verify_hf_manifest(
                task_id, data_json, DEFAULT_HF_REPO, "main", hf_token,
                tier="runtime", verify_blobs=verify_blobs, opener=opener
            )
            all_ok = all_ok and ok_rt
            msgs.append(msg_rt)
            if not ok_rt and rt_rem is None:
                return False, msg_rt, {"mode": "dual" if need_ad else "single", "runtime": None, "admit": None, "binding": ""}
        if need_ad:
            ok_ad, msg_ad, ad_rem = verify_hf_manifest(
                task_id, data_json, DEFAULT_HF_ADMIT_REPO, "main", hf_token,
                tier="admit", verify_blobs=verify_blobs, opener=opener
            )
            all_ok = all_ok and ok_ad
            msgs.append(msg_ad)
        return all_ok, " · ".join(msgs), {
            "mode": "dual" if need_ad else "single",
            "runtime": rt_rem,
            "admit": ad_rem,
            "binding": hf_binding_digest(rt_rem, ad_rem) if all_ok else "",
        }

    refs = parse_hf_references(pr_body)
    if refs["mode"] == "error":
        return False, f"❌ {refs['error']}", {"mode": "error", "runtime": None, "admit": None, "binding": ""}
    if refs["mode"] == "dual":
        msgs = []
        rt_rem = None
        ad_rem = None
        all_ok = True
        if need_rt:
            rt = refs["runtime"]
            ok_rt, msg_rt, rt_rem = verify_hf_manifest(
                task_id, data_json, rt["repo"], rt["rev"], hf_token,
                tier="runtime", verify_blobs=verify_blobs, opener=opener
            )
            all_ok = all_ok and ok_rt
            msgs.append(msg_rt)
        if need_ad:
            ad = refs["admit"]
            ok_ad, msg_ad, ad_rem = verify_hf_manifest(
                task_id, data_json, ad["repo"], ad["rev"], hf_token,
                tier="admit", verify_blobs=verify_blobs, opener=opener
            )
            all_ok = all_ok and ok_ad
            msgs.append(msg_ad)
        return all_ok, " · ".join(msgs), {
            "mode": "dual",
            "runtime": rt_rem,
            "admit": ad_rem,
            "binding": hf_binding_digest(rt_rem, ad_rem) if all_ok else "",
        }

    rt = refs["runtime"]
    if rt["repo"] == DEFAULT_HF_REPO and need_ad:
        ok_rt, msg_rt, rt_rem = verify_hf_manifest(
            task_id, data_json, rt["repo"], rt["rev"], hf_token,
            tier="runtime", verify_blobs=verify_blobs, opener=opener
        )
        if isinstance(rt_rem, dict) and rt_rem.get("tier") == "runtime":
            ok_ad, msg_ad, ad_rem = verify_hf_manifest(
                task_id, data_json, DEFAULT_HF_ADMIT_REPO, "main", hf_token,
                tier="admit", verify_blobs=verify_blobs, opener=opener
            )
            all_ok = ok_rt and ok_ad
            return all_ok, f"{msg_rt} · {msg_ad}", {
                "mode": "dual",
                "runtime": rt_rem,
                "admit": ad_rem,
                "binding": hf_binding_digest(rt_rem, ad_rem) if all_ok else "",
            }
    ok, msg, rem = verify_hf_manifest(
        task_id, data_json, rt["repo"], rt["rev"], hf_token,
        tier="both", verify_blobs=verify_blobs, opener=opener
    )
    return ok, msg, {
        "mode": "single",
        "runtime": rem,
        "admit": None,
        "binding": hf_binding_digest(rem, runtime_repo=rt["repo"]) if ok else "",
    }


def check_hf_manifest(task_id: str, data_json: dict, pr_body: str, hf_token: str, opener=None) -> str:
    _, msg, _ = verify_hf_dual_manifests(task_id, data_json, pr_body, hf_token, opener=opener)
    return msg


def _row_has_data_json(row: dict) -> bool:
    if "has_data_json" in row:
        return bool(row["has_data_json"])
    status = str(row.get("data_status") or "")
    return bool(status) and "Missing `data.json`" not in status


def render_overview_markdown(
    *,
    pr_kind: str,
    head_sha: str,
    proposal_status: str,
    task_rows: list[dict],
    proposal_ok: bool = True,
) -> str:
    lines = [
        OVERVIEW_MARKER,
        "### FrontierWork PR Overview",
        "",
        f"**Kind**: `{pr_kind}` · **Commit**: `{head_sha[:7]}` · **Proposal**: {proposal_status}",
        "",
    ]
    if pr_kind == "new task" and not proposal_ok:
        lines.extend([
            "> **Merge blocked by `proposal-gate`**: New task PRs require an approved Proposal Issue (`proposal:accepted`). "
            "Submit a proposal via the intake form first, wait for `/approve`, then add `Proposal: #<issue>` to this PR description "
            "(editing the PR description automatically re-runs the gate).",
            "",
        ])
    if pr_kind == "new task" and any(_row_has_data_json(r) for r in task_rows):
        lines.extend([
            "> **Landing Notice (`data.json` task)**: Do **not** click GitHub's raw **Merge** button directly. "
            "Wait for reviewer approval (`waiting on provider`) and provider sign-off via `/confirm` (`ready`), "
            "then run `/land` (Core `tasks/`, `release = \"admitted\"`) or `/land --lite` (Lite `lite/`, `release = \"lite\"`, 0 pts) "
            "(add `--dry-run` first for preflight) to atomically merge the paired Hugging Face data PR, "
            "refresh dataset metadata, update release metadata, and squash-merge this PR.",
            "",
        ])
    if not task_rows:
        lines.append("No `tasks/<task-id>/` or `lite/<task-id>/` changes detected in this PR.")
        return "\n".join(lines) + "\n"

    for row in task_rows:
        task_path = row.get("task_path") or f"tasks/{row['task_id']}"
        heading = f"#### Task: `{task_path}`"
        if row.get("is_sibling"):
            heading += " *(sibling base-image re-admission)*"
        lines.extend([
            heading,
            "",
            "| Field | Value |",
            "|---|---|",
            f"| Field / Origin | `{row['field']}` / `{row['origin']}` |",
            f"| Interface / Difficulty | `{row['interface']}` / `{row['difficulty']}` |",
            f"| Release | `{row['release']}` |",
            f"| Packages | {row['packages']} |",
            f"| Constraints (`G / P / V`) | {row['constraints']} |",
            f"| Admission Record | {row['admission']} |",
            f"| External Data (`data.json`) | {row['data_status']} |",
            "",
        ])
    lines.append(
        "<sub>Commands: `/review` (Harbor rubric audit) · `/confirm` (provider sign-off after reviewer approval) · "
        "`/land --dry-run` / `/land` / `/land --lite` (maintainer atomic merge) · "
        "`/decline [reason]` (maintainer close PR + linked proposal + HF PR).</sub>"
    )
    return "\n".join(lines).strip() + "\n"


def _inspect_task(
    repo: str,
    task_id: str,
    head_sha: str,
    pr_body: str,
    gh_token: str,
    hf_token: str,
    *,
    is_sibling: bool = False,
    task_root: str = "tasks",
    api_fn=None,
) -> dict:
    task_path = f"{task_root}/{task_id}"
    row = {
        "task_id": task_id,
        "task_root": task_root,
        "task_path": task_path,
        "is_sibling": is_sibling,
        "field": "—",
        "origin": "—",
        "interface": "—",
        "difficulty": "—",
        "release": "—",
        "packages": "none",
        "constraints": "—",
        "admission": "⚠️ Missing `admission.json`",
        "data_status": f"⚠️ Missing `data.json` — run `python3 -m frontierwork save {task_path}` and open an HF PR via `skills/sync-data/sync.py push`",
        "has_data_json": False,
    }
    toml_text = _fetch_file(repo, f"{task_path}/task.toml", head_sha, gh_token, api_fn=api_fn)
    if toml_text:
        try:
            cfg = tomllib.loads(toml_text)
            meta = cfg.get("metadata") or {}
            row["field"] = str(meta.get("field") or "—")
            row["origin"] = str(meta.get("origin") or "—")
            row["interface"] = str(meta.get("interface") or "—")
            row["difficulty"] = str(meta.get("difficulty") or "—")
            row["release"] = str(meta.get("release") or "—")
            pkgs = meta.get("packages") or []
            row["packages"] = ", ".join(f"`{p}`" for p in pkgs) if pkgs else "none"
        except Exception:
            row["field"] = "⚠️ parse error"

    constraints_text = _fetch_file(repo, f"{task_path}/tests/constraints.toml", head_sha, gh_token, api_fn=api_fn)
    if constraints_text:
        try:
            cdata = tomllib.loads(constraints_text)
            items = cdata.get("constraint") or []
            g = sum(1 for c in items if c.get("group") == "goal")
            p = sum(1 for c in items if c.get("group") == "preserve")
            v = sum(1 for c in items if c.get("group") == "valid")
            row["constraints"] = f"{len(items)} total (`{g}` goal / `{p}` preserve / `{v}` valid)"
        except Exception:
            row["constraints"] = "⚠️ parse error"

    admit_text = _fetch_file(repo, f"{task_path}/admission.json", head_sha, gh_token, api_fn=api_fn)
    if admit_text:
        try:
            admit = json.loads(admit_text)
            ok = bool(admit.get("admitted"))
            mode = admit.get("mode", "?")
            platform = admit.get("platform", "?")
            runs = len(admit.get("runs") or {})
            row["admission"] = f"{'✅ admitted' if ok else '❌ not admitted'} (`{mode}`, `{platform}`, {runs} runs)"
        except Exception:
            row["admission"] = "⚠️ parse error"

    data_text = _fetch_file(repo, f"{task_path}/data.json", head_sha, gh_token, api_fn=api_fn)
    if data_text:
        row["has_data_json"] = True
        try:
            dobj = json.loads(data_text)
            parts = dobj.get("parts") or {}
            total_mb = sum(p.get("bytes", 0) for p in parts.values()) / (1024 * 1024)
            if is_sibling:
                _, remote_msg, _ = verify_hf_manifest(task_id, dobj, DEFAULT_HF_REPO, "main", hf_token)
            else:
                remote_msg = check_hf_manifest(task_id, dobj, pr_body, hf_token)
            row["data_status"] = f"{len(parts)} parts ({total_mb:.1f} MiB unpacked) · {remote_msg}"
        except Exception:
            row["data_status"] = "⚠️ `data.json` parse error"
    return row


def _write_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip() + "\n")


def _set_waiting_label(repo: str, pr_number: int, target: str, token: str, *, api_fn=None) -> None:
    call = api_fn or gh_api
    code, issue = call(f"repos/{repo}/issues/{pr_number}", token)
    current = set()
    if code == 200 and isinstance(issue, dict):
        current = {str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
    for name in STATE_LABELS:
        if name != target and name in current:
            call(
                f"repos/{repo}/issues/{pr_number}/labels/{urllib.parse.quote(name, safe='')}",
                token,
                method="DELETE",
            )
    if target not in current:
        call(f"repos/{repo}/issues/{pr_number}/labels", token, method="POST", body={"labels": [target]})


def _process_pr(
    repo: str,
    pr: dict,
    *,
    action: str,
    token: str,
    hf_token: str,
    api_fn=None,
    base_root: Path = REPO_ROOT,
) -> None:
    call = api_fn or gh_api
    pr_number = int(pr["number"])
    head_sha = str((pr.get("head") or {}).get("sha") or "")
    pr_body = str(pr.get("body") or "")
    pr_open = str(pr.get("state") or "open").lower() == "open"
    is_draft = bool(pr.get("draft"))

    if pr_open and head_sha:
        try:
            cancel_stale_rubric_runs(repo, pr_number, head_sha, token, api_fn=call)
        except Exception:
            pass

    files = _list_pr_files(repo, pr_number, token, api_fn=call)
    existing = existing_tasks_on_base(base_root)
    task_ids, pr_kind, labels = classify_pr(files, existing_tasks=existing)
    if labels:
        call(f"repos/{repo}/issues/{pr_number}/labels", token, method="POST", body={"labels": labels})
    if not task_ids:
        return

    proposal_ok, proposal_status = evaluate_proposal_link(repo, pr_body, pr_kind, token, api_fn=call)
    if pr_kind == "new task" and pr_open and not is_draft:
        if not proposal_ok:
            _set_waiting_label(repo, pr_number, "waiting on author", token, api_fn=call)
        else:
            code, issue = call(f"repos/{repo}/issues/{pr_number}", token)
            current = set()
            if code == 200 and isinstance(issue, dict):
                current = {str(lbl.get("name", "")) for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)}
            if not (current & {"waiting on provider", "ready"}) and (
                action in ("edited", "workflow_run") or not (current & {"waiting on reviewer", "waiting on author"})
            ):
                _set_waiting_label(repo, pr_number, "waiting on reviewer", token, api_fn=call)
    if pr_kind == "new task":
        new_task_ids, sibling_task_ids, _ = split_new_and_sibling_tasks(files, task_ids, existing)
        ordered_ids = new_task_ids + sibling_task_ids
        sibling_set = set(sibling_task_ids)
    else:
        ordered_ids = task_ids
        sibling_set = set()
    roots = task_roots_in_files(files)
    task_rows = [
        _inspect_task(
            repo,
            tid,
            head_sha,
            pr_body,
            token,
            hf_token,
            is_sibling=(tid in sibling_set),
            task_root=roots.get(tid, "tasks"),
            api_fn=call,
        )
        for tid in ordered_ids[:5]
    ]
    body = render_overview_markdown(
        pr_kind=pr_kind,
        head_sha=head_sha,
        proposal_status=proposal_status,
        task_rows=task_rows,
        proposal_ok=proposal_ok,
    )
    _write_summary([body])
    upsert_sticky_comment(
        repo,
        pr_number,
        OVERVIEW_MARKER,
        body,
        token,
        api_fn=call,
        create_if_missing=(not is_draft),
    )


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    hf_token = os.environ.get("HF_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        print("Missing GH_TOKEN, GITHUB_REPOSITORY, or GITHUB_EVENT_PATH", file=sys.stderr)
        return 1
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    if event_name == "workflow_run":
        wf = event.get("workflow_run") or {}
        if str(wf.get("conclusion") or "").lower() == "cancelled":
            return 0
        for pr in resolve_workflow_run_prs(repo, wf, token):
            _process_pr(repo, pr, action="workflow_run", token=token, hf_token=hf_token)
        return 0
    pr = event.get("pull_request") or {}
    if not pr:
        return 0
    action = str(event.get("action") or "")
    _process_pr(repo, pr, action=action, token=token, hf_token=hf_token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
