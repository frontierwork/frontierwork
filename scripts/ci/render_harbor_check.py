#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import cancel_workflow_run, gh_api, scrub_secrets, upsert_sticky_comment

RUBRIC_MARKER = "<!-- frontierwork-pr-rubric-review -->"


def extract_checks(report: dict) -> tuple[dict[str, dict], float | None, str]:
    if not isinstance(report, dict):
        return {}, None, "Empty report"
    if isinstance(report.get("checks"), dict) and report["checks"]:
        return report["checks"], report.get("estimated_cost_usd"), str(report.get("error") or "")
    results = report.get("results")
    if isinstance(results, list) and results:
        first = results[0] if isinstance(results[0], dict) else {}
        checks = first.get("checks") if isinstance(first.get("checks"), dict) else {}
        cost = report.get("total_cost_usd")
        if cost is None:
            cost = first.get("cost_usd")
        return checks, cost, str(first.get("error") or "")
    return {}, None, str(report.get("error") or "No checks in report")


def find_report_file(jobs_dir: Path) -> Path | None:
    if not jobs_dir.exists():
        return None
    if jobs_dir.is_file():
        return jobs_dir
    for cand in sorted(jobs_dir.rglob("check_report.json")):
        return cand
    return None


def _cell(text: str) -> str:
    return " ".join(str(text or "").split()).replace("|", "\\|")


def render_markdown(
    *,
    task_path: str,
    head_sha: str,
    agent: str,
    model: str,
    effort: str,
    checks: dict[str, dict],
    cost_usd: float | None,
    error_msg: str,
    run_url: str,
    trace_tail: str,
) -> tuple[str, int, int]:
    meta_parts = [f"commit `{head_sha[:7]}`" if head_sha else "", f"agent `{agent}`", f"model `{model}`"]
    if effort:
        meta_parts.append(f"effort `{effort}`")
    if isinstance(cost_usd, (int, float)):
        meta_parts.append(f"est. cost `${cost_usd:.4f}`")
    meta_line = " · ".join(p for p in meta_parts if p)

    lines = [
        RUBRIC_MARKER,
        f"### FrontierWork Task Implementation Review — `{task_path}`",
        "",
    ]

    if not checks:
        lines.extend([
            f"⚠️ **Review did not produce structured checks** ({meta_line})",
            "",
            f"`{error_msg or 'No check_report.json generated'}`",
        ])
        if run_url:
            lines.extend(["", f"<sub>[Workflow run]({run_url})</sub>"])
        return "\n".join(lines).strip() + "\n", 0, 1

    failed: list[tuple[str, str]] = []
    passed: list[tuple[str, str]] = []
    other: list[tuple[str, str, str]] = []
    for name, item in checks.items():
        if not isinstance(item, dict):
            continue
        outcome = str(item.get("outcome") or "").strip().lower()
        explanation = str(item.get("explanation") or "").strip()
        if outcome == "fail":
            failed.append((name, explanation))
        elif outcome == "pass":
            passed.append((name, explanation))
        else:
            other.append((name, outcome or "n/a", explanation))

    total = len(failed) + len(passed) + len(other)
    status_icon = "✅" if not failed else "❌"
    lines.append(f"{status_icon} **{len(passed)}/{total} passed · {len(failed)} failed** ({meta_line})")
    lines.append("")

    if failed:
        lines.extend([
            f"#### ❌ Failed ({len(failed)})",
            "",
            "| Criterion | Explanation |",
            "|---|---|",
        ])
        for name, exp in failed:
            lines.append(f"| `{name}` | {_cell(exp)} |")
        lines.append("")

    if passed:
        lines.extend([
            f"<details><summary>✅ Passed ({len(passed)})</summary>",
            "",
            "| Criterion | Explanation |",
            "|---|---|",
        ])
        for name, exp in passed:
            lines.append(f"| `{name}` | {_cell(exp)} |")
        lines.extend(["", "</details>", ""])

    if other:
        lines.extend([
            f"<details><summary>⚪ Not Applicable / Other ({len(other)})</summary>",
            "",
            "| Criterion | Outcome | Explanation |",
            "|---|---|---|",
        ])
        for name, out, exp in other:
            lines.append(f"| `{name}` | `{out}` | {_cell(exp)} |")
        lines.extend(["", "</details>", ""])

    if trace_tail:
        safe_trace = trace_tail.replace("```", "`` `")
        lines.extend([
            "<details><summary>Agent Trace (tail)</summary>",
            "",
            "```text",
            safe_trace,
            "```",
            "",
            "</details>",
            "",
        ])

    footer = f"<sub>[Workflow run]({run_url}) · Advisory Harbor rubric review (`rubrics/task-implementation.toml`).</sub>" if run_url else ""
    if footer:
        lines.append(footer)
    return "\n".join(lines).strip() + "\n", len(passed), len(failed)


def check_pr_head_current(
    repo: str,
    pr_number: int,
    expected_sha: str,
    token: str,
    *,
    api_fn=gh_api,
) -> tuple[bool, str, str]:
    if not repo or pr_number <= 0 or not expected_sha or not token:
        return True, "unknown", expected_sha
    code, pr = api_fn(f"repos/{repo}/pulls/{pr_number}", token)
    if code != 200 or not isinstance(pr, dict):
        return True, "unknown", expected_sha
    state = str(pr.get("state") or "open").lower()
    latest_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    if state != "open":
        return False, state, latest_sha
    if latest_sha and latest_sha != expected_sha:
        return False, state, latest_sha
    return True, state, latest_sha or expected_sha


def publish_or_supersede(
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    md: str,
    passed_n: int,
    failed_n: int,
    token: str,
    run_id: str = "",
    summary_path: str = "",
    api_fn=gh_api,
) -> tuple[int, bool]:
    if pr_number > 0 and token and repo and head_sha:
        is_current, pr_state, latest_sha = check_pr_head_current(
            repo, pr_number, head_sha, token, api_fn=api_fn
        )
        if not is_current:
            note_lines = [
                f"### Superseded Rubric Review — PR #{pr_number}",
                "",
                f"- **Reviewed Commit**: `{head_sha[:7]}` ({passed_n} passed, {failed_n} failed)",
                f"- **Current PR State**: `{pr_state}` at `{latest_sha[:7] if latest_sha else 'unknown'}`",
                "- **Action**: Preserved existing sticky PR comment without overwriting and requested workflow cancellation.",
            ]
            if summary_path:
                with Path(summary_path).open("a", encoding="utf-8") as handle:
                    handle.write("\n".join(note_lines) + "\n")
            if run_id:
                cancel_workflow_run(repo, run_id, token, api_fn=api_fn)
            print(
                json.dumps(
                    {
                        "passed": passed_n,
                        "failed": failed_n,
                        "superseded": True,
                        "current_state": pr_state,
                        "current_sha": latest_sha,
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 0, True

    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write(md + "\n")

    if pr_number > 0:
        if token and repo:
            upsert_sticky_comment(repo, pr_number, RUBRIC_MARKER, md, token, api_fn=api_fn)
    else:
        print(md)

    print(json.dumps({"passed": passed_n, "failed": failed_n, "superseded": False}, sort_keys=True), file=sys.stderr)
    return (0 if failed_n == 0 else 1), False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="render_harbor_check.py")
    parser.add_argument("--jobs-dir", required=True)
    parser.add_argument("--task-path", required=True)
    parser.add_argument("--head-sha", default="")
    parser.add_argument("--agent", default="codex")
    parser.add_argument("--model", default="gpt-6.3-astra")
    parser.add_argument("--effort", default="")
    parser.add_argument("--trace", default="")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--post-pr", type=int, default=0)
    parser.add_argument("--summary-file", default="")
    args = parser.parse_args(argv)

    secrets_to_scrub = [
        os.environ.get("FW_PR_API_KEY", ""),
        os.environ.get("FW_PR_BASE_URL", ""),
        os.environ.get("FW_PROPOSAL_API_KEY", ""),
        os.environ.get("FW_PROPOSAL_BASE_URL", ""),
        os.environ.get("OPENAI_API_KEY", ""),
        os.environ.get("OPENAI_BASE_URL", ""),
        os.environ.get("ANTHROPIC_API_KEY", ""),
        os.environ.get("ANTHROPIC_BASE_URL", ""),
        os.environ.get("GEMINI_API_KEY", ""),
    ]

    report_path = find_report_file(Path(args.jobs_dir))
    checks: dict[str, dict] = {}
    cost_usd = None
    error_msg = ""
    if report_path and report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            checks, cost_usd, error_msg = extract_checks(report)
        except Exception as exc:
            error_msg = f"Failed to parse check_report.json: {exc}"
    else:
        error_msg = "check_report.json not found in Harbor job directory"

    trace_tail = ""
    if args.trace and Path(args.trace).is_file():
        raw_trace = Path(args.trace).read_text(encoding="utf-8", errors="replace")
        scrubbed_trace = scrub_secrets(raw_trace, secrets_to_scrub)
        trace_lines = scrubbed_trace.splitlines()[-80:]
        trace_tail = "\n".join(trace_lines)[-4000:]

    md, passed_n, failed_n = render_markdown(
        task_path=args.task_path,
        head_sha=args.head_sha,
        agent=args.agent,
        model=args.model,
        effort=args.effort,
        checks=checks,
        cost_usd=cost_usd,
        error_msg=scrub_secrets(error_msg, secrets_to_scrub),
        run_url=args.run_url,
        trace_tail=trace_tail,
    )
    md = scrub_secrets(md, secrets_to_scrub)

    summary_path = args.summary_file or os.environ.get("GITHUB_STEP_SUMMARY", "")
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    run_id = args.run_id.strip() or os.environ.get("GITHUB_RUN_ID", "").strip()
    rc, _ = publish_or_supersede(
        repo=repo,
        pr_number=args.post_pr,
        head_sha=args.head_sha,
        md=md,
        passed_n=passed_n,
        failed_n=failed_n,
        token=token,
        run_id=run_id,
        summary_path=summary_path,
    )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
