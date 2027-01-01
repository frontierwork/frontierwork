#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import USER_AGENT, normalize_base_url, read_llm_config

DEFAULT_RUBRIC = REPO_ROOT / "rubrics" / "task-proposal.md"
DEFAULT_LLM_CONFIG = REPO_ROOT / ".github" / "llm-config.yml"
DEFAULT_TIMEOUT_SEC = 240
RETRYABLE_HTTP_CODES = frozenset({429, 502, 503, 504})
MAX_PROPOSAL_BYTES = 24000
VALID_DECISIONS = ("Accept", "Lean Accept", "Needs Clarification", "Lean Reject", "Reject")
CRITERIA_ORDER = (
    "work_grounded",
    "task_interest",
    "frontier_longevity",
    "genuine_complexity",
    "workspace_as_memory",
    "gpv_verifiability",
    "scope_and_feasibility",
)
CRITERIA_LABELS = {
    "work_grounded": "High-Bar Provenance & Workspace Coupling",
    "task_interest": "Task Interest & Benchmark Craft",
    "frontier_longevity": "Frontier Resilience & Longevity",
    "genuine_complexity": "Intrinsic Difficulty (No Artificial Traps)",
    "workspace_as_memory": "Natural Request & Knowability",
    "gpv_verifiability": "G ∧ P ∧ V Programmatic Verifiability",
    "scope_and_feasibility": "Scope, Offline Feasibility & Releasability",
}
DECISION_BADGES = {
    "Accept": "🟢 Accept",
    "Lean Accept": "🟢 Lean Accept",
    "Needs Clarification": "🟡 Needs Clarification",
    "Lean Reject": "🟠 Lean Reject",
    "Reject": "🔴 Reject",
    "Unavailable": "⚠️ Review Unavailable",
}
FRONTIER_POTENTIAL_BADGES = {
    "frontier_candidate": "🟣 **Frontier Candidate**",
    "core_candidate": "🟢 **Core Candidate**",
    "lite_at_best": "🟡 **Lite at Best**",
    "saturates_fast": "🔴 **Saturates Fast**",
    "uncertain": "⚪ **Uncertain**",
}
AUTHOR_FIT_BADGES = {
    "direct": "🟢 **Direct**",
    "adjacent": "🟡 **Adjacent**",
    "unrelated": "🔴 **Unrelated**",
    "unknown": "⚪ **Unknown**",
}
COI_BADGES = {
    "none": "**None Disclosed**",
    "disclosed": "ℹ️ **COI Disclosed**",
    "unknown": "⚪ **Not Provided**",
}


def detect_track(text: str, labels: list[str] | None = None) -> str:
    lower_labels = {lbl.lower() for lbl in (labels or [])}
    if "track-b" in lower_labels:
        return "track-b"
    if "track-a" in lower_labels:
        return "track-a"
    low = (text or "").lower()
    if "track b" in low or "领域专家共创" in low or "co-creation" in low:
        return "track-b"
    if "track a" in low or "自主工程" in low or "independent engineering" in low:
        return "track-a"
    return "unknown"


def truncate_proposal(text: str, max_bytes: int = MAX_PROPOSAL_BYTES) -> tuple[str, bool]:
    raw = (text or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return text or "", False
    cut = raw[:max_bytes].decode("utf-8", errors="ignore")
    return cut + "\n\n[Proposal truncated at 24 KB limit]", True


def build_messages(rubric_text: str, title: str, body: str, track_hint: str = "unknown") -> list[dict[str, str]]:
    clipped, _ = truncate_proposal(body)
    user_content = (
        f"Detected track hint from issue metadata: {track_hint}\n\n"
        f"<PROPOSAL>\n# {title.strip()}\n\n{clipped.strip()}\n</PROPOSAL>\n\n"
        "Return ONLY the strict JSON object matching the required output schema."
    )
    return [
        {"role": "system", "content": rubric_text.strip()},
        {"role": "user", "content": user_content},
    ]


def _extract_json_object(raw_text: str) -> dict:
    cleaned = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Model response is not a JSON object")
    return parsed


def _resolve_credentials(provider: str) -> tuple[str, str]:
    api_key = os.environ.get("FW_PROPOSAL_API_KEY", "").strip()
    base_url = os.environ.get("FW_PROPOSAL_BASE_URL", "").strip()
    if provider == "anthropic":
        api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "").strip()
        base_url = base_url or os.environ.get("ANTHROPIC_BASE_URL", "").strip()
    elif provider == "gemini":
        api_key = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        base_url = base_url or os.environ.get("GEMINI_BASE_URL", "").strip()
    else:
        api_key = api_key or os.environ.get("OPENAI_API_KEY", "").strip()
        base_url = base_url or os.environ.get("OPENAI_BASE_URL", "").strip()
    return api_key, base_url


def _resolve_timeout(timeout: int | None = None) -> int:
    if timeout is not None and timeout > 0:
        return int(timeout)
    raw = os.environ.get("FW_PROPOSAL_TIMEOUT_SEC", "").strip()
    if raw:
        try:
            parsed = int(raw)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return DEFAULT_TIMEOUT_SEC


def _read_http_error_detail(exc: urllib.error.HTTPError, limit: int = 300) -> str:
    try:
        raw = exc.read()
    except Exception:
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    text = " ".join(text.split())
    return text[:limit]


def _post_json(
    url: str,
    headers: dict[str, str],
    body: dict,
    opener=None,
    timeout: int | None = None,
    *,
    max_attempts: int = 2,
    sleep_fn=time.sleep,
) -> dict:
    eff_timeout = _resolve_timeout(timeout)
    attempts = max(1, int(max_attempts))
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers},
        method="POST",
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    for attempt in range(1, attempts + 1):
        try:
            with open_fn(req, timeout=eff_timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = _read_http_error_detail(exc)
            if exc.code in RETRYABLE_HTTP_CODES and attempt < attempts:
                sleep_fn(2)
                continue
            reason = f"{exc.reason} — {detail}" if detail else str(exc.reason)
            raise urllib.error.HTTPError(exc.url, exc.code, reason, exc.hdrs, None) from None
        except (TimeoutError, socket.timeout):
            if attempt < attempts:
                sleep_fn(2)
                continue
            raise
    raise RuntimeError("Unreachable retry loop termination")


def _call_openai(messages: list[dict], model: str, api_key: str, base_url: str, effort: str, opener=None) -> str:
    root = normalize_base_url(base_url, "openai") or "https://api.openai.com/v1"
    headers = {"Authorization": f"Bearer {api_key}"}
    payload: dict = {"model": model, "messages": messages, "temperature": 0.2}
    if effort:
        payload["reasoning_effort"] = effort
    try:
        resp = _post_json(f"{root}/chat/completions", headers, payload, opener=opener)
        choices = resp.get("choices") or []
        if choices and isinstance(choices[0], dict):
            content = (choices[0].get("message") or {}).get("content")
            if isinstance(content, str) and content.strip():
                return content
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 404, 422):
            raise
    resp_payload: dict = {"model": model, "input": messages}
    if effort:
        resp_payload["reasoning"] = {"effort": effort}
    resp = _post_json(f"{root}/responses", headers, resp_payload, opener=opener)
    if isinstance(resp.get("output_text"), str) and resp["output_text"].strip():
        return resp["output_text"]
    chunks: list[str] = []
    for item in resp.get("output") or []:
        if isinstance(item, dict):
            for part in item.get("content") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
    if chunks:
        return "\n".join(chunks)
    raise ValueError("Empty response from OpenAI-compatible endpoint")


def _call_anthropic(messages: list[dict], model: str, api_key: str, base_url: str, opener=None) -> str:
    root = normalize_base_url(base_url, "anthropic") or "https://api.anthropic.com"
    system_text = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    user_msgs = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    payload = {
        "model": model,
        "max_tokens": 4096,
        "temperature": 0.2,
        "system": system_text,
        "messages": user_msgs,
    }
    resp = _post_json(f"{root}/v1/messages", headers, payload, opener=opener)
    chunks = [
        block.get("text", "")
        for block in (resp.get("content") or [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    text = "\n".join(c for c in chunks if c).strip()
    if not text:
        raise ValueError("Empty response from Anthropic messages endpoint")
    return text


def _call_gemini(messages: list[dict], model: str, api_key: str, base_url: str, opener=None) -> str:
    root = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    system_text = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    user_text = "\n\n".join(m["content"] for m in messages if m["role"] != "system")
    url = f"{root}/v1beta/models/{urllib.parse.quote(model)}:generateContent"
    headers = {"x-goog-api-key": api_key}
    payload = {
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    resp = _post_json(url, headers, payload, opener=opener)
    cands = resp.get("candidates") or []
    parts = (((cands[0] or {}).get("content") or {}).get("parts") or []) if cands else []
    text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    if not text:
        raise ValueError("Empty response from Gemini endpoint")
    return text


def normalize_result(raw: dict, fallback_track: str) -> dict:
    decision = str(raw.get("decision") or "Needs Clarification").strip()
    if decision not in VALID_DECISIONS:
        decision = "Needs Clarification"
    track = str(raw.get("track") or fallback_track or "unknown").strip().lower()
    if track not in ("track-a", "track-b"):
        track = fallback_track if fallback_track in ("track-a", "track-b") else "unknown"
    confidence = str(raw.get("confidence") or "medium").strip().lower()
    if confidence not in ("high", "medium", "low"):
        confidence = "medium"
    raw_criteria = raw.get("criteria") if isinstance(raw.get("criteria"), dict) else {}
    criteria: dict[str, dict[str, str]] = {}
    for name in CRITERIA_ORDER:
        item = raw_criteria.get(name) if isinstance(raw_criteria.get(name), dict) else {}
        rating = str(item.get("rating") or "borderline").strip().lower()
        if rating not in ("pass", "borderline", "fail"):
            rating = "borderline"
        criteria[name] = {"rating": rating, "rationale": str(item.get("rationale") or "").strip()}
    clarifications = [str(x).strip() for x in (raw.get("clarifications") or []) if str(x).strip()]
    risks = [str(x).strip() for x in (raw.get("engineering_risks") or []) if str(x).strip()]
    raw_potential = raw.get("frontier_potential") if isinstance(raw.get("frontier_potential"), dict) else {}
    pot_rating = str(raw_potential.get("rating") or "uncertain").strip().lower()
    if pot_rating not in FRONTIER_POTENTIAL_BADGES:
        pot_rating = "uncertain"
    pot_rationale = str(raw_potential.get("rationale") or "").strip()
    raw_fit = raw.get("author_fit") if isinstance(raw.get("author_fit"), dict) else {}
    fit_rating = str(raw_fit.get("rating") or "unknown").strip().lower()
    if fit_rating not in AUTHOR_FIT_BADGES:
        fit_rating = "unknown"
    fit_rationale = str(raw_fit.get("rationale") or "").strip()
    raw_coi = raw.get("coi") if isinstance(raw.get("coi"), dict) else {}
    coi_status = str(raw_coi.get("status") or "unknown").strip().lower()
    if coi_status not in COI_BADGES:
        coi_status = "unknown"
    coi_note = str(raw_coi.get("note") or "").strip()
    return {
        "decision": decision,
        "track": track,
        "domain": str(raw.get("domain") or "Unclassified").strip(),
        "confidence": confidence,
        "frontier_potential": {"rating": pot_rating, "rationale": pot_rationale},
        "author_fit": {"rating": fit_rating, "rationale": fit_rationale},
        "coi": {"status": coi_status, "note": coi_note},
        "summary": str(raw.get("summary") or "").strip(),
        "criteria": criteria,
        "clarifications": clarifications,
        "engineering_risks": risks,
        "review_markdown": str(raw.get("review_markdown") or "").strip(),
    }


def review_proposal(
    *,
    title: str,
    body: str,
    labels: list[str] | None = None,
    rubric_path: Path = DEFAULT_RUBRIC,
    provider: str = "",
    model: str = "",
    effort: str = "",
    dry_run: bool = False,
    opener=None,
) -> dict:
    cfg = read_llm_config(DEFAULT_LLM_CONFIG).get("proposal_review", {})
    chosen_provider = (provider or os.environ.get("FW_PROPOSAL_PROVIDER") or cfg.get("provider") or "anthropic").strip().lower()
    chosen_model = (model or os.environ.get("FW_PROPOSAL_MODEL") or cfg.get("model") or "claude-opus-5-5").strip()
    chosen_effort = (effort or os.environ.get("FW_PROPOSAL_EFFORT") or cfg.get("reasoning_effort") or "").strip()
    rubric_text = Path(rubric_path).read_text(encoding="utf-8")
    track_hint = detect_track(f"{title}\n{body}", labels)
    messages = build_messages(rubric_text, title, body, track_hint)

    if dry_run:
        return {
            "dry_run": True,
            "provider": chosen_provider,
            "model": chosen_model,
            "reasoning_effort": chosen_effort,
            "track_hint": track_hint,
            "system_chars": len(messages[0]["content"]),
            "user_chars": len(messages[1]["content"]),
        }

    api_key, base_url = _resolve_credentials(chosen_provider)
    if not api_key:
        raise RuntimeError(f"Missing API key for provider '{chosen_provider}' (set FW_PROPOSAL_API_KEY)")

    if chosen_provider == "anthropic":
        raw_text = _call_anthropic(messages, chosen_model, api_key, base_url, opener=opener)
    elif chosen_provider == "gemini":
        raw_text = _call_gemini(messages, chosen_model, api_key, base_url, opener=opener)
    else:
        raw_text = _call_openai(messages, chosen_model, api_key, base_url, chosen_effort, opener=opener)

    parsed = _extract_json_object(raw_text)
    result = normalize_result(parsed, track_hint)
    result["model"] = chosen_model
    result["provider"] = chosen_provider
    return result


def encode_discord_state(state: dict) -> str:
    raw = json.dumps(state, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_discord_state(encoded: str) -> dict:
    if not encoded:
        return {}
    try:
        raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def render_proposal_comment(
    result: dict,
    *,
    discord_msg_id: str = "",
    discord_thread_id: str = "",
    discord_state: dict | None = None,
    run_url: str = "",
    proposer: str = "",
) -> str:
    marker = "<!-- frontierwork-proposal-review -->"
    discord_marker = ""
    if discord_msg_id:
        discord_marker = f"\n<!-- frontierwork-discord:msg={discord_msg_id}:thread={discord_thread_id} -->"
    state_marker = ""
    if discord_state:
        state_marker = f"\n<!-- frontierwork-discord-state:{encode_discord_state(discord_state)} -->"
    decision = result.get("decision", "Unavailable")
    badge = DECISION_BADGES.get(decision, decision)
    track = result.get("track", "unknown")
    domain = result.get("domain", "Unclassified")
    confidence = result.get("confidence", "medium")
    model = result.get("model", "")

    potential = result.get("frontier_potential") if isinstance(result.get("frontier_potential"), dict) else {}
    pot_rating = str(potential.get("rating") or "uncertain").strip().lower()
    pot_badge = FRONTIER_POTENTIAL_BADGES.get(pot_rating, FRONTIER_POTENTIAL_BADGES["uncertain"])
    pot_rationale = str(potential.get("rationale") or "").strip()
    pot_line = f"- **Frontier Potential**: {pot_badge}"
    if pot_rationale:
        pot_line += f" — {pot_rationale}"
    pot_line += " <sub>estimated tier headroom (Frontier / Core / Lite)</sub>"

    author_fit = result.get("author_fit") if isinstance(result.get("author_fit"), dict) else {}
    fit_rating = str(author_fit.get("rating") or "unknown").strip().lower()
    fit_badge = AUTHOR_FIT_BADGES.get(fit_rating, AUTHOR_FIT_BADGES["unknown"])
    fit_rationale = str(author_fit.get("rationale") or "").strip()
    fit_line = f"- **Author–Task Fit**: {fit_badge}"
    if fit_rationale:
        fit_line += f" — {fit_rationale}"
    fit_line += " <sub>advisory — stated background fit, not a gate</sub>"

    coi = result.get("coi") if isinstance(result.get("coi"), dict) else {}
    coi_status = str(coi.get("status") or "unknown").strip().lower()
    coi_badge = COI_BADGES.get(coi_status, COI_BADGES["unknown"])
    coi_note = str(coi.get("note") or "").strip()
    coi_line = f"- **Conflict of Interest**: {coi_badge}"
    if coi_note and coi_status == "disclosed":
        coi_line += f" — {coi_note}"
    coi_line += " <sub>advisory — from author disclosure; maintainer decides</sub>"

    lines = [
        marker + discord_marker + state_marker,
        "### FrontierWork Proposal Pre-Screen",
        "",
        f"**Signal**: {badge} · **Confidence**: `{confidence}` · **Track**: `{track}` · **Domain**: {domain}",
        "",
        pot_line,
        fit_line,
        coi_line,
        "",
    ]
    if result.get("summary"):
        lines.extend([result["summary"], ""])

    criteria = result.get("criteria") or {}
    if criteria:
        lines.extend([
            "| Criterion | Rating | Rationale |",
            "|---|---|---|",
        ])
        rating_icon = {"pass": "✅ pass", "borderline": "🟡 borderline", "fail": "❌ fail"}
        for key in CRITERIA_ORDER:
            entry = criteria.get(key) or {}
            icon = rating_icon.get(entry.get("rating", ""), entry.get("rating", ""))
            rationale = str(entry.get("rationale") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {CRITERIA_LABELS.get(key, key)} | {icon} | {rationale} |")
        lines.append("")

    clarifications = result.get("clarifications") or []
    if clarifications:
        lines.append("#### Questions to Clarify")
        for idx, q in enumerate(clarifications, 1):
            lines.append(f"{idx}. {q}")
        lines.append("")

    risks = result.get("engineering_risks") or []
    if risks:
        lines.append("#### Engineering & Feasibility Notes")
        for r in risks:
            lines.append(f"- {r}")
        lines.append("")

    if result.get("review_markdown"):
        lines.extend([
            "<details><summary>Detailed Review Notes</summary>",
            "",
            result["review_markdown"],
            "",
            "</details>",
            "",
        ])

    if proposer:
        lines.extend([f"cc {proposer}", ""])
    footer_bits = [
        "Automated advisory pre-screen (final decision is made by maintainers via `/approve`, `/decline`, or `/review`).",
    ]
    if model:
        footer_bits.append(f"Model: `{model}`.")
    if run_url:
        footer_bits.append(f"[Workflow run]({run_url}).")
    lines.append("<sub>" + " ".join(footer_bits) + "</sub>")
    return "\n".join(lines).strip() + "\n"


def render_unavailable_comment(
    error_summary: str,
    *,
    discord_msg_id: str = "",
    discord_thread_id: str = "",
    run_url: str = "",
) -> str:
    marker = "<!-- frontierwork-proposal-review -->"
    discord_marker = ""
    if discord_msg_id:
        discord_marker = f"\n<!-- frontierwork-discord:msg={discord_msg_id}:thread={discord_thread_id} -->"
    link = f" ([workflow log]({run_url}))" if run_url else ""
    return (
        f"{marker}{discord_marker}\n"
        "### FrontierWork Proposal Pre-Screen\n\n"
        f"⚠️ **Review unavailable** — the automated pre-screen did not complete{link}.\n\n"
        f"`{error_summary[:300]}`\n\n"
        "Maintainers can comment `/review` to retry.\n"
    )


def render_approval_comment(
    track: str,
    issue_number: int,
    repo: str,
    assignee: str = "",
    proposer: str = "",
    intake_note: str = "",
) -> str:
    mention = f" (paired contact: {assignee})" if assignee else ""
    cc_line = f"\ncc {proposer}\n" if proposer else ""
    intake_block = f"\n{intake_note.strip()}\n" if intake_note and intake_note.strip() else ""
    if track == "track-b":
        return (
            f"### ✅ Proposal Approved — Track B (Domain Expert Co-Creation){mention}\n\n"
            "Thank you for proposing a real professional workflow for FrontierWork! "
            "Your proposal has been approved (`proposal:accepted`).\n"
            f"{intake_block}\n"
            "#### What happens next (zero GitHub / Docker required)\n"
            "1. **No GitHub, Hugging Face, or Docker setup is needed on your side.** "
            "A paired Core Contributor will reach out using the email or Discord handle you submitted in the proposal form.\n"
            "2. Upload your project materials to your private Google Drive intake folder (or a restricted share link with your paired engineer) containing:\n"
            "   - The **desensitized starting project archive** (remove credentials/tokens, personal data, internal hostnames, and unlicensed files).\n"
            "   - The **natural original request** (one concise paragraph, not a step-by-step checklist).\n"
            "   - Your **acceptance and rejection boundaries** (what makes a delivery acceptable, and what broken behaviors or shortcuts would cause you to reject it).\n"
            "   - Optional: your **finished project directory** so the paired engineer can build the reference run and independent controls.\n"
            "3. Your paired Core Contributor will build the container environment, deterministic checks, admission controls, and paired HF/GitHub PRs, then invite you for a short **Final QC** before merge.\n\n"
            "Questions? Reach us anytime on [Discord](https://discord.gg/Jt4mNxtAAn) (`#fw-tasks`) or `jeffzhizhouw@hkust-gz.edu.cn`.\n"
            f"{cc_line}"
        )
    repo_name = repo.split("/")[-1]
    return (
        f"### ✅ Proposal Approved — Track A (Independent Engineering){mention}\n\n"
        "Your proposal has been approved (`proposal:accepted`)! You can now build and submit the task PR.\n"
        f"{intake_block}\n"
        "#### Next Steps (Track A)\n"
        "1. **Fork the repository and clone your fork**:\n"
        f"   - Fork `https://github.com/{repo}` to your own GitHub account (or run `gh repo fork {repo} --clone`).\n"
        "   ```bash\n"
        f"   git clone https://github.com/<your-github-username>/{repo_name}.git && cd {repo_name}\n"
        "   git checkout -b feat/<task-id>\n"
        "   python3 -m frontierwork new <task-id>\n"
        "   ```\n"
        "   *(Tip: if you use Claude Code, Codex, Cursor, or Antigravity, ask it to follow `AGENTS.md` and `skills/package-task/SKILL.md`.)*\n"
        "2. **Pack FIRST, then verify locally in Docker** (`save` must run before `admit --docker` so `data.json`/`.gitignore` are captured in `admission.json`):\n"
        "   ```bash\n"
        "   python3 -m frontierwork image\n"
        "   python3 -m frontierwork save tasks/<task-id>\n"
        "   python3 -m frontierwork admit --docker tasks/<task-id>\n"
        "   python3 -m frontierwork check\n"
        "   ```\n"
        "3. **Submit task data via two-tier Hugging Face Pull Requests** (`runtime.tar.zst` -> auto-gated `frontierwork/frontierwork-data`; `admit.tar.zst` -> manual-gated `frontierwork/frontierwork-reference`, personal private `--staging-repo`, or your private Google Drive intake folder; see `skills/sync-data/SKILL.md`):\n"
        "   ```bash\n"
        "   HF_TOKEN=... python3 skills/sync-data/sync.py push tasks/<task-id>\n"
        "   ```\n"
        "   Record both returned refs (`refs/pr/<N>` and `refs/pr/<M>`) in your GitHub PR template.\n"
        f"4. **Push to your fork and open one Pull Request** against `{repo}` `main` with `[metadata].release = \"candidate\"`, reference **`Proposal: #{issue_number}`**, and complete `.github/PULL_REQUEST_TEMPLATE.md`.\n\n"
        "Questions? Ask anytime in [Discord](https://discord.gg/Jt4mNxtAAn) (`#fw-tasks`).\n"
        f"{cc_line}"
    )


def render_decline_comment(reason: str = "", proposer: str = "") -> str:
    detail = f"\n\n**Maintainer note**: {reason.strip()}" if reason.strip() else ""
    cc_line = f"\ncc {proposer}\n" if proposer else ""
    return (
        "### Proposal Closed (`proposal:closed`)\n\n"
        "Thank you for taking the time to submit this proposal to FrontierWork. "
        "After review, we are not moving forward with this proposal in its current form."
        f"{detail}\n\n"
        "You are welcome to refine the scope or submit another real-work case anytime via the "
        "[Proposal Form](https://docs.google.com/forms/d/e/1FAIpQLSfYVkxSUfSPRWY8sJmqRAjJ5DlL884aD0Esafmyvp1_GbOtCw/viewform) "
        "or discuss ideas first in [Discord](https://discord.gg/Jt4mNxtAAn) (`#fw-tasks`).\n"
        f"{cc_line}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rubric_review.py")
    parser.add_argument("--proposal", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--rubric", default=str(DEFAULT_RUBRIC))
    parser.add_argument("--provider", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--effort", default="")
    parser.add_argument("--label", action="append", default=[])
    parser.add_argument("--dry-run", action="store_true", default=False)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    body = Path(args.proposal).read_text(encoding="utf-8")
    title = args.title
    if not title:
        for line in body.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    result = review_proposal(
        title=title or Path(args.proposal).stem,
        body=body,
        labels=args.label,
        rubric_path=Path(args.rubric),
        provider=args.provider,
        model=args.model,
        effort=args.effort,
        dry_run=args.dry_run,
    )
    rendered = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
