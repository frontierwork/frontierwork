#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import USER_AGENT, gh_api, publish_check_run, resolve_workflow_run_prs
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
        raw_size = entry.get("size")
        if not isinstance(raw_size, int) or isinstance(raw_size, bool) or raw_size <= 0:
            continue
        present.add(str(entry.get("path") or ""))
    missing = [rel for rel in required_paths if rel not in present]
    admit_path = f"{task_id}/admit.tar.zst"
    if missing == [admit_path] and hf_repo == pr_overview.DEFAULT_HF_REPO:
        ref_url = f"{pr_overview.HF_ENDPOINT}/api/datasets/{pr_overview.DEFAULT_HF_ADMIT_REPO}/tree/main/{urllib.parse.quote(task_id, safe='')}"
        try:
            with open_fn(urllib.request.Request(ref_url, headers=headers, method="GET"), timeout=20) as ref_resp:
                if getattr(ref_resp, "status", 200) == 200:
                    ref_entries = json.loads(ref_resp.read().decode("utf-8", errors="replace"))
                    if isinstance(ref_entries, list):
                        ref_present = {
                            str(e.get("path") or "")
                            for e in ref_entries
                            if isinstance(e, dict)
                            and str(e.get("type") or "") == "file"
                            and isinstance(e.get("size"), int)
                            and not isinstance(e.get("size"), bool)
                            and e["size"] > 0
                        }
                        if admit_path in ref_present and f"{task_id}/manifest.json" in ref_present:
                            missing = []
        except Exception:
            pass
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

    if hf_repo == pr_overview.DEFAULT_HF_REPO:
        ok, msg, _ = pr_overview.verify_hf_dual_manifests(
            task_id,
            data_json,
            "",
            hf_token,
            force_main=True,
            opener=_probing_open,
        )
    else:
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
    require_data: bool = False,
    api_fn=None,
    hf_opener=None,
) -> dict:
    call = api_fn or gh_api
    task_path = f"{task_root}/{task_id}"
    expected_release = "lite" if task_root == "lite" else "admitted"
    release_value = ""
    api_error = False
    t_status, toml_text, t_err = _fetch_file_strict(
        repo, f"{task_path}/task.toml", head_sha, gh_token, api_fn=call
    )
    if t_status == "missing":
        release_ok = False
        release_msg = f"❌ Missing `{task_path}/task.toml` at `{head_sha[:7]}`"
    elif t_status == "error" or toml_text is None:
        release_ok = False
        api_error = True
        release_msg = f"❌ {t_err or f'Could not fetch `{task_path}/task.toml`'}"
    else:
        try:
            cfg = tomllib.loads(toml_text)
            release = str((cfg.get("metadata") or {}).get("release") or "")
            release_value = release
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
        if require_data:
            has_data = True
            hf_ok = False
            hf_msg = f"❌ `{task_path}/data.json` was removed; formal tasks cannot drop externalized data manifest"
        else:
            has_data = False
            hf_ok = True
            hf_msg = "— No `data.json` (not required)"
    elif d_status == "error" or data_text is None:
        has_data = True
        hf_ok = False
        api_error = True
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
        "release_value": release_value,
        "api_error": api_error,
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
    data_re = re.compile(r"^(tasks|lite)/([a-z0-9][a-z0-9-]*)/data\.json$")
    data_changed_tids_set: set[str] = set()
    present_data_tids: set[str] = set()
    removed_data_candidates: set[str] = set()
    for item in files:
        fn = str(item.get("filename") or "")
        prev_fn = str(item.get("previous_filename") or "")
        st = str(item.get("status") or "")
        if (m := data_re.match(fn)) and m.group(2) in existing_roots:
            data_changed_tids_set.add(m.group(2))
            if st == "removed":
                removed_data_candidates.add(m.group(2))
            else:
                present_data_tids.add(m.group(2))
        if (mp := data_re.match(prev_fn)) and prev_fn != fn and mp.group(2) in existing_roots:
            data_changed_tids_set.add(mp.group(2))
            removed_data_candidates.add(mp.group(2))
    removed_data_tids = removed_data_candidates - present_data_tids
    data_changed_tids = sorted(data_changed_tids_set)
    if pr_kind != "new task" and not moved_tids and not data_changed_tids:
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
    if pr_kind == "new task":
        target_tids = _new_task_ids(files, task_ids, existing)
    else:
        target_tids = sorted(set(moved_tids) | set(data_changed_tids))
    results = [
        _check_task_land_ready(
            repo,
            tid,
            head_sha,
            token,
            hf_token,
            task_root=roots.get(tid, "tasks"),
            is_fork=is_fork,
            require_data=(tid in removed_data_tids),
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


def classify_land_gate_outcome(res: dict, *, is_draft: bool, strict: bool = False) -> tuple[str, bool, str]:
    if res.get("error"):
        return "failure", True, "Land gate error"
    if res.get("ok"):
        return "success", False, f"Land gate passed ({res.get('pr_kind') or 'ok'})"
    results = res.get("results") or []
    if any(item.get("api_error") for item in results):
        return "failure", True, "Land gate API error"
    if strict:
        return "failure", True, "Land gate failed during /land"
    if is_draft:
        return "action_required", False, "Locked until /land (draft PR)"
    if res.get("pr_kind") == "task fix":
        return "action_required", False, "Locked until /land updates HF main (task fix modifying data.json)"
    entered_landing = any(
        str(item.get("release_value") or "") in ("admitted", "lite")
        for item in results
    )
    if entered_landing:
        return "failure", True, "Land gate failed (release set without HF main parity)"
    return "action_required", False, "Locked until /land completes (candidate task)"


def render_summary(res: dict, *, conclusion: str = "", is_draft: bool | None = None, run_url: str = "") -> list[str]:
    pr_kind = str(res.get("pr_kind") or "unknown")
    task_paths = res.get("task_paths") or [f"tasks/{t}" for t in (res.get("task_ids") or [])]
    tasks_note = ", ".join(f"`{p}`" for p in task_paths) if task_paths else "none"
    lines = [
        "### Land Gate",
        "",
        f"- **PR Kind**: `{pr_kind}`",
        f"- **Affected Tasks**: {tasks_note}",
    ]
    if is_draft is not None:
        lines.append(f"- **Draft**: `{'true' if is_draft else 'false'}`")
    if conclusion:
        lines.append(f"- **Check Conclusion**: `{conclusion}`")
    if res.get("error"):
        lines.append(f"- **Result**: ❌ Blocked ({res['error']})")
        if run_url:
            lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
        return lines
    if not res.get("results"):
        lines.append("- **Result**: ✅ Not a `new task` PR (raw merge allowed once required checks pass)")
        if run_url:
            lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
        return lines
    if res.get("ok"):
        result_text = "✅ Ready to merge (release verified and matched on HF `main`)"
    elif conclusion == "action_required":
        result_text = "⏳ Locked until `/land` completes (expected `candidate` / draft review stage)"
    else:
        result_text = "❌ Locked until `/land` completes"
    lines.append(f"- **Result**: {result_text}")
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
            "merges runtime data onto `frontierwork/frontierwork-data` `main` and reference/admit data onto "
            "`frontierwork/frontierwork-reference` `main`, then updates release metadata.",
        ])
    if run_url:
        lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    return lines


def publish_land_gate(
    *,
    repo: str,
    pr: dict,
    token: str,
    hf_token: str = "",
    strict: bool = False,
    base_root: Path = REPO_ROOT,
    run_url: str = "",
    api_fn=None,
    hf_opener=None,
    sleep_fn=time.sleep,
) -> dict:
    call = api_fn or gh_api
    pr_number = int(pr.get("number") or 0)
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    is_draft = bool(pr.get("draft"))
    is_fork = _is_fork_pr(repo, pr)

    res = run_gate(
        repo=repo,
        pr_number=pr_number,
        head_sha=head_sha,
        token=token,
        hf_token=hf_token,
        is_fork=is_fork,
        base_root=base_root,
        api_fn=call,
        hf_opener=hf_opener,
    )
    conclusion, should_fail_workflow, title = classify_land_gate_outcome(res, is_draft=is_draft, strict=strict)
    summary_lines = render_summary(res, conclusion=conclusion, is_draft=is_draft, run_url=run_url)
    res["pr_number"] = pr_number
    res["head_sha"] = head_sha
    res["is_draft"] = is_draft
    res["conclusion"] = conclusion
    res["should_fail_workflow"] = should_fail_workflow
    res["title"] = title
    res["summary_lines"] = summary_lines
    if not head_sha:
        res["publish_ok"] = False
        res["should_fail_workflow"] = True
        res["publish_error"] = "Missing head_sha on pull request"
        return res
    pub_ok, pub_code, _ = publish_check_run(
        repo,
        name="land-gate",
        head_sha=head_sha,
        conclusion=conclusion,
        title=title,
        summary="\n".join(summary_lines),
        token=token,
        api_fn=call,
        sleep_fn=sleep_fn,
    )
    res["publish_ok"] = pub_ok
    res["publish_code"] = pub_code
    if not pub_ok:
        res["should_fail_workflow"] = True
        res["publish_error"] = f"Failed to publish land-gate check run (HTTP {pub_code})"
    return res


def _resolve_target_prs(repo: str, event_name: str, event: dict, token: str, *, api_fn=None) -> tuple[list[dict], bool]:
    call = api_fn or gh_api
    if event_name == "workflow_run":
        wf = event.get("workflow_run") or {}
        if str(wf.get("conclusion") or "").lower() == "cancelled":
            return [], False
        return resolve_workflow_run_prs(repo, wf, token, api_fn=call), False
    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        strict = str(inputs.get("strict") or "false").strip().lower() == "true"
        try:
            pr_number = int(str(inputs.get("pr_number") or "0").strip())
        except ValueError:
            return [], strict
        if pr_number <= 0:
            return [], strict
        code, pr = call(f"repos/{repo}/pulls/{pr_number}", token)
        return ([pr] if code == 200 and isinstance(pr, dict) else []), strict
    pr = event.get("pull_request") or {}
    return ([pr] if isinstance(pr, dict) and pr.get("number") else []), False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="land_gate.py")
    parser.add_argument("--publish-check", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN", "").strip()
    hf_token = os.environ.get("HF_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or not repo or not event_path:
        print("Missing GH_TOKEN, GITHUB_REPOSITORY, or GITHUB_EVENT_PATH", file=sys.stderr)
        return 1
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))

    run_url = ""
    if os.environ.get("GITHUB_SERVER_URL") and os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"

    if args.publish_check:
        prs, dispatch_strict = _resolve_target_prs(repo, event_name, event, token)
        if not prs:
            print(f"No open target PRs resolved for event={event_name}.")
            return 0
        strict = args.strict or dispatch_strict
        any_fail = False
        for pr in prs:
            res = publish_land_gate(
                repo=repo,
                pr=pr,
                token=token,
                hf_token=hf_token,
                strict=strict,
                run_url=run_url,
            )
            _write_summary(res["summary_lines"])
            tag = res["conclusion"].upper()
            detail = res.get("error") or "; ".join(
                f"{r['task_id']}: {r['release_msg']} | {r['hf_msg']}" for r in res.get("results") or [] if not r["ok"]
            )
            print(f"{tag} [PR #{res['pr_number']} {res['pr_kind']}]: {detail or 'ok'}")
            if res.get("publish_error"):
                print(res["publish_error"], file=sys.stderr)
            if res["should_fail_workflow"]:
                any_fail = True
        return 1 if any_fail else 0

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
