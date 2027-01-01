#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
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

from common import (
    LAND_REQUIRED_CHECKS,
    REQUIRED_CHECKS,
    USER_AGENT,
    evaluate_pr_reviews,
    evaluate_required_checks,
    find_proposal_discord_thread,
    find_provider_confirmation,
    get_collaborator_permission,
    gh_api,
    is_land_maintainer,
    is_maintainer,
    post_canary_comment,
    sanitize_marker_value,
    scrub_secrets,
    set_pr_state_label,
    strip_markdown_quotes,
)
import discord_notify
import gdrive_intake
import pr_overview

HF_API_ENDPOINT = "https://huggingface.co"
DEFAULT_HF_REPO = pr_overview.DEFAULT_HF_REPO
DEFAULT_HF_ADMIT_REPO = pr_overview.DEFAULT_HF_ADMIT_REPO
TOML_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
RELEASE_ASSIGN_RE = re.compile(r'^(\s*release\s*=\s*)(["\'])(candidate|admitted|lite)\2(\s*)$')
DATA_JSON_PATH_RE = re.compile(r"^(tasks|lite)/([a-z0-9][a-z0-9-]*)/data\.json$")


class LandStepError(Exception):
    pass


class ForkPushBlockedError(LandStepError):
    pass


def parse_land_command(body: str) -> tuple[bool, bool, bool, str]:
    cleaned = strip_markdown_quotes(body or "")
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line.startswith("/"):
            continue
        tokens = line.split()
        if not tokens or tokens[0].lower() != "/land":
            continue
        rest = [tok.lower() for tok in tokens[1:]]
        dry_run = False
        lite = False
        seen: set[str] = set()
        for tok in rest:
            if tok in seen or tok not in ("--dry-run", "--lite"):
                return True, False, False, "Unsupported arguments. Usage: `/land [--lite] [--dry-run]`."
            seen.add(tok)
            if tok == "--dry-run":
                dry_run = True
            elif tok == "--lite":
                lite = True
        return True, dry_run, lite, ""
    return False, False, False, ""


def flip_release(toml_text: str, *, target_release: str = "admitted") -> tuple[str, bool]:
    if target_release not in ("admitted", "lite"):
        raise ValueError(f"unsupported target_release {target_release!r}")
    parsed = tomllib.loads(toml_text)
    meta = parsed.get("metadata")
    if not isinstance(meta, dict):
        raise ValueError("task.toml is missing [metadata] table")
    release = str(meta.get("release") or "")
    if release == target_release:
        return toml_text, False
    allowed_sources = ("candidate", "admitted") if target_release == "lite" else ("candidate",)
    if release not in allowed_sources:
        expected = " or ".join(f"{r!r}" for r in (*allowed_sources, target_release))
        raise ValueError(f"unexpected [metadata].release = {release!r} (expected {expected})")

    lines = toml_text.splitlines(keepends=True)
    in_metadata = False
    replaced = False
    out: list[str] = []
    for raw in lines:
        ending = "\r\n" if raw.endswith("\r\n") else ("\n" if raw.endswith("\n") else "")
        content = raw[: len(raw) - len(ending)] if ending else raw
        sec = TOML_SECTION_RE.match(content)
        if sec:
            in_metadata = sec.group(1).strip() == "metadata"
            out.append(raw)
            continue
        if in_metadata and not replaced:
            m = RELEASE_ASSIGN_RE.match(content)
            if m and m.group(3) == release:
                out.append(f'{m.group(1)}"{target_release}"{m.group(4)}{ending}')
                replaced = True
                continue
        out.append(raw)

    if not replaced:
        raise ValueError(f'could not locate release = "{release}" under [metadata] in task.toml')
    updated = "".join(out)
    reparsed = tomllib.loads(updated)
    if (reparsed.get("metadata") or {}).get("release") != target_release:
        raise ValueError(f"failed to verify [metadata].release = {target_release!r} after edit")
    before_copy = json.loads(json.dumps(parsed, default=str))
    after_copy = json.loads(json.dumps(reparsed, default=str))
    before_copy["metadata"].pop("release", None)
    after_copy["metadata"].pop("release", None)
    if before_copy != after_copy:
        raise ValueError("unexpected diff in task.toml outside [metadata].release")
    return updated, True


def flip_release_to_admitted(toml_text: str) -> tuple[str, bool]:
    return flip_release(toml_text, target_release="admitted")


def hf_api_request(
    url: str,
    *,
    method: str = "GET",
    token: str = "",
    body: dict | None = None,
    opener=None,
    timeout: int = 30,
) -> tuple[int, dict | None]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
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


def get_hf_pr_status(hf_repo: str, pr_num: int, hf_token: str, *, opener=None) -> tuple[int, dict | None]:
    url = f"{HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions/{pr_num}"
    return hf_api_request(url, method="GET", token=hf_token, opener=opener)


def merge_hf_pr(
    hf_repo: str,
    pr_num: int,
    hf_token: str,
    *,
    comment: str = "",
    opener=None,
) -> tuple[int, dict | None]:
    url = f"{HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions/{pr_num}/merge"
    payload = {"comment": comment.strip()} if comment and comment.strip() else {}
    return hf_api_request(url, method="POST", token=hf_token, body=payload, opener=opener)


def _hf_get_text(url: str, *, token: str = "", opener=None, timeout: int = 30) -> tuple[int, str]:
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _parse_hf_compare_paths(raw_diff: str) -> list[str]:
    paths: list[str] = []
    for line in (raw_diff or "").splitlines():
        if "\t" not in line:
            continue
        candidate = line.rsplit("\t", 1)[-1].strip()
        if candidate:
            paths.append(candidate)
    return paths


def close_superseded_hf_prs(
    hf_repo: str,
    task_id: str,
    merged_pr_num: int | None,
    hf_token: str,
    *,
    pr_number: int = 0,
    opener=None,
) -> list[int]:
    if not task_id or not hf_token:
        return []
    closed: list[int] = []
    prefix = f"{task_id}/"
    try:
        code, payload = hf_api_request(
            f"{HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions?status=open&p=0",
            method="GET",
            token=hf_token,
            opener=opener,
        )
    except Exception:
        return []
    if code != 200 or not isinstance(payload, dict):
        return []

    for item in payload.get("discussions") or []:
        if not isinstance(item, dict) or not item.get("isPullRequest"):
            continue
        if str(item.get("status") or "").lower() != "open":
            continue
        try:
            cand_num = int(item.get("num") or 0)
        except (TypeError, ValueError):
            continue
        if cand_num <= 0 or (merged_pr_num is not None and cand_num == int(merged_pr_num)):
            continue
        try:
            dcode, detail = get_hf_pr_status(hf_repo, cand_num, hf_token, opener=opener)
            if dcode != 200 or not isinstance(detail, dict):
                continue
            commits = [
                ev.get("data")
                for ev in (detail.get("events") or [])
                if isinstance(ev, dict) and ev.get("type") == "commit" and isinstance(ev.get("data"), dict)
            ]
            if not commits:
                continue
            parents = commits[0].get("parents") or []
            head_oid = str(commits[-1].get("oid") or "").strip()
            base_oid = str(parents[0] if parents else "").strip()
            if not base_oid or not head_oid:
                continue
            ccode, raw_cmp = _hf_get_text(
                f"{HF_API_ENDPOINT}/api/datasets/{hf_repo}/compare/{urllib.parse.quote(base_oid, safe='')}..{urllib.parse.quote(head_oid, safe='')}?raw=true",
                token=hf_token,
                opener=opener,
            )
            if ccode != 200:
                continue
            paths = _parse_hf_compare_paths(raw_cmp)
            if not paths or not all(p.startswith(prefix) for p in paths):
                continue
            note = f"Closing superseded HF PR #{cand_num}: `{task_id}` was landed into `main`"
            if merged_pr_num is not None:
                note += f" via HF PR #{merged_pr_num}"
            if pr_number:
                note += f" (GitHub PR #{pr_number})"
            note += "."
            hf_api_request(
                f"{HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions/{cand_num}/comment",
                method="POST",
                token=hf_token,
                body={"comment": note},
                opener=opener,
            )
            scode, _ = hf_api_request(
                f"{HF_API_ENDPOINT}/api/datasets/{hf_repo}/discussions/{cand_num}/status",
                method="POST",
                token=hf_token,
                body={"status": "closed"},
                opener=opener,
            )
            if 200 <= scode < 300:
                closed.append(cand_num)
        except Exception:
            continue
    return closed


def _inspect_single_tier_state(
    task_id: str,
    data_json: dict,
    tier: str,
    target_repo: str,
    hf_pr_num: int | None,
    hf_token: str,
    *,
    opener=None,
) -> dict:
    main_ok, main_msg, main_rem = pr_overview.verify_hf_manifest(
        task_id, data_json, target_repo, "main", hf_token, tier=tier, verify_blobs=True, opener=opener
    )
    if main_ok:
        return {
            "ok": True,
            "tier": tier,
            "state": "already_merged",
            "hf_repo": target_repo,
            "hf_pr_num": hf_pr_num,
            "remote": main_rem,
            "detail": f"Already on `{target_repo}` `main` ({main_msg})",
        }
    if hf_pr_num is not None:
        pr_ok, pr_msg, pr_rem = pr_overview.verify_hf_manifest(
            task_id, data_json, target_repo, f"refs/pr/{hf_pr_num}", hf_token, tier=tier, verify_blobs=True, opener=opener
        )
        if not pr_ok:
            return {
                "ok": False,
                "tier": tier,
                "state": "mismatch",
                "hf_repo": target_repo,
                "hf_pr_num": hf_pr_num,
                "remote": pr_rem,
                "detail": f"Paired {tier} HF PR `refs/pr/{hf_pr_num}` on `{target_repo}` failed verification: {pr_msg}",
            }
        code, disc = get_hf_pr_status(target_repo, hf_pr_num, hf_token, opener=opener)
        if code != 200 or not isinstance(disc, dict):
            return {
                "ok": False,
                "tier": tier,
                "state": "api_error",
                "hf_repo": target_repo,
                "hf_pr_num": hf_pr_num,
                "remote": pr_rem,
                "detail": f"Could not inspect {tier} HF PR `refs/pr/{hf_pr_num}` on `{target_repo}` (HTTP {code}).",
            }
        if not disc.get("isPullRequest"):
            return {
                "ok": False,
                "tier": tier,
                "state": "not_pr",
                "hf_repo": target_repo,
                "hf_pr_num": hf_pr_num,
                "remote": pr_rem,
                "detail": f"HF discussion `#{hf_pr_num}` on `{target_repo}` is not a pull request.",
            }
        status = str(disc.get("status") or "").lower()
        if status == "open":
            return {
                "ok": True,
                "tier": tier,
                "state": "ready_to_merge",
                "hf_repo": target_repo,
                "hf_pr_num": hf_pr_num,
                "remote": pr_rem,
                "detail": f"{tier.title()} HF PR `refs/pr/{hf_pr_num}` on `{target_repo}` is open and matches `data.json` ({pr_msg})",
            }
        return {
            "ok": False,
            "tier": tier,
            "state": f"hf_{status or 'unknown'}",
            "hf_repo": target_repo,
            "hf_pr_num": hf_pr_num,
            "remote": pr_rem,
            "detail": (
                f"{tier.title()} HF PR `refs/pr/{hf_pr_num}` on `{target_repo}` has status `{status or 'unknown'}` "
                f"and `{target_repo}` `main` does not match `data.json` ({main_msg})."
            ),
        }
    return {
        "ok": False,
        "tier": tier,
        "state": "missing",
        "hf_repo": target_repo,
        "hf_pr_num": None,
        "remote": None,
        "detail": f"No paired {tier} `refs/pr/<N>` found for `{target_repo}` and `main` does not match ({main_msg}).",
    }


def inspect_hf_data_state(
    task_id: str,
    data_json: dict,
    pr_body: str,
    hf_token: str,
    *,
    task_path: str = "",
    opener=None,
) -> dict:
    refs = pr_overview.parse_hf_references(pr_body)
    need_rt, need_ad = pr_overview.required_tiers(data_json)

    if refs["mode"] == "dual":
        tier_states: dict[str, dict] = {}
        if need_rt:
            rt = refs["runtime"]
            tier_states["runtime"] = _inspect_single_tier_state(
                task_id, data_json, "runtime", DEFAULT_HF_REPO, rt.get("pr_num"), hf_token, opener=opener
            )
        if need_ad:
            ad = refs["admit"]
            tier_states["admit"] = _inspect_single_tier_state(
                task_id, data_json, "admit", DEFAULT_HF_ADMIT_REPO, ad.get("pr_num"), hf_token, opener=opener
            )
        all_ok = bool(tier_states) and all(t["ok"] for t in tier_states.values())
        if all_ok and all(t["state"] == "already_merged" for t in tier_states.values()):
            agg_state = "already_merged"
        elif all_ok:
            agg_state = "ready_to_merge"
        else:
            agg_state = next((t["state"] for t in tier_states.values() if not t["ok"]), "mismatch")
        binding = pr_overview.hf_binding_digest(
            (tier_states.get("runtime") or {}).get("remote"),
            (tier_states.get("admit") or {}).get("remote"),
        )
        return {
            "ok": all_ok,
            "mode": "dual",
            "state": agg_state,
            "hf_repo": DEFAULT_HF_REPO,
            "hf_pr_num": (tier_states.get("runtime") or {}).get("hf_pr_num"),
            "admit_repo": DEFAULT_HF_ADMIT_REPO,
            "admit_pr_num": (tier_states.get("admit") or {}).get("hf_pr_num"),
            "tiers": tier_states,
            "hf_binding": binding,
            "detail": " · ".join(t["detail"] for t in tier_states.values()),
        }

    hf_repo, hf_rev, hf_pr_num = pr_overview.parse_hf_reference(pr_body)
    main_ok, main_msg, main_rem = pr_overview.verify_hf_manifest(
        task_id,
        data_json,
        DEFAULT_HF_REPO,
        "main",
        hf_token,
        opener=opener,
    )
    if main_ok:
        return {
            "ok": True,
            "mode": "single",
            "state": "already_merged",
            "hf_repo": DEFAULT_HF_REPO,
            "hf_pr_num": hf_pr_num,
            "hf_binding": pr_overview.hf_binding_digest(main_rem),
            "detail": f"Already on `{DEFAULT_HF_REPO}` `main` ({main_msg})",
        }

    if isinstance(main_rem, dict) and main_rem.get("tier") == "runtime" and need_ad:
        rt_state = _inspect_single_tier_state(
            task_id, data_json, "runtime", DEFAULT_HF_REPO, hf_pr_num, hf_token, opener=opener
        )
        ad_state = _inspect_single_tier_state(
            task_id, data_json, "admit", DEFAULT_HF_ADMIT_REPO, None, hf_token, opener=opener
        )
        tier_states = {"runtime": rt_state, "admit": ad_state}
        all_ok = rt_state["ok"] and ad_state["ok"]
        agg_state = "already_merged" if (all_ok and rt_state["state"] == "already_merged" and ad_state["state"] == "already_merged") else (
            "ready_to_merge" if all_ok else (ad_state["state"] if not ad_state["ok"] else rt_state["state"])
        )
        return {
            "ok": all_ok,
            "mode": "dual",
            "state": agg_state,
            "hf_repo": DEFAULT_HF_REPO,
            "hf_pr_num": rt_state.get("hf_pr_num"),
            "admit_repo": DEFAULT_HF_ADMIT_REPO,
            "admit_pr_num": ad_state.get("hf_pr_num"),
            "tiers": tier_states,
            "hf_binding": pr_overview.hf_binding_digest(rt_state.get("remote"), ad_state.get("remote")),
            "detail": " · ".join(t["detail"] for t in tier_states.values()),
        }

    if hf_pr_num is not None and hf_repo == DEFAULT_HF_REPO and need_ad:
        _, _, rt_rem_probe = pr_overview.verify_hf_manifest(
            task_id, data_json, DEFAULT_HF_REPO, f"refs/pr/{hf_pr_num}", hf_token, tier="runtime", opener=opener
        )
        if isinstance(rt_rem_probe, dict) and rt_rem_probe.get("tier") == "runtime":
            rt_state = _inspect_single_tier_state(
                task_id, data_json, "runtime", DEFAULT_HF_REPO, hf_pr_num, hf_token, opener=opener
            )
            ad_state = _inspect_single_tier_state(
                task_id, data_json, "admit", DEFAULT_HF_ADMIT_REPO, None, hf_token, opener=opener
            )
            tier_states = {"runtime": rt_state, "admit": ad_state}
            all_ok = rt_state["ok"] and ad_state["ok"]
            agg_state = (
                "already_merged"
                if (all_ok and rt_state["state"] == "already_merged" and ad_state["state"] == "already_merged")
                else ("ready_to_merge" if all_ok else (ad_state["state"] if not ad_state["ok"] else rt_state["state"]))
            )
            return {
                "ok": all_ok,
                "mode": "dual",
                "state": agg_state,
                "hf_repo": DEFAULT_HF_REPO,
                "hf_pr_num": rt_state.get("hf_pr_num"),
                "admit_repo": DEFAULT_HF_ADMIT_REPO,
                "admit_pr_num": ad_state.get("hf_pr_num"),
                "tiers": tier_states,
                "hf_binding": pr_overview.hf_binding_digest(rt_state.get("remote"), ad_state.get("remote")) if all_ok else "",
                "detail": " · ".join(t["detail"] for t in tier_states.values()),
            }

    if hf_pr_num is not None and hf_repo == DEFAULT_HF_REPO:
        pr_ok, pr_msg, pr_rem = pr_overview.verify_hf_manifest(
            task_id,
            data_json,
            hf_repo,
            f"refs/pr/{hf_pr_num}",
            hf_token,
            opener=opener,
        )
        if not pr_ok:
            return {
                "ok": False,
                "mode": "single",
                "state": "mismatch",
                "hf_repo": hf_repo,
                "hf_pr_num": hf_pr_num,
                "hf_binding": "",
                "detail": f"Paired HF PR `refs/pr/{hf_pr_num}` failed verification: {pr_msg}",
            }
        code, disc = get_hf_pr_status(hf_repo, hf_pr_num, hf_token, opener=opener)
        if code != 200 or not isinstance(disc, dict):
            return {
                "ok": False,
                "mode": "single",
                "state": "api_error",
                "hf_repo": hf_repo,
                "hf_pr_num": hf_pr_num,
                "hf_binding": "",
                "detail": f"Could not inspect HF PR `refs/pr/{hf_pr_num}` status (HTTP {code}).",
            }
        if not disc.get("isPullRequest"):
            return {
                "ok": False,
                "mode": "single",
                "state": "not_pr",
                "hf_repo": hf_repo,
                "hf_pr_num": hf_pr_num,
                "hf_binding": "",
                "detail": f"HF discussion `#{hf_pr_num}` is not a pull request.",
            }
        status = str(disc.get("status") or "").lower()
        if status == "open":
            return {
                "ok": True,
                "mode": "single",
                "state": "ready_to_merge",
                "hf_repo": hf_repo,
                "hf_pr_num": hf_pr_num,
                "hf_binding": pr_overview.hf_binding_digest(pr_rem),
                "detail": f"HF PR `refs/pr/{hf_pr_num}` is open and matches `data.json` ({pr_msg})",
            }
        return {
            "ok": False,
            "mode": "single",
            "state": f"hf_{status or 'unknown'}",
            "hf_repo": hf_repo,
            "hf_pr_num": hf_pr_num,
            "hf_binding": "",
            "detail": (
                f"HF PR `refs/pr/{hf_pr_num}` has status `{status or 'unknown'}` "
                f"and `{DEFAULT_HF_REPO}` `main` does not match `data.json` ({main_msg})."
            ),
        }

    if hf_repo != DEFAULT_HF_REPO:
        shown_path = task_path or f"tasks/{task_id}"
        return {
            "ok": False,
            "mode": "single",
            "state": "needs_mirror",
            "hf_repo": hf_repo,
            "hf_pr_num": None,
            "hf_binding": "",
            "detail": (
                f"Staging HF dataset `{hf_repo}` is not merged onto `{DEFAULT_HF_REPO}` `main`. "
                f"Mirror it first with `HF_TOKEN=... python3 -B skills/sync-data/sync.py mirror {shown_path} --from {hf_repo} --direct`."
            ),
        }

    return {
        "ok": False,
        "mode": "single",
        "state": "missing",
        "hf_repo": DEFAULT_HF_REPO,
        "hf_pr_num": None,
        "hf_binding": "",
        "detail": f"No paired `refs/pr/<N>` reference found in PR body and `{DEFAULT_HF_REPO}` `main` does not match ({main_msg}).",
    }


def _write_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT", "")
    lines = [f"{k}={v}" for k, v in values.items()]
    if out_path:
        with Path(out_path).open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
    else:
        print(json.dumps(values, sort_keys=True))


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
        try:
            pr_number = int(str(inputs.get("pr_number") or "0").strip())
        except ValueError:
            pr_number = 0
        dry_run = str(inputs.get("dry_run") or "false").strip().lower() == "true"
        lite = str(inputs.get("lite") or "false").strip().lower() == "true"
        actor = (github_actor or str((event.get("sender") or {}).get("login") or "")).strip()
        if pr_number <= 0:
            write_output_fn({"should_run": "false"})
            return 1
        if not land_auth(repo, actor, token):
            post_canary_comment(
                repo,
                pr_number,
                (
                    "### `/land` Rejected\n\n"
                    f"@{actor or 'unknown'} does not have `maintain` or `admin` permission on `{repo}`.\n"
                ),
                token,
                api_fn=api_fn,
            )
            write_output_fn({"should_run": "false"})
            return 0
        write_output_fn({
            "should_run": "true",
            "pr_number": str(pr_number),
            "dry_run": "true" if dry_run else "false",
            "lite": "true" if lite else "false",
            "actor": actor,
        })
        return 0

    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        comment = event.get("comment") or {}
        if not issue.get("pull_request"):
            write_output_fn({"should_run": "false"})
            return 0
        matched, dry_run, lite, parse_err = parse_land_command(str(comment.get("body") or ""))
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
                    "### `/land` Rejected\n\n"
                    f"@{actor} is not authorized to run `/land`. "
                    "Only repository maintainers with `maintain` or `admin` permission may land PRs.\n"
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
                f"### `/land` Rejected\n\n{parse_err}\n",
                token,
                api_fn=api_fn,
            )
            write_output_fn({"should_run": "false"})
            return 0
        _react(repo, comment_id, "eyes" if dry_run else "rocket", token, api_fn=api_fn)
        write_output_fn({
            "should_run": "true",
            "pr_number": str(pr_number),
            "dry_run": "true" if dry_run else "false",
            "lite": "true" if lite else "false",
            "actor": actor,
        })
        return 0

    write_output_fn({"should_run": "false"})
    return 0


def _check_up_to_date(
    repo: str,
    base_ref: str,
    pr: dict,
    head_sha: str,
    mergeable_state: str,
    token: str,
    *,
    api_fn=gh_api,
) -> tuple[bool, str]:
    if mergeable_state == "behind":
        return False, f"PR is `behind` `{base_ref}` — update or rebase onto `{base_ref}` first"
    if not head_sha:
        return False, "Missing `head_sha` on PR"

    cmp_code, cmp_data = api_fn(
        f"repos/{repo}/compare/{urllib.parse.quote(base_ref, safe='')}...{urllib.parse.quote(head_sha, safe='')}",
        token,
    )
    used_fork_fallback = False
    if cmp_code != 200 or not isinstance(cmp_data, dict):
        head = pr.get("head") or {}
        head_repo = head.get("repo") or {}
        head_owner = str(
            ((head.get("user") or {}).get("login") or ((head_repo.get("owner") or {}).get("login") or ""))
        ).strip()
        head_ref = str(head.get("ref") or "").strip()
        if head_owner and head_ref:
            used_fork_fallback = True
            fork_spec = f"{head_owner}:{head_ref}"
            cmp_code, cmp_data = api_fn(
                f"repos/{repo}/compare/{urllib.parse.quote(base_ref, safe='')}...{urllib.parse.quote(fork_spec, safe=':')}",
                token,
            )

    if cmp_code != 200 or not isinstance(cmp_data, dict):
        return False, f"Could not verify branch freshness against `{base_ref}` (compare API HTTP {cmp_code})"

    if used_fork_fallback:
        commits = cmp_data.get("commits")
        if isinstance(commits, list) and commits:
            tip_sha = str((commits[-1] or {}).get("sha") or "").strip()
            if tip_sha and tip_sha != head_sha:
                return (
                    False,
                    f"Fork branch compare tip `{tip_sha[:7]}` does not match PR `head_sha` `{head_sha[:7]}` (branch updated concurrently)",
                )
        elif str(cmp_data.get("status") or "").lower() == "identical":
            base_sha = str((cmp_data.get("base_commit") or {}).get("sha") or "").strip()
            if base_sha and base_sha != head_sha:
                return (
                    False,
                    f"Fork branch compare base `{base_sha[:7]}` does not match PR `head_sha` `{head_sha[:7]}`",
                )

    behind_by = int(cmp_data.get("behind_by") or 0)
    cmp_status = str(cmp_data.get("status") or "").lower()
    if behind_by > 0 or cmp_status in ("behind", "diverged"):
        return (
            False,
            f"PR is behind `{base_ref}` by {behind_by} commit(s) (`status={cmp_status}`) — "
            f"update/rebase onto `{base_ref}` first to avoid shared base-image drift",
        )
    ahead_by = int(cmp_data.get("ahead_by") or 0)
    return True, f"Up-to-date with `{base_ref}` (`behind_by=0`, `ahead_by={ahead_by}`)"


def _fetch_pr_with_mergeability(
    repo: str,
    pr_number: int,
    token: str,
    *,
    api_fn=gh_api,
    sleep_fn=time.sleep,
    attempts: int = 5,
) -> tuple[int, dict | None]:
    last_code = 0
    last_pr = None
    for attempt in range(max(1, attempts)):
        code, pr = api_fn(f"repos/{repo}/pulls/{pr_number}", token)
        last_code = code
        last_pr = pr if isinstance(pr, dict) else None
        if code != 200 or last_pr is None:
            return code, last_pr
        if str(last_pr.get("state") or "").lower() != "open" or last_pr.get("draft"):
            return code, last_pr
        mergeable = last_pr.get("mergeable")
        mstate = str(last_pr.get("mergeable_state") or "").lower()
        if mergeable is not None and mstate != "unknown":
            return code, last_pr
        if attempt + 1 < attempts:
            sleep_fn(2)
    return last_code, last_pr


def run_preflight(
    repo: str,
    pr_number: int,
    actor: str,
    token: str,
    *,
    checks_token: str | None = None,
    dry_run: bool = False,
    lite: bool = False,
    hf_read_token: str = "",
    hf_write_token: str = "",
    api_fn=gh_api,
    hf_opener=None,
    is_maintainer_fn=None,
    is_land_maintainer_fn=None,
    list_files_fn=None,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
    fetch_file_fn=None,
    sleep_fn=time.sleep,
) -> dict:
    eff_checks_token = (checks_token or "").strip() or token
    items: list[tuple[bool, str, str]] = []
    maint_fn = is_maintainer_fn or (lambda r, u, t: is_maintainer(r, u, t, api_fn=api_fn))
    land_fn = is_land_maintainer_fn or (lambda r, u, t: is_land_maintainer(r, u, t, api_fn=api_fn))
    read_file = fetch_file_fn or (lambda r, p, ref, t: pr_overview._fetch_file(r, p, ref, t, api_fn=api_fn))

    perm = get_collaborator_permission(repo, actor, token, api_fn=api_fn) if is_land_maintainer_fn is None else ("maintain" if land_fn(repo, actor, token) else "read")
    caller_ok = perm in ("admin", "maintain")
    items.append((
        caller_ok,
        "Caller permission",
        f"@{actor} has `{perm or 'none'}` access" if caller_ok else f"@{actor} requires `maintain` or `admin` permission (found `{perm or 'none'}`)",
    ))

    code, pr = _fetch_pr_with_mergeability(repo, pr_number, token, api_fn=api_fn, sleep_fn=sleep_fn)
    if code != 200 or not isinstance(pr, dict):
        items.append((False, "Pull Request", f"Could not load PR #{pr_number} (HTTP {code})"))
        return {"ok": False, "items": items, "pr": None}

    pr_state = str(pr.get("state") or "").lower()
    is_draft = bool(pr.get("draft"))
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    base_ref = str((pr.get("base") or {}).get("ref") or "main").strip()
    pr_body = str(pr.get("body") or "")
    mergeable = pr.get("mergeable")
    mergeable_state = str(pr.get("mergeable_state") or "").lower()

    open_ok = pr_state == "open" and not is_draft
    items.append((
        open_ok,
        "PR state",
        f"Open and ready for review (`{head_sha[:7]}`)" if open_ok else f"PR must be open and non-draft (`state={pr_state}`, `draft={is_draft}`)",
    ))

    mergeable_ok = mergeable is True and mergeable_state not in ("dirty", "draft", "unknown")
    items.append((
        mergeable_ok,
        "Mergeability",
        f"`mergeable=true` (`{mergeable_state or 'clean'}`)" if mergeable_ok else f"PR is not cleanly mergeable (`mergeable={mergeable}`, `mergeable_state={mergeable_state or 'unknown'}`)",
    ))

    up_to_date_ok, up_to_date_detail = _check_up_to_date(
        repo,
        base_ref,
        pr,
        head_sha,
        mergeable_state,
        token,
        api_fn=api_fn,
    )
    items.append((up_to_date_ok, f"Up-to-date with `{base_ref}`", up_to_date_detail))

    if list_files_fn is not None:
        files = list_files_fn(repo, pr_number, token)
    else:
        files, files_err = pr_overview._list_pr_files_strict(repo, pr_number, token, api_fn=api_fn)
        if files_err:
            items.append((False, "PR file listing", files_err))
            return {
                "ok": False,
                "items": items,
                "pr": pr,
                "head_sha": head_sha,
                "base_ref": base_ref,
                "pr_kind": "unknown",
                "task_ids": [],
                "task_id": "",
                "source_root": "tasks",
                "target_root": "tasks",
                "target_release": "admitted",
                "lite": bool(lite),
                "has_data_json": False,
                "data_json": None,
                "hf_info": None,
                "current_release": "",
                "confirm_info": None,
                "proposal": None,
            }
    existing = existing_tasks_fn() if existing_tasks_fn is not None else None
    task_ids, pr_kind, _ = pr_overview.classify_pr(files, existing_tasks=existing)
    task_roots = pr_overview.task_roots_in_files(files)
    new_task_ids, sibling_task_ids, disallowed_siblings = (
        pr_overview.split_new_and_sibling_tasks(files, task_ids, existing)
        if pr_kind == "new task"
        else ([], [], {})
    )

    touches_data_json = any(
        DATA_JSON_PATH_RE.match(str(item.get("filename") or ""))
        for item in files
    )
    if head_sha:
        preflight_required = REQUIRED_CHECKS if (pr_kind == "new task" or touches_data_json) else LAND_REQUIRED_CHECKS
        checks = evaluate_required_checks(
            repo,
            head_sha,
            eff_checks_token,
            api_fn=api_fn,
            required=preflight_required,
        )
        for cname, cinfo in checks["checks"].items():
            items.append((
                bool(cinfo["ok"]),
                f"Required check `{cname}`",
                f"`success` on `{head_sha[:7]}`" if cinfo["ok"] else f"`{cinfo['status']}` on `{head_sha[:7]}` (expected `success`)",
            ))
    else:
        items.append((False, "Required checks", "Missing `head_sha` on PR"))

    scope_ok = True
    task_desc = ", ".join(f"`{task_roots.get(t, 'tasks')}/{t}`" for t in task_ids)
    scope_detail = f"`{pr_kind}`" + (f" ({task_desc})" if task_desc else "")
    if lite and pr_kind != "new task":
        scope_ok = False
        scope_detail = f"`/land --lite` is only valid on a `new task` PR (found `{pr_kind}`)"
    elif pr_kind == "new task":
        if len(new_task_ids) != 1:
            scope_ok = False
            scope_detail = f"`new task` PR must add exactly 1 new task (found {len(new_task_ids)})"
        elif disallowed_siblings:
            scope_ok = False
            bad_desc = "; ".join(
                f"`{task_roots.get(tid, 'tasks')}/{tid}` ({', '.join(f'`{p}`' for p in paths[:4])})"
                for tid, paths in sorted(disallowed_siblings.items())
            )
            scope_detail = (
                "`new task` PR may only touch `environment/Dockerfile` and `admission.json` "
                f"on existing sibling tasks (disallowed: {bad_desc})"
            )
        elif sibling_task_ids:
            new_path = f"{task_roots.get(new_task_ids[0], 'tasks')}/{new_task_ids[0]}"
            sib_desc = ", ".join(f"`{task_roots.get(t, 'tasks')}/{t}`" for t in sibling_task_ids)
            scope_detail = f"`new task` (`{new_path}`; sibling re-admissions: {sib_desc})"
        else:
            new_path = f"{task_roots.get(new_task_ids[0], 'tasks')}/{new_task_ids[0]}"
            scope_detail = f"`new task` (`{new_path}`)"
    items.append((scope_ok, "PR classification", scope_detail))

    labels = {str(lbl.get("name", "")) for lbl in (pr.get("labels") or []) if isinstance(lbl, dict)}
    ready_ok = "ready" in labels
    items.append((
        ready_ok,
        "`ready` label",
        "Label `ready` is present" if ready_ok else "Missing `ready` label (complete review and `/confirm` first)",
    ))

    rev = evaluate_pr_reviews(repo, pr_number, token, api_fn=api_fn, is_maintainer_fn=maint_fn)
    if not rev["available"]:
        items.append((False, "Formal reviews", "Could not fetch PR reviews from GitHub API"))
    else:
        if rev["changes_requested_by"]:
            blockers = ", ".join(f"@{u}" for u in rev["changes_requested_by"])
            items.append((False, "Formal reviews", f"Unresolved `CHANGES_REQUESTED` from {blockers}"))
        elif pr_kind == "new task" and not rev["approvers"]:
            items.append((False, "Formal reviews", "Missing collaborator `APPROVED` review"))
        else:
            who = ", ".join(f"@{u}" for u in rev["approvers"]) if rev["approvers"] else "no blocking reviews"
            items.append((True, "Formal reviews", f"Approved ({who})" if rev["approvers"] else "No unresolved `CHANGES_REQUESTED`"))

    confirm_info = None
    if pr_kind == "new task":
        confirm_info = find_provider_confirmation(
            repo,
            pr_number,
            head_sha,
            token,
            api_fn=api_fn,
            is_land_maintainer_fn=land_fn,
        )
        if confirm_info:
            who = f"@{confirm_info['by']}"
            if confirm_info.get("delegate"):
                who += f" (for {confirm_info['delegate']})"
            items.append((True, "Provider `/confirm`", f"Verified for exact commit `{head_sha[:7]}` by {who}"))
        else:
            items.append((
                False,
                "Provider `/confirm`",
                f"Missing trusted `<!-- frontierwork-provider-confirm:sha={head_sha}:... -->` marker for current commit `{head_sha[:7]}`",
            ))

    if pr_kind == "new task":
        task_id = new_task_ids[0] if (scope_ok and len(new_task_ids) == 1) else ""
    else:
        task_id = task_ids[0] if len(task_ids) == 1 else ""
    source_root = task_roots.get(task_id, "tasks") if task_id else "tasks"
    effective_lite = bool(lite) or (pr_kind == "new task" and source_root == "lite")
    target_root = "lite" if effective_lite else "tasks"
    target_release = "lite" if effective_lite else "admitted"

    current_release = ""
    if pr_kind == "new task" and task_id and head_sha:
        src_toml = f"{source_root}/{task_id}/task.toml"
        toml_text = read_file(repo, src_toml, head_sha, token)
        if not toml_text:
            items.append((False, "`task.toml` release", f"Could not read `{src_toml}` at `{head_sha[:7]}`"))
        else:
            try:
                cfg = tomllib.loads(toml_text)
                meta = cfg.get("metadata") or {}
                current_release = str(meta.get("release") or "")
                if target_release == "lite":
                    if source_root == "lite":
                        rel_ok = current_release == "lite"
                        rel_detail = (
                            "Already `lite` under `lite/` (0 pts, Acknowledgements; no commit needed)"
                            if rel_ok
                            else f"Unexpected release `{current_release}` under `lite/` (expected `lite`)"
                        )
                    else:
                        rel_ok = current_release in ("candidate", "admitted")
                        rel_detail = (
                            f"`{current_release}` under `tasks/` (will move to `lite/{task_id}` with `release = \"lite\"`, 0 pts)"
                            if rel_ok
                            else f"Unexpected release `{current_release}`"
                        )
                    items.append((rel_ok, "`task.toml` release", rel_detail))
                    raw_credits = meta.get("credits")
                    if isinstance(raw_credits, dict) and "bonus" in raw_credits:
                        items.append((
                            False,
                            "`task.toml` credits",
                            "Lite tasks award 0 points and cannot declare `[metadata.credits.bonus]`",
                        ))
                else:
                    rel_ok = current_release in ("candidate", "admitted")
                    rel_detail = (
                        "`candidate` (will flip to `admitted`)"
                        if current_release == "candidate"
                        else ("Already `admitted` (no commit needed)" if current_release == "admitted" else f"Unexpected release `{current_release}`")
                    )
                    items.append((rel_ok, "`task.toml` release", rel_detail))
            except Exception as exc:
                items.append((False, "`task.toml` release", f"Failed to parse `task.toml`: {type(exc).__name__}"))

    data_task_id = ""
    data_task_root = source_root
    if pr_kind == "new task" and task_id:
        data_task_id = task_id
        data_task_root = source_root
    elif pr_kind == "task fix":
        present_data_tids = {
            m.group(2)
            for item in files
            if str(item.get("status") or "") != "removed"
            and (m := DATA_JSON_PATH_RE.match(str(item.get("filename") or "")))
        }
        removed_data = []
        for item in files:
            fn = str(item.get("filename") or "")
            prev_fn = str(item.get("previous_filename") or "")
            st = str(item.get("status") or "")
            if st == "removed" and (m := DATA_JSON_PATH_RE.match(fn)) and m.group(2) not in present_data_tids:
                removed_data.append(fn)
            elif prev_fn and prev_fn != fn and (mp := DATA_JSON_PATH_RE.match(prev_fn)) and mp.group(2) not in present_data_tids:
                removed_data.append(prev_fn)
        if removed_data:
            items.append((False, "External data (`data.json`)", f"Formal task cannot remove `{removed_data[0]}`"))
        touched_data = [
            (m.group(1), m.group(2))
            for item in files
            if str(item.get("status") or "") != "removed"
            and (m := DATA_JSON_PATH_RE.match(str(item.get("filename") or "")))
        ]
        if len(touched_data) == 1:
            data_task_root, data_task_id = touched_data[0]
        elif len(touched_data) > 1:
            items.append((False, "External data (`data.json`)", "PR modifies `data.json` for multiple tasks; split into one task per PR"))

    has_data_json = False
    data_json = None
    hf_info = None
    if data_task_id and head_sha:
        data_path = f"{data_task_root}/{data_task_id}/data.json"
        if fetch_file_fn is not None:
            data_text = read_file(repo, data_path, head_sha, token)
            d_status = "ok" if data_text is not None else "missing"
            d_err = ""
        else:
            d_status, data_text, d_err = pr_overview._fetch_file_strict(
                repo, data_path, head_sha, token, api_fn=api_fn
            )
        pr_lists_data = any(
            str(item.get("filename") or "") == data_path or str(item.get("previous_filename") or "") == data_path
            for item in files
        )
        if d_status == "error":
            items.append((False, "External data (`data.json`)", d_err or f"Could not fetch `{data_path}`"))
        elif d_status == "missing" and pr_lists_data:
            items.append((False, "External data (`data.json`)", f"`{data_path}` is missing or was removed at `{head_sha[:7]}`"))
        elif d_status == "ok" and not (data_text or "").strip():
            items.append((False, "External data (`data.json`)", f"`{data_path}` is empty at `{head_sha[:7]}`"))
        elif d_status == "ok" and data_text is not None:
            has_data_json = True
            try:
                data_json = json.loads(data_text)
                if not isinstance(data_json, dict) or not isinstance(data_json.get("parts"), dict):
                    raise ValueError("missing parts object")
                hf_info = inspect_hf_data_state(
                    data_task_id,
                    data_json,
                    pr_body,
                    hf_write_token or hf_read_token,
                    task_path=f"{data_task_root}/{data_task_id}",
                    opener=hf_opener,
                )
                items.append((bool(hf_info["ok"]), "HF `manifest.json` parity", hf_info["detail"]))
                confirmed_hf = str((confirm_info or {}).get("hf_binding") or "")
                current_hf = str(hf_info.get("hf_binding") or "")
                if pr_kind == "new task" and hf_info.get("mode") == "dual" and not confirmed_hf:
                    items.append((
                        False,
                        "HF confirmation binding",
                        "Provider `/confirm` marker has no bound HF archive digest; re-run `/confirm` after verifying both HF PRs.",
                    ))
                elif confirmed_hf and (not current_hf or confirmed_hf != current_hf):
                    items.append((
                        False,
                        "HF confirmation binding",
                        f"HF archive digest changed since `/confirm` (`{confirmed_hf}` -> `{current_hf or 'missing'}`); re-run `/confirm` before `/land`.",
                    ))
            except Exception as exc:
                items.append((False, "External data (`data.json`)", f"Invalid `{data_path}`: {exc}"))
            if not dry_run and not hf_write_token:
                items.append((
                    False,
                    "`HF_WRITE_TOKEN` secret",
                    "Missing `HF_WRITE_TOKEN` in GitHub Environment `production-land`",
                ))
            elif dry_run:
                tok_note = "configured" if hf_write_token else "not set in `production-land` (required for live `/land`)"
                items.append((True, "`HF_WRITE_TOKEN` secret", f"Dry-run notice: {tok_note}"))

    proposal = pr_overview.find_linked_proposal(repo, pr_body, token, api_fn=api_fn) if pr_kind == "new task" else None
    all_ok = all(ok for ok, _, _ in items)
    return {
        "ok": all_ok,
        "items": items,
        "pr": pr,
        "head_sha": head_sha,
        "base_ref": base_ref,
        "pr_kind": pr_kind,
        "task_ids": task_ids,
        "task_id": data_task_id or task_id,
        "source_root": source_root,
        "target_root": target_root,
        "target_release": target_release,
        "lite": effective_lite,
        "has_data_json": has_data_json,
        "data_json": data_json,
        "hf_info": hf_info,
        "current_release": current_release,
        "confirm_info": confirm_info,
        "proposal": proposal,
    }


def _render_check_table(items: list[tuple[bool, str, str]]) -> list[str]:
    lines = ["| Status | Check | Detail |", "|---|---|---|"]
    for ok, name, detail in items:
        lines.append(f"| {'✅' if ok else '❌'} | {name} | {detail} |")
    return lines


def render_preflight_report(
    plan: dict,
    *,
    pr_number: int,
    actor: str,
    dry_run: bool,
    lite: bool = False,
    run_url: str = "",
) -> str:
    passed = bool(plan.get("ok"))
    is_lite = bool(lite or plan.get("lite"))
    cmd_label = "/land --lite" if is_lite else "/land"
    if dry_run and passed:
        heading = f"### `{cmd_label} --dry-run` Preflight Passed — PR #{pr_number}"
    elif dry_run:
        heading = f"### `{cmd_label} --dry-run` Preflight Failed — PR #{pr_number}"
    else:
        heading = f"### `{cmd_label}` Preflight Failed — PR #{pr_number}"

    lines = [
        heading,
        "",
        f"Triggered by @{actor.lstrip('@')}. No changes were applied to Hugging Face or GitHub.",
        "",
        *_render_check_table(plan.get("items") or []),
    ]
    if dry_run and passed:
        steps: list[str] = []
        source_root = str(plan.get("source_root") or "tasks")
        target_root = str(plan.get("target_root") or ("lite" if is_lite else "tasks"))
        target_release = str(plan.get("target_release") or ("lite" if is_lite else "admitted"))
        if plan.get("has_data_json"):
            hf_info = plan.get("hf_info") or {}
            split_flag = f"--split {plan['task_id']}={'lite' if target_release == 'lite' else 'core'}" if plan.get("task_id") else ""
            if hf_info.get("mode") == "dual":
                for tname, tinfo in (hf_info.get("tiers") or {}).items():
                    trepo = tinfo["hf_repo"]
                    if tinfo.get("state") == "already_merged":
                        steps.append(f"Skip {tname} HF PR merge (`{trepo}` `main` already matches `data.json`).")
                    else:
                        steps.append(f"Merge {tname} HF PR `refs/pr/{tinfo.get('hf_pr_num')}` into `{trepo}` `main`.")
                    meta_cmd = f"python3 skills/sync-data/sync.py publish-meta --tier {tname} --direct{' ' + split_flag if split_flag else ''}"
                    steps.append(f"Run `{meta_cmd}` to refresh `{trepo}` dataset card.")
                    steps.append(f"Verify `{tname}` `manifest.json` on `{trepo}` `main` matches `data.json` SHA-256.")
            else:
                if hf_info.get("state") == "already_merged":
                    steps.append(f"Skip HF PR merge (`{DEFAULT_HF_REPO}` `main` already matches `data.json`).")
                else:
                    steps.append(f"Merge HF PR `refs/pr/{hf_info.get('hf_pr_num')}` into `{DEFAULT_HF_REPO}` `main`.")
                meta_cmd = f"python3 skills/sync-data/sync.py publish-meta --direct{' ' + split_flag if split_flag else ''}"
                steps.append(f"Run `{meta_cmd}` to refresh HF dataset card.")
                steps.append(f"Verify `manifest.json` on `{DEFAULT_HF_REPO}` `main` matches `data.json` SHA-256.")
        if plan.get("pr_kind") == "new task":
            if source_root == target_root and plan.get("current_release") == target_release:
                steps.append(
                    f"`{target_root}/{plan['task_id']}/task.toml` already has `release = \"{target_release}\"` "
                    "(no commit needed; re-trigger and wait for `Land Gate` if not already green)."
                )
            elif target_release == "lite":
                move_note = (
                    f"Move `tasks/{plan['task_id']}/` -> `lite/{plan['task_id']}/` and set "
                    if source_root != target_root
                    else "Set "
                )
                steps.append(
                    f"{move_note}`[metadata].release = \"lite\"` (0 pts, Acknowledgements) in `lite/{plan['task_id']}/task.toml`, "
                    "validate with trusted `python3 -m frontierwork validate` (zero PR-branch code execution), "
                    "sync contributor docs, push commit to PR branch, and wait for `check` + `Proposal Gate` + `Land Gate`."
                )
            else:
                steps.append(
                    f"Flip `[metadata].release` from `\"candidate\"` to `\"admitted\"` in `tasks/{plan['task_id']}/task.toml`, "
                    "validate with trusted `python3 -m frontierwork validate` (zero PR-branch code execution), "
                    "push commit to PR branch, and wait for `check` + `Proposal Gate` + `Land Gate`."
                )
        steps.append(f"Squash-merge PR #{pr_number} with exact `sha` match (`match_head_commit`).")
        if plan.get("pr_kind") == "new task":
            status_word = "**Merged / Lite (0 pts)**" if target_release == "lite" else "**Merged / Admitted**"
            steps.append(f"Post landed summary on PR and update linked Discord Forum thread to {status_word}.")
        lines.extend(["", f"**Planned execution steps on `{cmd_label}`:**", *[f"{i}. {s}" for i, s in enumerate(steps, 1)]])
    if run_url:
        lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    return "\n".join(lines).strip() + "\n"


def render_fork_fallback_comment(
    *,
    pr_number: int,
    task_id: str,
    head_ref: str,
    hf_completed: bool,
    reason: str,
    source_root: str = "tasks",
    target_release: str = "admitted",
    run_url: str = "",
) -> str:
    is_lite = target_release == "lite"
    cmd_label = "/land --lite" if is_lite else "/land"
    hf_note = (
        f"Steps 1–3 on `{DEFAULT_HF_REPO}` `main` already succeeded and verified; re-running `{cmd_label}` will skip HF merge idempotently."
        if hf_completed
        else "No GitHub merge was performed."
    )
    if is_lite:
        move_step = f"git mv {source_root}/{task_id} lite/{task_id} && " if source_root != "lite" else ""
        cmds = [
            f'{move_step}python3 -c \'from pathlib import Path; p=Path("lite/{task_id}/task.toml"); p.write_text(p.read_text().replace("release = \\"candidate\\"", "release = \\"lite\\"", 1))\'',
            f'python3 -m frontierwork sync && git add -A && git commit -m "chore(lite): move {task_id} to lite" && git push',
            f"# Once CI is green on the new commit, comment /confirm (if needed) and /land --lite on PR #{pr_number}",
        ]
    else:
        cmds = [
            f'python3 -c \'from pathlib import Path; p=Path("tasks/{task_id}/task.toml"); p.write_text(p.read_text().replace("release = \\"candidate\\"", "release = \\"admitted\\"", 1))\'',
            f'git add tasks/{task_id}/task.toml && git commit -m "chore(tasks): mark {task_id} as admitted" && git push',
            f"# Once CI is green on the new commit, comment /confirm (if needed) and /land on PR #{pr_number}",
        ]
    lines = [
        f'### `{cmd_label}` Paused — Cannot Push `release = "{target_release}"` to PR Branch',
        "",
        f'Could not push the `[metadata].release = "{target_release}"` commit to branch `{head_ref}` on PR #{pr_number}: {reason}',
        "",
        hf_note,
        "",
        "**Fallback (3 lines on the PR branch):**",
        "```bash",
        *cmds,
        "```",
    ]
    if run_url:
        lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    return "\n".join(lines).strip() + "\n"


def _clean_check_env() -> dict[str, str]:
    env: dict[str, str] = {"PYTHONDONTWRITEBYTECODE": "1"}
    for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "SYSTEMROOT"):
        val = os.environ.get(key)
        if val:
            env[key] = val
    return env


def _git_auth_header(token: str) -> str:
    encoded = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return f"AUTHORIZATION: basic {encoded}"


def run_publish_meta(
    repo_root: Path,
    hf_write_token: str,
    splits: dict[str, str] | None = None,
    *,
    tier: str = "runtime",
) -> tuple[bool, str]:
    env = _clean_check_env()
    env["HF_TOKEN"] = hf_write_token
    env["HUGGING_FACE_HUB_TOKEN"] = hf_write_token
    cmd = [sys.executable, "-B", str(repo_root / "skills" / "sync-data" / "sync.py"), "publish-meta", "--tier", tier, "--direct"]
    for tid, split in sorted((splits or {}).items()):
        if tid and split:
            cmd.extend(["--split", f"{tid}={split}"])
    done = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        env=env,
    )
    output = (done.stderr or done.stdout or "").strip()
    return done.returncode == 0, output[-1200:]


def validate_modified_task(
    repo_root: Path,
    task_dir: Path,
    *,
    target_release: str = "admitted",
    run_fn=subprocess.run,
) -> tuple[bool, str]:
    checked = run_fn(
        [sys.executable, "-B", "-m", "frontierwork", "validate", str(task_dir)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        env=_clean_check_env(),
    )
    if checked.returncode != 0:
        detail = (checked.stderr or checked.stdout or "").strip()[-1000:]
        return False, f'`python3 -m frontierwork validate` failed after setting release = "{target_release}":\n```\n{detail}\n```'
    if (task_dir / "admission.json").is_file():
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from frontierwork import record as fw_record

        recorded = fw_record.load(task_dir)
        if not isinstance(recorded, dict) or recorded.get("content_sha256") != fw_record.content_hash(task_dir):
            return False, f'`admission.json` `content_sha256` mismatch after setting release = "{target_release}".'
    return True, ""


def push_admitted_release_commit(
    *,
    repo: str,
    pr: dict,
    task_id: str,
    expected_head_sha: str,
    token: str,
    source_root: str = "tasks",
    target_release: str = "admitted",
    repo_root: Path = REPO_ROOT,
    validate_task_fn=validate_modified_task,
) -> str:
    target_root = "lite" if target_release == "lite" else "tasks"
    head = pr.get("head") or {}
    head_ref = str(head.get("ref") or "").strip()
    head_repo = head.get("repo") or {}
    head_full = str(head_repo.get("full_name") or "").strip()
    head_url = str(head_repo.get("clone_url") or (f"https://github.com/{head_full}.git" if head_full else "")).strip()
    if not head_ref or not head_full or not head_url:
        raise ForkPushBlockedError("PR head repository or branch is unavailable (fork may have been deleted).")
    if not head_url.startswith("https://github.com/") or any(ch.isspace() for ch in head_url):
        raise LandStepError(f"Refusing to clone untrusted PR head URL: `{head_url}`.")
    if head_ref.startswith("-") or any(ch.isspace() for ch in head_ref):
        raise LandStepError(f"Refusing invalid PR branch name: `{head_ref}`.")
    is_fork = head_full.lower() != repo.lower()
    if is_fork and not pr.get("maintainer_can_modify"):
        raise ForkPushBlockedError("Fork PR does not have 'Allow edits by maintainers' enabled.")

    auth_arg = f"http.https://github.com/.extraheader={_git_auth_header(token)}"
    git_env = _clean_check_env()
    git_env["GIT_TERMINAL_PROMPT"] = "0"

    with tempfile.TemporaryDirectory(prefix="fw-land-") as tmp:
        work = Path(tmp) / "repo"
        cloned = subprocess.run(
            ["git", "-c", auth_arg, "clone", "--depth", "1", "--branch", head_ref, "--", head_url, str(work)],
            capture_output=True,
            text=True,
            env=git_env,
        )
        if cloned.returncode != 0:
            raise LandStepError(f"git clone failed: {(cloned.stderr or cloned.stdout).strip()[-600:]}")

        rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, capture_output=True, text=True, env=git_env)
        actual_sha = rev.stdout.strip()
        if actual_sha != expected_head_sha:
            raise LandStepError(
                f"PR branch `{head_ref}` moved concurrently (`{actual_sha[:7]}` != expected `{expected_head_sha[:7]}`); aborting before push."
            )

        moved = False
        if source_root != target_root:
            src_dir = work / source_root / task_id
            dst_dir = work / target_root / task_id
            if not src_dir.is_dir():
                raise LandStepError(f"Missing `{source_root}/{task_id}/` on branch `{head_ref}`.")
            if dst_dir.exists():
                raise LandStepError(f"Destination `{target_root}/{task_id}/` already exists on branch `{head_ref}`.")
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            mv_res = subprocess.run(
                ["git", "mv", f"{source_root}/{task_id}", f"{target_root}/{task_id}"],
                cwd=work,
                capture_output=True,
                text=True,
                env=git_env,
            )
            if mv_res.returncode != 0:
                raise LandStepError(f"git mv failed: {(mv_res.stderr or mv_res.stdout).strip()[-600:]}")
            moved = True

        toml_path = work / target_root / task_id / "task.toml"
        if not toml_path.is_file():
            raise LandStepError(f"Missing `{target_root}/{task_id}/task.toml` on branch `{head_ref}`.")
        updated, changed = flip_release(toml_path.read_text(encoding="utf-8"), target_release=target_release)
        if not changed and not moved:
            return actual_sha
        if changed:
            toml_path.write_text(updated, encoding="utf-8")

        val_params = inspect.signature(validate_task_fn).parameters
        if "target_release" in val_params:
            val_ok, val_err = validate_task_fn(repo_root, work / target_root / task_id, target_release=target_release)
        else:
            val_ok, val_err = validate_task_fn(repo_root, work / target_root / task_id)
        if not val_ok:
            raise LandStepError(val_err)

        staged = [f"{target_root}/{task_id}/task.toml"]
        if (work / "contributors.toml").is_file():
            if str(repo_root) not in sys.path:
                sys.path.insert(0, str(repo_root))
            from frontierwork import credits as fw_credits
            from frontierwork import spec as fw_spec
            from frontierwork import sync as fw_sync

            try:
                staged.extend(fw_sync.sync_contributor_docs(work))
            except fw_spec.TaskError as exc:
                raise LandStepError(
                    f'Failed to regenerate `{fw_credits.DOC}` after setting release = "{target_release}": {exc}'
                )

        subprocess.run(["git", "config", "user.name", "frontierwork-bot"], cwd=work, check=True, env=git_env)
        subprocess.run(
            ["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"],
            cwd=work,
            check=True,
            env=git_env,
        )
        subprocess.run(["git", "add", *staged], cwd=work, check=True, env=git_env)
        commit_msg = (
            f"chore(lite): move {task_id} to lite"
            if target_release == "lite"
            else f"chore(tasks): mark {task_id} as admitted"
        )
        subprocess.run(
            ["git", "commit", "-m", commit_msg],
            cwd=work,
            check=True,
            capture_output=True,
            text=True,
            env=git_env,
        )
        pushed = subprocess.run(
            ["git", "-c", auth_arg, "push", "origin", f"HEAD:refs/heads/{head_ref}"],
            cwd=work,
            capture_output=True,
            text=True,
            env=git_env,
        )
        if pushed.returncode != 0:
            err = (pushed.stderr or pushed.stdout or "").strip()[-600:]
            raise ForkPushBlockedError(f"git push rejected on `{head_full}:{head_ref}` ({err})")
        new_rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, capture_output=True, text=True, env=git_env)
        return new_rev.stdout.strip()


def rerun_land_gate_workflow(
    repo: str,
    head_sha: str,
    token: str,
    *,
    pr_number: int = 0,
    base_ref: str = "main",
    api_fn=gh_api,
) -> tuple[bool, int | None, str]:
    if pr_number > 0:
        dcode, dresp = api_fn(
            f"repos/{repo}/actions/workflows/land-gate.yml/dispatches",
            token,
            method="POST",
            body={
                "ref": base_ref or "main",
                "inputs": {"pr_number": str(pr_number), "strict": "true"},
            },
        )
        if 200 <= dcode < 300:
            return True, None, f"Dispatched `Land Gate` workflow for PR #{pr_number} on `{head_sha[:7]}`."
        if dcode not in (404, 422):
            msg = dresp.get("message") if isinstance(dresp, dict) else str(dresp)
            return False, None, f"GitHub workflow dispatch API rejected `land-gate.yml` (HTTP {dcode}: {msg})"
    code, payload = api_fn(
        f"repos/{repo}/actions/workflows/land-gate.yml/runs?head_sha={urllib.parse.quote(head_sha, safe='')}&per_page=10",
        token,
    )
    if code != 200 or not isinstance(payload, dict):
        return False, None, f"Could not list `land-gate.yml` workflow runs on `{head_sha[:7]}` (HTTP {code})"
    runs = [r for r in (payload.get("workflow_runs") or []) if isinstance(r, dict)]
    if not runs:
        return False, None, f"No `land-gate.yml` workflow run found on `{head_sha[:7]}` to re-trigger"
    failed_runs = [
        r
        for r in runs
        if str(r.get("status") or "").lower() == "completed" and str(r.get("conclusion") or "").lower() != "success"
    ]
    candidates = failed_runs or runs
    target = max(candidates, key=lambda r: int(r.get("id") or 0))
    run_id = int(target.get("id") or 0)
    if run_id <= 0:
        return False, None, f"Invalid `land-gate.yml` workflow run id on `{head_sha[:7]}`"
    rc, resp = api_fn(f"repos/{repo}/actions/runs/{run_id}/rerun", token, method="POST")
    if not (200 <= rc < 300):
        msg = resp.get("message") if isinstance(resp, dict) else str(resp)
        return False, run_id, f"GitHub rerun API rejected run `{run_id}` (HTTP {rc}: {msg})"
    return True, run_id, f"Re-triggered `Land Gate` workflow run `{run_id}` on `{head_sha[:7]}`."


def approve_fork_workflow_runs(
    repo: str,
    head_sha: str,
    token: str,
    *,
    fallback_token: str = "",
    api_fn=gh_api,
    approved_ids: set[int] | None = None,
) -> list[int]:
    if not head_sha or not token:
        return []
    seen = approved_ids or set()
    code, payload = api_fn(
        f"repos/{repo}/actions/runs?head_sha={urllib.parse.quote(head_sha, safe='')}&per_page=30",
        token,
    )
    if (code != 200 or not isinstance(payload, dict)) and fallback_token and fallback_token != token:
        code, payload = api_fn(
            f"repos/{repo}/actions/runs?head_sha={urllib.parse.quote(head_sha, safe='')}&per_page=30",
            fallback_token,
        )
    if code != 200 or not isinstance(payload, dict):
        return []
    approved: list[int] = []
    for run in payload.get("workflow_runs") or []:
        if not isinstance(run, dict):
            continue
        if str(run.get("event") or "").lower() != "pull_request":
            continue
        status = str(run.get("status") or "").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if status != "action_required" and conclusion != "action_required":
            continue
        run_id = int(run.get("id") or 0)
        if run_id <= 0 or run_id in seen:
            continue
        rc, _ = api_fn(f"repos/{repo}/actions/runs/{run_id}/approve", token, method="POST")
        if not (200 <= rc < 300) and fallback_token and fallback_token != token:
            rc, _ = api_fn(f"repos/{repo}/actions/runs/{run_id}/approve", fallback_token, method="POST")
        if 200 <= rc < 300:
            approved.append(run_id)
    return approved


def wait_for_required_checks(
    repo: str,
    head_sha: str,
    token: str,
    *,
    approve_token: str = "",
    api_fn=gh_api,
    sleep_fn=time.sleep,
    time_fn=time.monotonic,
    timeout_s: float = 600.0,
    poll_interval_s: float = 10.0,
    has_land_bot_token: bool = True,
    no_trigger_grace_s: float = 45.0,
    required: tuple[tuple[str, tuple[str, ...]], ...] = LAND_REQUIRED_CHECKS,
    ignore_failed_run_ids: set[int] | frozenset[int] | None = None,
    rerun_grace_s: float = 60.0,
    fork_sync_grace_s: float = 60.0,
) -> tuple[bool, str]:
    deadline = time_fn() + timeout_s
    start = time_fn()
    check_names = ", ".join(f"`{label}`" for label, _ in required)
    approved_fork_runs: set[int] = set()
    while True:
        now = time_fn()
        active_ignore = ignore_failed_run_ids if (ignore_failed_run_ids and (now - start) < rerun_grace_s) else None
        res = evaluate_required_checks(
            repo,
            head_sha,
            token,
            api_fn=api_fn,
            required=required,
            ignore_failed_run_ids=active_ignore,
        )
        if res["ok"]:
            return True, f"All required checks ({check_names}) passed on `{head_sha[:7]}`."
        if res.get("api_error") == 422 and (now - start) < fork_sync_grace_s and now < deadline:
            sleep_fn(poll_interval_s)
            continue
        only_action_required = (
            res["any_failed"]
            and not res.get("api_error")
            and all(
                v["ok"] or v["status"] in ("pending", "missing", "action_required")
                for v in res["checks"].values()
            )
            and any(v["status"] == "action_required" for v in res["checks"].values())
        )
        if (res["total_runs"] == 0 or only_action_required) and (now - start) < fork_sync_grace_s:
            primary_approve = (approve_token or "").strip() or token
            fallback_approve = token if primary_approve != token else ""
            newly_approved = approve_fork_workflow_runs(
                repo,
                head_sha,
                primary_approve,
                fallback_token=fallback_approve,
                api_fn=api_fn,
                approved_ids=approved_fork_runs,
            )
            if newly_approved:
                approved_fork_runs.update(newly_approved)
                if now < deadline:
                    sleep_fn(poll_interval_s)
                    continue
        if only_action_required and approved_fork_runs and (now - start) < rerun_grace_s and now < deadline:
            sleep_fn(poll_interval_s)
            continue
        if res["any_failed"]:
            failed = ", ".join(f"`{k}`={v['status']}" for k, v in res["checks"].items() if not v["ok"])
            return False, f"Required check(s) failed on `{head_sha[:7]}`: {failed}."
        now = time_fn()
        if not has_land_bot_token and res["total_runs"] == 0 and (now - start) >= no_trigger_grace_s:
            return (
                False,
                f"No CI check runs appeared on `{head_sha[:7]}` after {int(now - start)}s. "
                "GitHub does not trigger workflows from commits pushed with default `GITHUB_TOKEN`; "
                "configure `LAND_BOT_TOKEN` in Environment `production-land` (or re-trigger CI on the PR branch, then re-run `/confirm` and `/land`).",
            )
        if now >= deadline:
            pending = ", ".join(f"`{k}`={v['status']}" for k, v in res["checks"].items() if not v["ok"])
            return False, f"Timed out waiting for required checks on `{head_sha[:7]}` ({pending})."
        sleep_fn(poll_interval_s)


def execute_land(
    repo: str,
    pr_number: int,
    actor: str,
    token: str,
    *,
    checks_token: str | None = None,
    dry_run: bool = False,
    lite: bool = False,
    hf_read_token: str = "",
    hf_write_token: str = "",
    has_land_bot_token: bool = True,
    discord_webhook: str | None = None,
    run_url: str = "",
    repo_root: Path = REPO_ROOT,
    api_fn=gh_api,
    hf_opener=None,
    is_maintainer_fn=None,
    is_land_maintainer_fn=None,
    list_files_fn=None,
    existing_tasks_fn=pr_overview.existing_tasks_on_base,
    fetch_file_fn=None,
    publish_meta_fn=run_publish_meta,
    push_admitted_fn=push_admitted_release_commit,
    close_superseded_hf_fn=close_superseded_hf_prs,
    discord_post_fn=discord_notify.post_thread_embed,
    sleep_fn=time.sleep,
    time_fn=time.monotonic,
    ci_timeout_s: float = 600.0,
    ci_poll_interval_s: float = 10.0,
) -> int:
    eff_checks_token = (checks_token or "").strip() or token
    secrets_to_scrub = [
        token,
        eff_checks_token,
        _git_auth_header(token) if token else "",
        base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii") if token else "",
        hf_read_token,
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

    plan = run_preflight(
        repo,
        pr_number,
        actor,
        token,
        checks_token=eff_checks_token,
        dry_run=dry_run,
        lite=lite,
        hf_read_token=hf_read_token,
        hf_write_token=hf_write_token,
        api_fn=api_fn,
        hf_opener=hf_opener,
        is_maintainer_fn=is_maintainer_fn,
        is_land_maintainer_fn=is_land_maintainer_fn,
        list_files_fn=list_files_fn,
        existing_tasks_fn=existing_tasks_fn,
        fetch_file_fn=fetch_file_fn,
        sleep_fn=sleep_fn,
    )
    if not plan["ok"]:
        report = scrub_secrets(
            render_preflight_report(plan, pr_number=pr_number, actor=actor, dry_run=dry_run, lite=lite, run_url=run_url),
            secrets_to_scrub,
        )
        post_canary_comment(repo, pr_number, report, token, api_fn=api_fn)
        return 1

    if dry_run:
        report = scrub_secrets(
            render_preflight_report(plan, pr_number=pr_number, actor=actor, dry_run=True, lite=lite, run_url=run_url),
            secrets_to_scrub,
        )
        post_canary_comment(repo, pr_number, report, token, api_fn=api_fn)
        return 0

    pr = plan["pr"]
    pr_title = str(pr.get("title") or f"PR #{pr_number}")
    pr_url = str(pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_number}")
    head_sha = plan["head_sha"]
    pr_kind = plan["pr_kind"]
    task_id = plan["task_id"]
    source_root = str(plan.get("source_root") or "tasks")
    target_root = str(plan.get("target_root") or "tasks")
    target_release = str(plan.get("target_release") or "admitted")
    is_lite = target_release == "lite"
    cmd_label = "/land --lite" if is_lite else "/land"
    completed_steps: list[str] = []
    hf_completed = False
    hf_summary = ""

    if plan["has_data_json"]:
        hf_info = plan["hf_info"] or {}
        split_overrides = {task_id: ("lite" if (is_lite or source_root == "lite") else "core")} if task_id else None
        pub_params = inspect.signature(publish_meta_fn).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in pub_params.values())

        def _call_publish_meta(tier_name: str) -> tuple[bool, str]:
            kwargs = {}
            if "splits" in pub_params or accepts_kwargs:
                kwargs["splits"] = split_overrides
            if "tier" in pub_params or accepts_kwargs:
                kwargs["tier"] = tier_name
            return publish_meta_fn(repo_root, hf_write_token, **kwargs)

        expected_binding = str(hf_info.get("hf_binding") or "")
        if hf_info.get("mode") == "dual":
            tier_summaries: list[str] = []
            verified_remotes: dict[str, dict | None] = {"runtime": None, "admit": None}
            for tname, tinfo in (hf_info.get("tiers") or {}).items():
                trepo = tinfo["hf_repo"]
                if tinfo.get("state") == "already_merged":
                    completed_steps.append(f"{tname.title()} HF PR merge skipped (`{trepo}` `main` already matched `data.json`).")
                else:
                    tpr = int(tinfo["hf_pr_num"])
                    mcode, mresp = merge_hf_pr(
                        trepo,
                        tpr,
                        hf_write_token,
                        comment=f"Merged via FrontierWork {cmd_label} for GitHub PR #{pr_number} ({head_sha[:7]}) by @{actor}.",
                        opener=hf_opener,
                    )
                    if mcode == 409:
                        chk_ok, chk_msg, _ = pr_overview.verify_hf_manifest(
                            task_id, plan["data_json"], trepo, "main", hf_write_token, tier=tname, opener=hf_opener
                        )
                        if not chk_ok:
                            _post_err(
                                f"`{cmd_label}` Failed at Step 1 ({tname.title()} HF PR Conflict) — PR #{pr_number}",
                                f"HF PR `refs/pr/{tpr}` on `{trepo}` returned HTTP 409 and `main` does not match: {chk_msg}",
                            )
                            return 1
                        completed_steps.append(f"{tname.title()} HF PR `refs/pr/{tpr}` already merged on `{trepo}` `main`.")
                    elif not (200 <= mcode < 300):
                        _post_err(
                            f"`{cmd_label}` Failed at Step 1 ({tname.title()} HF PR Merge) — PR #{pr_number}",
                            f"Could not merge {tname} HF PR `refs/pr/{tpr}` on `{trepo}` (HTTP {mcode}): `{mresp}`",
                        )
                        return 1
                    else:
                        completed_steps.append(f"Merged {tname} HF PR `refs/pr/{tpr}` into `{trepo}` `main`.")

                main_ok = False
                main_msg = ""
                main_rem = None
                for attempt in range(3):
                    main_ok, main_msg, main_rem = pr_overview.verify_hf_manifest(
                        task_id,
                        plan["data_json"],
                        trepo,
                        "main",
                        hf_write_token,
                        tier=tname,
                        opener=hf_opener,
                    )
                    if main_ok:
                        break
                    if attempt < 2:
                        sleep_fn(2)
                if not main_ok:
                    _post_err(
                        f"`{cmd_label}` Failed at Step 2 ({tname.title()} HF `main` Manifest Verification) — PR #{pr_number}",
                        f"Manifest verification on `{trepo}` `main` failed after merge: {main_msg}",
                    )
                    return 1
                verified_remotes[tname] = main_rem
                tier_summaries.append(f"{tname}: `{trepo}` `main` ({main_msg})")
                completed_steps.append(f"Verified `{tname}` `manifest.json` on `{trepo}` `main` matches `data.json` SHA-256.")

                meta_ok, meta_out = _call_publish_meta(tname)
                if not meta_ok:
                    _post_err(
                        f"`{cmd_label}` Failed at Step 3 ({tname.title()} HF Dataset Card Refresh) — PR #{pr_number}",
                        f"`skills/sync-data/sync.py publish-meta --tier {tname} --direct` failed:\n```\n{meta_out}\n```",
                    )
                    return 1
                completed_steps.append(f"Refreshed `{trepo}` dataset metadata (`publish-meta --tier {tname} --direct`).")

            final_ok, final_msg, final_meta = pr_overview.verify_hf_dual_manifests(
                task_id,
                plan["data_json"],
                "",
                hf_write_token,
                force_main=True,
                verify_blobs=True,
                opener=hf_opener,
            )
            if not final_ok:
                _post_err(
                    f"`{cmd_label}` Failed at Step 3 (Final Dual-Repo Main Verification) — PR #{pr_number}",
                    f"Final dual-repo `main` check failed before GitHub release: {final_msg}",
                )
                return 1
            actual_binding = str(final_meta.get("binding") or "")
            if expected_binding and actual_binding != expected_binding:
                _post_err(
                    f"`{cmd_label}` Failed at Step 3 (HF Archive Binding Drift) — PR #{pr_number}",
                    f"Post-merge HF archive digest `{actual_binding or 'missing'}` does not match preflight/confirmed digest `{expected_binding}`; aborting GitHub release.",
                )
                return 1
            for tname, tinfo in (hf_info.get("tiers") or {}).items():
                trepo = tinfo["hf_repo"]
                if task_id and hf_write_token and close_superseded_hf_fn is not None:
                    keep_num = None if tinfo.get("state") == "already_merged" else tinfo.get("hf_pr_num")
                    closed_hf = close_superseded_hf_fn(
                        trepo,
                        task_id,
                        keep_num,
                        hf_write_token,
                        pr_number=pr_number,
                        opener=hf_opener,
                    )
                    if closed_hf:
                        refs_s = ", ".join(f"`refs/pr/{n}`" for n in closed_hf)
                        completed_steps.append(f"Closed superseded {tname} HF PR(s) on `{trepo}` for `{task_id}`: {refs_s}.")
            hf_completed = True
            hf_summary = " · ".join(tier_summaries)
        else:
            if hf_info.get("state") == "already_merged":
                completed_steps.append(f"HF PR merge skipped (`{DEFAULT_HF_REPO}` `main` already matched `data.json`).")
            else:
                hf_pr_num = int(hf_info["hf_pr_num"])
                mcode, mresp = merge_hf_pr(
                    DEFAULT_HF_REPO,
                    hf_pr_num,
                    hf_write_token,
                    comment=f"Merged via FrontierWork {cmd_label} for GitHub PR #{pr_number} ({head_sha[:7]}) by @{actor}.",
                    opener=hf_opener,
                )
                if not (200 <= mcode < 300 or mcode == 409):
                    _post_err(
                        f"`{cmd_label}` Failed at Step 1 (HF PR Merge) — PR #{pr_number}",
                        f"Could not merge HF PR `refs/pr/{hf_pr_num}` on `{DEFAULT_HF_REPO}` (HTTP {mcode}): `{mresp}`",
                    )
                    return 1
                completed_steps.append(f"Merged HF PR `refs/pr/{hf_pr_num}` into `{DEFAULT_HF_REPO}` `main`.")

            meta_ok, meta_out = _call_publish_meta("runtime")
            if not meta_ok:
                _post_err(
                    f"`{cmd_label}` Failed at Step 2 (HF Dataset Card Refresh) — PR #{pr_number}",
                    f"`skills/sync-data/sync.py publish-meta --direct` failed:\n```\n{meta_out}\n```",
                )
                return 1
            completed_steps.append("Refreshed HF dataset metadata (`skills/sync-data/sync.py publish-meta --direct`).")

            main_ok = False
            main_msg = ""
            main_rem = None
            for attempt in range(3):
                main_ok, main_msg, main_rem = pr_overview.verify_hf_manifest(
                    task_id,
                    plan["data_json"],
                    DEFAULT_HF_REPO,
                    "main",
                    hf_write_token,
                    opener=hf_opener,
                )
                if main_ok:
                    break
                if attempt < 2:
                    sleep_fn(2)
            if not main_ok:
                _post_err(
                    f"`{cmd_label}` Failed at Step 3 (HF `main` Manifest Verification) — PR #{pr_number}",
                    f"Manifest verification on `{DEFAULT_HF_REPO}` `main` failed after merge: {main_msg}",
                )
                return 1
            actual_binding = pr_overview.hf_binding_digest(main_rem, runtime_repo=DEFAULT_HF_REPO)
            if expected_binding and actual_binding != expected_binding:
                _post_err(
                    f"`{cmd_label}` Failed at Step 3 (HF Archive Binding Drift) — PR #{pr_number}",
                    f"Post-merge HF archive digest `{actual_binding or 'missing'}` does not match preflight/confirmed digest `{expected_binding}`; aborting GitHub release.",
                )
                return 1
            hf_completed = True
            hf_summary = f"Verified on `{DEFAULT_HF_REPO}` `main` ({main_msg})"
            completed_steps.append(f"Verified `manifest.json` on `{DEFAULT_HF_REPO}` `main` matches `data.json` SHA-256.")
            if task_id and hf_write_token and close_superseded_hf_fn is not None:
                closed_hf = close_superseded_hf_fn(
                    DEFAULT_HF_REPO,
                    task_id,
                    hf_info.get("hf_pr_num"),
                    hf_write_token,
                    pr_number=pr_number,
                    opener=hf_opener,
                )
                if closed_hf:
                    refs_s = ", ".join(f"`refs/pr/{n}`" for n in closed_hf)
                    completed_steps.append(f"Closed superseded HF PR(s) for `{task_id}`: {refs_s}.")

    merge_sha = head_sha
    if pr_kind == "new task":
        if source_root == target_root and plan["current_release"] == target_release:
            completed_steps.append(f'`{target_root}/{task_id}/task.toml` already had `release = "{target_release}"`.')
        else:
            head_ref = str((pr.get("head") or {}).get("ref") or "")
            try:
                push_kwargs = {
                    "repo": repo,
                    "pr": pr,
                    "task_id": task_id,
                    "expected_head_sha": head_sha,
                    "token": token,
                    "repo_root": repo_root,
                }
                push_params = inspect.signature(push_admitted_fn).parameters
                accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in push_params.values())
                if accepts_var_kw or "source_root" in push_params:
                    push_kwargs["source_root"] = source_root
                if accepts_var_kw or "target_release" in push_params:
                    push_kwargs["target_release"] = target_release
                new_sha = push_admitted_fn(**push_kwargs)
            except ForkPushBlockedError as exc:
                fallback_md = scrub_secrets(
                    render_fork_fallback_comment(
                        pr_number=pr_number,
                        task_id=task_id,
                        head_ref=head_ref,
                        hf_completed=hf_completed,
                        reason=str(exc),
                        source_root=source_root,
                        target_release=target_release,
                        run_url=run_url,
                    ),
                    secrets_to_scrub,
                )
                post_canary_comment(repo, pr_number, fallback_md, token, api_fn=api_fn)
                return 1
            except Exception as exc:
                _post_err(
                    f'`{cmd_label}` Failed at Step 4 (`release = "{target_release}"`) — PR #{pr_number}',
                    f'Failed while preparing `release = "{target_release}"` commit: {exc}',
                )
                return 1
            if new_sha != head_sha:
                merge_sha = new_sha
                if source_root != target_root:
                    completed_steps.append(
                        f'Moved `{source_root}/{task_id}` -> `{target_root}/{task_id}` and committed `[metadata].release = "{target_release}"` (`{merge_sha[:7]}`) to `{head_ref}`.'
                    )
                else:
                    completed_steps.append(
                        f'Committed `[metadata].release = "{target_release}"` (`{merge_sha[:7]}`) to `{head_ref}`.'
                    )
    if pr_kind == "new task" or (pr_kind == "task fix" and plan["has_data_json"]):
        stale_land_ids: set[int] = set()
        if merge_sha == head_sha:
            pre_land = evaluate_required_checks(
                repo,
                merge_sha,
                eff_checks_token,
                api_fn=api_fn,
                required=LAND_REQUIRED_CHECKS,
            )
            land_info = (pre_land.get("checks") or {}).get("Land Gate") or {}
            if not pre_land.get("api_error") and not land_info.get("ok") and land_info.get("status") not in ("pending", "missing"):
                stale_land_ids = set(land_info.get("failed_run_ids") or ())
                rerun_ok, _, rerun_msg = rerun_land_gate_workflow(
                    repo,
                    merge_sha,
                    eff_checks_token,
                    pr_number=pr_number,
                    base_ref=plan["base_ref"],
                    api_fn=api_fn,
                )
                if not rerun_ok:
                    _post_err(
                        f"`{cmd_label}` Failed at Step 4 (Re-trigger `Land Gate`) — PR #{pr_number}",
                        f"{rerun_msg}. Manually re-run the `Land Gate` workflow on PR #{pr_number}, then re-run `{cmd_label}`.",
                    )
                    return 1
                completed_steps.append(rerun_msg)
        ci_ok, ci_msg = wait_for_required_checks(
            repo,
            merge_sha,
            eff_checks_token,
            approve_token=token,
            api_fn=api_fn,
            sleep_fn=sleep_fn,
            time_fn=time_fn,
            timeout_s=ci_timeout_s,
            poll_interval_s=ci_poll_interval_s,
            has_land_bot_token=has_land_bot_token,
            required=LAND_REQUIRED_CHECKS,
            ignore_failed_run_ids=stale_land_ids,
        )
        if not ci_ok:
            _post_err(
                f"`{cmd_label}` Failed at Step 4 (Post-Bump CI Wait) — PR #{pr_number}",
                ci_msg,
            )
            return 1
        completed_steps.append(ci_msg)

    merge_code, merge_resp = api_fn(
        f"repos/{repo}/pulls/{pr_number}/merge",
        token,
        method="PUT",
        body={
            "merge_method": "squash",
            "sha": merge_sha,
            "commit_title": f"{pr_title} (#{pr_number})",
        },
    )
    if merge_code != 200 or not isinstance(merge_resp, dict) or not merge_resp.get("merged"):
        msg = merge_resp.get("message") if isinstance(merge_resp, dict) else str(merge_resp)
        _post_err(
            f"`{cmd_label}` Failed at Step 5 (GitHub Squash-Merge) — PR #{pr_number}",
            f"Squash-merge rejected for exact commit `{merge_sha}` (HTTP {merge_code}): `{msg}`",
        )
        return 1
    merged_sha = str(merge_resp.get("sha") or merge_sha)
    completed_steps.append(f"Squash-merged PR #{pr_number} into `{plan['base_ref']}` (merge commit `{merged_sha[:12]}`).")

    try:
        set_pr_state_label(repo, pr_number, None, eff_checks_token, api_fn=api_fn)
    except Exception:
        pass

    proposal = plan.get("proposal")
    if pr_kind == "new task" and isinstance(proposal, dict) and proposal.get("number"):
        prop_num = int(proposal["number"])
        if str(proposal.get("state") or "open").lower() != "closed":
            try:
                close_code, _ = api_fn(
                    f"repos/{repo}/issues/{prop_num}",
                    eff_checks_token,
                    method="PATCH",
                    body={"state": "closed", "state_reason": "completed"},
                )
                if 200 <= close_code < 300:
                    task_ref = f"`{target_root}/{task_id}/`" if task_id else f"PR #{pr_number}"
                    post_canary_comment(
                        repo,
                        prop_num,
                        f"Landed into {task_ref} (`release = \"{target_release}\"`) via PR #{pr_number} (`{merged_sha[:12]}`). Closing this proposal issue.\n",
                        eff_checks_token,
                        api_fn=api_fn,
                    )
                    completed_steps.append(f"Closed linked Proposal Issue #{prop_num}.")
            except Exception:
                pass
        try:
            revoke_res = gdrive_intake.revoke_intake_folder(prop_num, reason=f"landed via PR #{pr_number}")
            if revoke_res.get("ok") and revoke_res.get("status") == "revoked":
                completed_steps.append(
                    f"Revoked external Google Drive intake access on `{revoke_res.get('folder_name') or f'issue-{prop_num}'}`."
                )
        except Exception:
            pass

    land_marker = f"<!-- frontierwork-pr-landed:sha={merged_sha}:by={sanitize_marker_value(actor, 64)} -->"
    title_suffix = (
        (" to Lite (0 pts)" if is_lite else " & Admitted")
        if pr_kind == "new task"
        else ""
    )
    summary_lines = [
        land_marker,
        f"### PR #{pr_number} Landed{title_suffix}",
        "",
        f"Landed by @{actor.lstrip('@')} (`{pr_kind}`) into `{plan['base_ref']}` at commit `{merged_sha}`.",
        "",
        *[f"- ✅ {step}" for step in completed_steps],
    ]
    if run_url:
        summary_lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
    post_canary_comment(
        repo,
        pr_number,
        scrub_secrets("\n".join(summary_lines).strip() + "\n", secrets_to_scrub),
        token,
        api_fn=api_fn,
    )

    if isinstance(proposal, dict) and proposal.get("number"):
        webhook = os.environ.get("DISCORD_WEBHOOK_URL", "") if discord_webhook is None else discord_webhook
        if webhook.strip():
            _, thread_id = find_proposal_discord_thread(repo, int(proposal["number"]), token, api_fn=api_fn)
            if thread_id:
                embed = discord_notify.build_pr_landed_embed(
                    pr_number=pr_number,
                    pr_title=pr_title,
                    pr_url=pr_url,
                    merge_sha=merged_sha,
                    actor=actor,
                    task_id=task_id,
                    task_path=f"{target_root}/{task_id}" if task_id else "",
                    release=target_release,
                    hf_status=hf_summary,
                )
                discord_post_fn(webhook, thread_id=thread_id, embed=embed)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pr_land.py")
    parser.add_argument("--mode", choices=("gate", "land"), required=True)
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
    dry_run = os.environ.get("DRY_RUN", "false").strip().lower() == "true"
    lite = os.environ.get("LAND_LITE", "false").strip().lower() == "true"
    actor = os.environ.get("LAND_ACTOR", "").strip()
    checks_token = os.environ.get("GH_CHECKS_TOKEN", "").strip() or token
    hf_write_token = os.environ.get("HF_WRITE_TOKEN", "").strip()
    hf_read_token = os.environ.get("HF_TOKEN", "").strip()
    has_land_bot = os.environ.get("HAS_LAND_BOT_TOKEN", "true").strip().lower() != "false"
    run_url = os.environ.get("RUN_URL", "").strip()
    if pr_number <= 0:
        print("Missing PR_NUMBER", file=sys.stderr)
        return 1
    return execute_land(
        repo,
        pr_number,
        actor,
        token,
        checks_token=checks_token,
        dry_run=dry_run,
        lite=lite,
        hf_read_token=hf_read_token,
        hf_write_token=hf_write_token,
        has_land_bot_token=has_land_bot,
        run_url=run_url,
    )


if __name__ == "__main__":
    raise SystemExit(main())
