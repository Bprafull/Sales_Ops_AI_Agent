"""Per-run state carried in a contextvar.

Every tool call and guardrail decision writes into the current RunContext, so
the logger, the tracer and the CLI all read one object instead of passing
arguments through five layers.
"""

from __future__ import annotations

import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field

CURRENT: ContextVar["RunContext | None"] = ContextVar("salesops_run", default=None)


def new_run_id() -> str:
    return f"run_{time.strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:6]}"


@dataclass
class RunContext:
    run_id: str
    user_id: str = "anonymous"
    session_id: str = "default"
    thread_id: str = "default"
    mode: str = "live"  # "live" (OpenRouter) or "offline" (zero-cost router)
    # Set ONLY by hitl.execute_decision after a human confirmed a staged payload hash.
    # A chat/agent run always leaves these at their defaults, so send_email is blocked there.
    approval: str = "none"  # "approve" | "reject" | "none"
    approved_payload_hash: str | None = None
    staged_drafts: list = field(default_factory=list)
    task_id: str | None = None
    started_at: float = field(default_factory=time.time)
    tools_called: list = field(default_factory=list)
    guardrail_events: list = field(default_factory=list)
    hitl_decision: dict | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    error: str | None = None

    def tool_called(self, name: str, args: dict, status: str, ms: float) -> None:
        """Record one tool call. Outputs are never stored here, only metadata."""
        self.tools_called.append({"tool": name, "args": args, "status": status, "ms": round(ms, 1)})

    def guardrail(self, stage: str, result: dict) -> None:
        """Record one guardrail intervention (input / tool / output)."""
        self.guardrail_events.append({"stage": stage, **result})

    @property
    def latency_ms(self) -> float:
        return round((time.time() - self.started_at) * 1000, 1)

    @property
    def blocked(self) -> bool:
        return any(e.get("action") in ("blocked", "redacted") for e in self.guardrail_events)


def current() -> RunContext:
    """The active context, or a throwaway one so unit tests never crash."""
    return CURRENT.get() or RunContext(run_id=new_run_id())
