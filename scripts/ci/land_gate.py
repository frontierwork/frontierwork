#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import os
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

from common import USER_AGENT, gh_api
import pr_overview

RUNTIME_PARTS = ("environment/workspace", "tests/data")


def _write_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip() + "\n")


def _is_fork_pr(repo: str, pr: dict) -> bool:
    head = pr.get("head") or {}
    head_repo = head.get("repo")
    if not isinstance(head_repo, dict):
        return True
    head_full = str(head_repo.get("full_name") or "").strip().lower()
    base_full = str(((pr.get("base") or {}).get("repo") or {}).get("full_name") or repo).strip().lower()
    if not head_full or not base_full:
        return False
    return head_full != base_full


def _list_pr_files_strict(repo: str, pr_number: int, token: str, *, api_fn=None) -> tuple[bool, list[dict], str]:
    call = api_fn or gh_api
    found: list[dict] = []
    page = 1
    while page <= 10:
        code, items = call(f"repos/{repo}/pulls/{pr_number}/files?per_page=100&page={page}", token)
        if code != 200 or not isinstance(items, list):
            return False, [], f"Could not list PR #{pr_number} files (GitHub API HTTP {code})"
        if not items:
            break
        found.extend(x for x in items if isinstance(x, dict))
        if len(items) < 100:
            break
        page += 1
    return True, found, ""


def _fetch_file_strict(repo: str, path: str, ref: str, token: str, *, api_fn=None) -> tuple[str, str | None, str]:
    call = api_fn or gh_api
    encoded = urllib.parse.quote(path, safe="/")
    code, data = call(f"repos/{repo}/contents/{encoded}?ref={urllib.parse.quote(ref, safe='')}", token)
    if code == 404:
        return "missing", None, ""
    if code != 200 or not isinstance(data, dict):
        return "error", None, f"GitHub Contents API HTTP {code} for `{path}`"
    content = data.get("content")
    if not isinstance(content, str):
        return "error", None, f"Missing file content for `{path}`"
    try:
        decoded = base64.b64decode(content).decode("utf-8", errors="replace")
    except Exception as exc:
        return "error", None, f"Failed to decode `{path}` ({type(exc).__name__})"
    return "ok", decoded, ""


def _new_task_ids(files: list[dict], task_ids: list[str], existing: set[str]) -> list[str]:
    new_ids, _, _ = pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
    return new_ids


def _required_hf_paths(task_id: str, data_json: dict, *, task_root: str = "tasks") -> tuple[bool, list[str], str]:
    task_path = f"{task_root}/{task_id}"
    parts = data_json.get("parts")
    if not isinstance(parts, dict) or not parts:
        return False, [], f"❌ Malformed `{task_path}/data.json` (missing non-empty `parts`)"
    for rel, entry in sorted(parts.items()):
        if not isinstance(entry, dict) or not str(entry.get("sha256") or "").strip():
            return False, [], f"❌ Malformed `{task_path}/data.json` (missing `sha256` for `{rel}`)"
    paths = [f"{task_id}/manifest.json"]
    if any(rel in RUNTIME_PARTS for rel in parts):
        paths.append(f"{task_id}/runtime.tar.zst")
    if any(rel not in RUNTIME_PARTS for rel in parts):
        paths.append(f"{task_id}/admit.tar.zst")
    return True, paths, ""


def _verify_hf_main_tree_fallback(
    task_id: str,
    data_json: dict,
    hf_repo: str,
    *,
    task_root: str = "tasks",
    opener=None,
) -> tuple[bool, str]:
    parts_ok, required_paths, parts_err = _required_hf_paths(task_id, data_json, task_root=task_root)
    if not parts_ok:
        return False, parts_err
    url = f"{pr_overview.HF_ENDPOINT}/api/datasets/{hf_repo}/tree/main/{urllib.parse.quote(task_id, safe='')}"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json", "Cache-Control": "no-cache"}
    req = urllib.request.Request(url, headers=headers, method="GET")
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=20) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return False, f"❌ Unexpected HTTP {status} from `{hf_repo}` `main` tree API"
            entries = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return False, f"❌ Not found on `{hf_repo}` `main` (tree API HTTP {exc.code})"
    except Exception as exc:
        return False, f"❌ Could not verify `{hf_repo}` `main` via tree API ({type(exc).__name__})"

    if not isinstance(entries, list):
        return False, f"❌ Malformed tree response from `{hf_repo}` `main`"
    present: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or str(entry.get("type") or "") != "file":
            continue
        raw_size = entry.get("size", 1)
        if not isinstance(raw_size, int) or isinstance(raw_size, bool) or raw_size <= 0:
            continue
        present.add(str(entry.get("path") or ""))
    missing = [rel for rel in required_paths if rel not in present]
    if missing:
        missing_str = ", ".join(f"`{m}`" for m in missing)
        return False, f"❌ Missing required files on `{hf_repo}` `main`: {missing_str}"
    names = ", ".join(f"`{Path(p).name}`" for p in required_paths)
    return (
        True,
        f"✅ Verified on `{hf_repo}` `main` via fork tree check ({names}; SHA-256 enforced by `/land`)",
    )


def _verify_hf_main(
    task_id: str,
    data_json: dict,
    *,
    task_root: str = "tasks",
    hf_repo: str = pr_overview.DEFAULT_HF_REPO,
    hf_token: str = "",
    is_fork: bool = False,
    hf_opener=None,
) -> tuple[bool, str]:
    probe_state = {"http_error": 0}
    raw_open = hf_opener if hf_opener is not None else urllib.request.urlopen

    def _probing_open(req, timeout=20):
        try:
            return raw_open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            probe_state["http_error"] = exc.code
            raise

    ok, msg, _ = pr_overview.verify_hf_manifest(
        task_id,
        data_json,
        hf_repo,
        "main",
        hf_token,
        opener=_probing_open,
    )
    if ok:
        return True, msg
    if is_fork and not hf_token and probe_state["http_error"] in (401, 403):
        return _verify_hf_main_tree_fallback(task_id, data_json, hf_repo, task_root=task_root, opener=raw_open)
    return False, msg


def _check_task_land_ready(
    repo: str,
    task_id: str,
    head_sha: str,
    gh_token: str,
    hf_token: str,
    *,
    task_root: str = "tasks",
    is_fork: bool = False,
    api_fn=None,
    hf_opener=None,
) -> dict:
    call = api_fn or gh_api
    task_path = f"{task_root}/{task_id}"
    expected_release = "lite" if task_root == "lite" else "admitted"
    t_status, toml_text, t_err = _fetch_file_strict(
        repo, f"{task_path}/task.toml", head_sha, gh_token, api_fn=call
    )
    if t_status == "missing":
        release_ok = False
        release_msg = f"❌ Missing `{task_path}/task.toml` at `{head_sha[:7]}`"
    elif t_status == "error" or toml_text is None:
        release_ok = False
        release_msg = f"❌ {t_err or f'Could not fetch `{task_path}/task.toml`'}"
    else:
        try:
            cfg = tomllib.loads(toml_text)
            release = str((cfg.get("metadata") or {}).get("release") or "")
            if release == expected_release:
                release_ok = True
                release_msg = f'✅ `metadata.release = "{expected_release}"`'
            else:
                shown = release or "missing"
                release_ok = False
                release_msg = f'❌ `metadata.release = "{shown}"` (expected `"{expected_release}"`)'
        except Exception as exc:
            release_ok = False
            release_msg = f"❌ Failed to parse `{task_path}/task.toml` ({type(exc).__name__})"

    d_status, data_text, d_err = _fetch_file_strict(
        repo, f"{task_path}/data.json", head_sha, gh_token, api_fn=call
    )
    if d_status == "missing":
        has_data = False
        hf_ok = True
        hf_msg = "— No `data.json` (not required)"
    elif d_status == "error" or data_text is None:
        has_data = True
        hf_ok = False
        hf_msg = f"❌ {d_err or f'Could not fetch `{task_path}/data.json`'}"
    else:
        has_data = True
        try:
            dobj = json.loads(data_text)
            if not isinstance(dobj, dict):
                raise ValueError("top-level JSON is not an object")
            hf_ok, hf_msg = _verify_hf_main(
                task_id,
                dobj,
                task_root=task_root,
                hf_repo=pr_overview.DEFAULT_HF_REPO,
                hf_token=hf_token,
                is_fork=is_fork,
                hf_opener=hf_opener,
            )
        except Exception as exc:
            hf_ok = False
            hf_msg = f"❌ Malformed `{task_path}/data.json` ({type(exc).__name__})"

    return {
        "task_id": task_id,
        "task_root": task_root,
        "task_path": task_path,
        "expected_release": expected_release,
        "ok": release_ok and hf_ok,
        "release_ok": release_ok,
        "release_msg": release_msg,
        "has_data": has_data,
        "hf_ok": hf_ok,
        "hf_msg": hf_msg,
    }


def run_gate(
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    token: str,
    hf_token: str = "",
    is_fork: bool = False,
    base_root: Path = REPO_ROOT,
    api_fn=None,
    hf_opener=None,
) -> dict:
    call = api_fn or gh_api
    files_ok, files, files_err = _list_pr_files_strict(repo, pr_number, token, api_fn=call)
    if not files_ok:
        return {
            "ok": False,
            "pr_kind": "unknown",
            "task_ids": [],
            "task_paths": [],
            "results": [],
            "error": files_err,
        }
    existing_roots = pr_overview.existing_task_roots_on_base(base_root)
    existing = set(existing_roots)
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    roots = pr_overview.task_roots_in_files(files)
    moved_tids = [
        tid
        for tid in task_ids
        if tid in existing_roots and roots.get(tid) and roots[tid] != existing_roots[tid]
    ]
    if pr_kind != "new task" and not moved_tids:
        return {
            "ok": True,
            "pr_kind": pr_kind,
            "task_ids": task_ids,
            "task_paths": [f"{roots.get(tid, 'tasks')}/{tid}" for tid in task_ids],
            "results": [],
            "error": "",
        }
    if not head_sha:
        return {
            "ok": False,
            "pr_kind": pr_kind,
            "task_ids": task_ids,
            "task_paths": [f"{roots.get(tid, 'tasks')}/{tid}" for tid in task_ids],
            "results": [],
            "error": "Missing `head_sha` on pull request",
        }
    target_tids = _new_task_ids(files, task_ids, existing) if pr_kind == "new task" else moved_tids
    results = [
        _check_task_land_ready(
            repo,
            tid,
            head_sha,
            token,
            hf_token,
            task_root=roots.get(tid, "tasks"),
            is_fork=is_fork,
            api_fn=call,
            hf_opener=hf_opener,
        )
        for tid in target_tids
    ]
    all_ok = bool(results) and all(item["ok"] for item in results)
    return {
        "ok": all_ok,
        "pr_kind": pr_kind,
        "task_ids": target_tids,
        "task_paths": [item["task_path"] for item in results],
        "results": results,
        "error": "",
    }


def render_summary(res: dict) -> list[str]:
    pr_kind = str(res.get("pr_kind") or "unknown")
    task_paths = res.get("task_paths") or [f"tasks/{t}" for t in (res.get("task_ids") or [])]
    tasks_note = ", ".join(f"`{p}`" for p in task_paths) if task_paths else "none"
    lines = [
        "### Land Gate",
        "",
        f"- **PR Kind**: `{pr_kind}`",
        f"- **Affected Tasks**: {tasks_note}",
    ]
    if res.get("error"):
        lines.append(f"- **Result**: ❌ Blocked ({res['error']})")
        return lines
    if not res.get("results"):
        lines.append("- **Result**: ✅ Not a `new task` PR (raw merge allowed once required checks pass)")
        return lines
    lines.append(
        "- **Result**: "
        + ("✅ Ready to merge (release verified and matched on HF `main`)" if res.get("ok") else "❌ Locked until `/land` completes")
    )
    lines.extend([
        "",
        "| Task | `task.toml` Release | HF `main` Parity | Status |",
        "|---|---|---|---|",
    ])
    for item in res.get("results") or []:
        tpath = item.get("task_path") or f"tasks/{item['task_id']}"
        lines.append(
            f"| `{tpath}` | {item['release_msg']} | {item['hf_msg']} | {'✅' if item['ok'] else '❌'} |"
        )
    if not res.get("ok"):
        lines.extend([
            "",
            "Raw **Merge** is intentionally locked for `new task` PRs until reviewer `APPROVE` -> provider `/confirm` -> "
            "Maintainer `/land` (Core `tasks/`, `release = \"admitted\"`) or `/land --lite` (Lite `lite/`, `release = \"lite\"`, 0 pts) "
            "merges external data onto `frontierwork/frontierwork-data` `main` and updates release metadata.",
        ])
    return lines


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    hf_token = os.environ.get("HF_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        print("Missing GH_TOKEN, GITHUB_REPOSITORY, or GITHUB_EVENT_PATH", file=sys.stderr)
        return 1
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    pr = event.get("pull_request") or {}
    if not pr:
        return 0
    pr_number = int(pr["number"])
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    is_fork = _is_fork_pr(repo, pr)

    res = run_gate(
        repo=repo,
        pr_number=pr_number,
        head_sha=head_sha,
        token=token,
        hf_token=hf_token,
        is_fork=is_fork,
    )
    _write_summary(render_summary(res))

    if res["ok"]:
        print(f"PASS [{res['pr_kind']}]: tasks={','.join(res['task_ids']) or 'none'}")
        return 0
    detail = res.get("error") or "; ".join(
        f"{r['task_id']}: {r['release_msg']} | {r['hf_msg']}" for r in res.get("results") or [] if not r["ok"]
    )
    print(f"FAIL [{res['pr_kind']}]: {detail}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
