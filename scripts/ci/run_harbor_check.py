#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import normalize_base_url, scrub_secrets


def _provider_family(agent: str, model: str) -> str:
    low = (model or "").lower()
    if agent == "claude-code" or low.startswith(("anthropic/", "claude-")):
        return "anthropic"
    if agent == "gemini-cli" or low.startswith(("gemini/", "google/", "gemini-")):
        return "gemini"
    return "openai"


def build_agent_env(agent: str, model: str, base_env: dict[str, str]) -> dict[str, str]:
    env = dict(base_env)
    family = _provider_family(agent, model)
    pr_key = env.get("FW_PR_API_KEY", "").strip() or env.get("FW_PROPOSAL_API_KEY", "").strip()
    pr_url = env.get("FW_PR_BASE_URL", "").strip() or env.get("FW_PROPOSAL_BASE_URL", "").strip()

    if family == "anthropic":
        key = pr_key or env.get("ANTHROPIC_API_KEY", "").strip()
        if key:
            env["ANTHROPIC_API_KEY"] = key
        norm = normalize_base_url(pr_url or env.get("ANTHROPIC_BASE_URL", ""), "anthropic")
        if norm:
            env["ANTHROPIC_BASE_URL"] = norm
        else:
            env.pop("ANTHROPIC_BASE_URL", None)
    elif family == "gemini":
        key = pr_key or env.get("GEMINI_API_KEY", "").strip()
        if key:
            env["GEMINI_API_KEY"] = key
        norm = (pr_url or env.get("GOOGLE_GEMINI_BASE_URL", "")).strip().rstrip("/")
        if norm:
            env["GOOGLE_GEMINI_BASE_URL"] = norm
        else:
            env.pop("GOOGLE_GEMINI_BASE_URL", None)
    else:
        key = pr_key or env.get("OPENAI_API_KEY", "").strip()
        if key:
            env["OPENAI_API_KEY"] = key
        norm = normalize_base_url(pr_url or env.get("OPENAI_BASE_URL", ""), "openai")
        if norm:
            env["OPENAI_BASE_URL"] = norm
        else:
            env.pop("OPENAI_BASE_URL", None)
    return env


def write_job_config(path: Path, setup_timeout_multiplier: float = 3.0) -> Path:
    path.write_text(
        json.dumps({"agent_setup_timeout_multiplier": setup_timeout_multiplier}, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def collect_trial_diagnostics(jobs_dir: Path, max_chars: int = 4000) -> str:
    if not jobs_dir.is_dir():
        return ""
    chunks: list[str] = []
    patterns = (
        "**/agent/setup/stdout.txt",
        "**/agent/setup/stderr.txt",
        "**/exception.txt",
    )
    for pattern in patterns:
        for file_path in sorted(jobs_dir.glob(pattern)):
            if not file_path.is_file():
                continue
            text = file_path.read_text(encoding="utf-8", errors="replace").strip()
            if not text:
                continue
            rel = file_path.relative_to(jobs_dir).as_posix()
            chunks.append(f"--- {rel} ---\n{text[-1500:]}")
    if not chunks:
        return ""
    return "\n\n".join(chunks)[-max_chars:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_harbor_check.py")
    parser.add_argument("--rubric", required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--task-dir", required=True)
    parser.add_argument("--jobs-dir", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="")
    parser.add_argument("--setup-timeout-multiplier", type=float, default=3.0)
    parser.add_argument("--trace-out", default="trace.log")
    args = parser.parse_args(argv)

    env = build_agent_env(args.agent, args.model, dict(os.environ))
    secrets_to_scrub = [
        env.get("FW_PR_API_KEY", ""),
        env.get("FW_PR_BASE_URL", ""),
        env.get("FW_PROPOSAL_API_KEY", ""),
        env.get("FW_PROPOSAL_BASE_URL", ""),
        env.get("OPENAI_API_KEY", ""),
        env.get("OPENAI_BASE_URL", ""),
        env.get("ANTHROPIC_API_KEY", ""),
        env.get("ANTHROPIC_BASE_URL", ""),
        env.get("GEMINI_API_KEY", ""),
        env.get("GOOGLE_GEMINI_BASE_URL", ""),
    ]

    with tempfile.TemporaryDirectory(prefix="fw-harbor-cfg-") as td:
        cfg_path = write_job_config(Path(td) / "job-config.json", args.setup_timeout_multiplier)
        cmd = [
            "harbor",
            "check",
            "-c",
            str(cfg_path),
            "-r",
            args.rubric,
            "-p",
            args.prompt,
            "-a",
            args.agent,
            "-m",
            args.model,
            "--jobs-dir",
            args.jobs_dir,
        ]
        if args.effort:
            cmd.extend(["--ak", f"reasoning_effort={args.effort}"])
        cmd.append(args.task_dir)

        done = subprocess.run(cmd, env=env, capture_output=True, text=True)

    combined = (done.stdout or "") + ("\n" if done.stdout and done.stderr else "") + (done.stderr or "")
    diag = collect_trial_diagnostics(Path(args.jobs_dir))
    if diag:
        combined = f"{combined}\n\n{diag}".strip()
    scrubbed = scrub_secrets(combined, secrets_to_scrub)
    Path(args.trace_out).write_text(scrubbed, encoding="utf-8")
    print(f"harbor check exited with code {done.returncode}")
    if done.returncode != 0:
        if diag:
            print(scrub_secrets(diag, secrets_to_scrub))
        elif scrubbed.strip():
            print(scrubbed[-3000:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
