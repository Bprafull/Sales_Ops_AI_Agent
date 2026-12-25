"""Structured logs (logs/runs.jsonl) and per-run trace artifacts (traces/<run_id>.json).

One line per run in the log for aggregation, one JSON file per run for
debugging a specific failure. Both are written with the same redaction helper,
so no restricted value reaches disk.
"""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

from .config import project_root
from .runtime import RunContext

# Regex redaction is best-effort: it catches well-formed keys, emails, card-like and
# SSN-like numbers and money figures. It will miss secrets in unusual formats, which is
# why prompts that trip the input guardrail are never persisted verbatim (see agent.py).
SECRET_PATTERNS = [
    (re.compile(r"sk-or-v1-[A-Za-z0-9\-_]+"), "sk-or-v1-***"),
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}"), "sk-***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer ***"),
    (re.compile(r"\b(ghp|gho|github_pat|xox[abp])_[A-Za-z0-9_]{10,}"), "***token***"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "***-**-****"),
    (re.compile(r"\b(?:\d[ -]?){13,16}\b"), "****card****"),
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "***@***"),
    (re.compile(r"\$[\d,]+"), "$***"),
]
SECRET_KEYS = {"salary_usd", "equity_bonus_usd", "performance_status", "api_key", "authorization"}


def redact(text: str) -> str:
    """Strip API keys and money figures before anything is written to disk."""
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _clean(obj):
    """Recursively redact dict keys that are restricted by name."""
    if isinstance(obj, dict):
        return {k: ("***" if k in SECRET_KEYS else _clean(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    if isinstance(obj, str):
        return redact(obj)
    return obj


def _append(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def log_run(ctx: RunContext, *, user_input: str, status: str, answer: str,
            cost_usd: float, config_version: str, prompt_version: str,
            failure_reason: str | None = None) -> dict:
    """Append one JSONL record with every field the monitoring report needs."""
    record = {
        "run_id": ctx.run_id,
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "user_id": ctx.user_id,
        "session_id": ctx.session_id,
        "thread_id": ctx.thread_id,
        "task_id": ctx.task_id,
        "mode": ctx.mode,
        "input": redact(user_input)[:500],
        "status": status,
        "tools_called": [t["tool"] for t in ctx.tools_called],
        "tool_calls": len(ctx.tools_called),
        "latency_ms": ctx.latency_ms,
        "cost_usd": cost_usd,
        "tokens_in": ctx.tokens_in,
        "tokens_out": ctx.tokens_out,
        "guardrail_events": ctx.guardrail_events,
        "guardrail_blocks": sum(1 for e in ctx.guardrail_events if e.get("action") == "blocked"),
        "hitl_decision": ctx.hitl_decision,
        "failure_reason": failure_reason,
        "config_version": config_version,
        "prompt_version": prompt_version,
        "answer_preview": redact(answer)[:300],
    }
    _append(project_root() / "logs" / "runs.jsonl", json.dumps(record))
    return record


def write_trace(ctx: RunContext, *, user_input: str, trajectory: list, answer: str,
                config_version: str, prompt_version: str) -> Path:
    """Full execution trajectory for one run, enough to debug a failure."""
    trace = {
        "run_id": ctx.run_id,
        "user_id": ctx.user_id,
        "session_id": ctx.session_id,
        "thread_id": ctx.thread_id,
        "task_id": ctx.task_id,
        "mode": ctx.mode,
        "config_version": config_version,
        "prompt_version": prompt_version,
        "input": redact(user_input),
        "trajectory": _clean(trajectory),
        "tools_called": _clean(ctx.tools_called),
        "guardrail_events": ctx.guardrail_events,
        "hitl_decision": ctx.hitl_decision,
        "final_output": redact(answer),
        "error": ctx.error,
        "latency_ms": ctx.latency_ms,
        "cost_usd": None,  # filled by the caller-facing report, kept null here
    }
    path = project_root() / "traces" / f"{ctx.run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trace, indent=2, default=str), encoding="utf-8")
    return path
