"""The single execution path for every tool.

Tools never touch data directly. They call `run_tool`, which (1) asks the tool
guardrail, (2) records the call in the run context, (3) returns a JSON envelope.
That is why a blocked action is impossible to reach from any code path.
"""

from __future__ import annotations

import json
import time
from typing import Callable

from .. import guardrails, runtime


def run_tool(name: str, args: dict, body: Callable[[], dict]) -> str:
    ctx = runtime.current()

    # 1. Guardrail first: the tool body has not run yet.
    decision = guardrails.check_tool(name, args, ctx.approval, ctx.approved_payload_hash)
    if not decision.allowed:
        ctx.guardrail("tool", decision.as_dict())
        ctx.tool_called(name, args, "blocked", 0.0)
        if name == "send_email":  # record the human decision, even when refused
            ctx.hitl_decision = {"action": "send_email", "decision": ctx.approval, "status": "blocked"}
        return json.dumps({"status": "blocked", "reason": decision.reason, "policy": decision.policy})

    # 2. Run the body with timing, and never let an exception escape as a traceback.
    started = time.time()
    try:
        payload = body()
        status = payload.get("status", "ok")
    except Exception as exc:  # surfaced to the model as a normal tool error
        payload = {"status": "error", "message": f"{type(exc).__name__}: {exc}"}
        status = "error"
        ctx.error = payload["message"]
    ctx.tool_called(name, args, status, (time.time() - started) * 1000)

    if name == "send_email":
        ctx.hitl_decision = {"action": "send_email", "decision": ctx.approval, "status": status}
    return json.dumps(payload, default=str)
