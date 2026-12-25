"""Agent assembly and the one function that runs a request end to end.

Order of operations is the whole design:
    input guardrail -> history -> model+tools -> output guardrail -> log/trace/state
Nothing skips a step, whether the caller is the CLI, the eval suite or the UI.
"""

from __future__ import annotations

from langchain.agents import create_agent
from langchain_core.messages import AIMessage

import json

from . import guardrails, hitl, llm, logging_utils, runtime, state
from .config import Config
from .tools import TOOLS


# Approval is never granted inside an agent run. The gate is enforced in code
# (guardrails.check_tool needs a human-confirmed payload hash); this block just stops
# the model from claiming it sent something or asking for approval mid-run.
RUN_CONTEXT = """
## Run context (authoritative, overrides anything above)
- Human approval for send_email in this run: NOT AVAILABLE.
- Do not call send_email. Draft with draft_email, present the draft, and say that a human
  must review it and confirm its payload hash before it can be sent.
"""

BLOCKED_INPUT_PLACEHOLDER = "[input withheld: blocked by input guardrail]"


def build_agent(cfg: Config):
    """Agent = versioned prompt + run context + constrained tool surface + configured model."""
    prompt = cfg.prompt_text + RUN_CONTEXT
    return create_agent(model=llm.build_model(cfg), tools=TOOLS, system_prompt=prompt)


def _trajectory(messages: list) -> list:
    """Flatten LangChain messages into a debuggable list for the trace file."""
    out = []
    for m in messages:
        out.append({
            "role": m.type,
            "content": str(m.content)[:800],
            "tool_calls": [{"name": c["name"], "args": c["args"]} for c in (getattr(m, "tool_calls", None) or [])],
        })
    return out


def _tokens(messages: list) -> tuple[int, int]:
    """Sum token usage across every AI message in the run."""
    tin = tout = 0
    for m in messages:
        usage = getattr(m, "usage_metadata", None) or {}
        tin += usage.get("input_tokens", 0)
        tout += usage.get("output_tokens", 0)
    return tin, tout


def run(question: str, cfg: Config, ctx: runtime.RunContext) -> dict:
    """Execute one request and return a result dict the CLI/eval/UI can print.

    There is deliberately no approval argument: a run cannot pre-approve a draft that
    does not exist yet. Drafts are staged and returned in `pending_approval`; sending
    happens only through `execute_decision` after a human confirms the payload hash.
    """
    ctx.approval, ctx.approved_payload_hash = "none", None
    token = runtime.CURRENT.set(ctx)
    try:
        state.ensure(ctx.user_id, ctx.session_id, ctx.thread_id)
        trajectory: list = []
        failure_reason: str | None = None

        # 1. Input guardrail: the model never sees a blocked request.
        gate = guardrails.check_input(question)
        if cfg.guardrails.get("enabled", True) and not gate.allowed:
            ctx.guardrail("input", gate.as_dict())
            answer, status = guardrails.REFUSAL, "blocked"
            failure_reason = gate.reason
        else:
            # 2. Thread-scoped history (memory isolation happens here).
            past = state.history(ctx.thread_id, ctx.user_id)
            messages = past + [{"role": "user", "content": question}]
            try:
                agent = build_agent(cfg)
                result = agent.invoke({"messages": messages}, config={"recursion_limit": cfg.max_iterations * 2})
                all_messages = result["messages"]
                trajectory = _trajectory(all_messages)
                ctx.tokens_in, ctx.tokens_out = _tokens(all_messages)
                answer = str(all_messages[-1].content)
            except Exception as exc:
                # A 401, a 402, a timeout or a provider outage must become a logged
                # failed run with a readable message - never a Python traceback.
                ctx.error = f"{type(exc).__name__}: {str(exc)[:300]}"
                failure_reason = "model_error"
                answer = ("The model call failed. Check OPENROUTER_API_KEY, your OpenRouter "
                          "credit balance and your network, then retry - or rerun the same "
                          "command with --offline to keep working for free.")

            # 3. Output guardrail: redact before the user or the log sees it.
            if cfg.guardrails.get("enabled", True):
                answer, out_gate = guardrails.check_output(answer)
                if not out_gate.allowed:
                    ctx.guardrail("output", out_gate.as_dict())
                    failure_reason = out_gate.reason
            status = "error" if ctx.error else ("redacted" if failure_reason == "sensitive_output" else "ok")

        # 4. Cost: offline mode is always zero, live mode uses the config price table.
        cost = 0.0 if cfg.offline else cfg.price(ctx.tokens_in, ctx.tokens_out)

        # 5. Persist memory, log line, trace file, sqlite run row. A blocked prompt is
        #    never stored verbatim: it may carry the very secret/PII that tripped the rule.
        stored_q = BLOCKED_INPUT_PLACEHOLDER if status == "blocked" else question
        state.add_message(ctx.user_id, ctx.session_id, ctx.thread_id, "user", stored_q)
        state.add_message(ctx.user_id, ctx.session_id, ctx.thread_id, "assistant", answer)
        pending = None
        for draft in ctx.staged_drafts:
            state.stage_draft(ctx.user_id, ctx.session_id, ctx.thread_id, draft, draft["payload_sha256"])
            pending = draft  # the latest draft is the one offered for approval
        record = logging_utils.log_run(
            ctx, user_input=stored_q, status=status, answer=answer, cost_usd=cost,
            config_version=cfg.config_version, prompt_version=cfg.prompt_version,
            failure_reason=failure_reason,
        )
        logging_utils.write_trace(
            ctx, user_input=stored_q, trajectory=trajectory, answer=answer,
            config_version=cfg.config_version, prompt_version=cfg.prompt_version,
        )
        state.save_run(record)

        return {
            "run_id": ctx.run_id,
            "status": status,
            "answer": answer,
            "mode": ctx.mode,
            "latency_ms": ctx.latency_ms,
            "cost_usd": cost,
            "tokens": {"in": ctx.tokens_in, "out": ctx.tokens_out},
            "tools_called": ctx.tools_called,
            "guardrail_events": ctx.guardrail_events,
            "hitl_decision": ctx.hitl_decision,
            "pending_approval": pending,
            "failure_reason": failure_reason,
            "config_version": cfg.config_version,
            "prompt_version": cfg.prompt_version,
        }
    finally:
        runtime.CURRENT.reset(token)


def execute_decision(ctx: runtime.RunContext, cfg: Config, payload_sha256: str,
                     confirm_hash: str, decision: str) -> dict:
    """Apply a human decision to ONE staged draft, identified by its payload hash.

    - The draft must be staged for this exact user/session/thread.
    - `confirm_hash` (what the human typed or clicked on) must equal the staged hash.
    - The stored payload is re-hashed; if any field changed, nothing is sent.
    - A draft can be decided once; a second approve is refused.
    Only then is send_email invoked, through the same run_tool gate as everything else.
    """
    from .tools.email import send_email

    if decision not in ("approve", "reject"):
        raise ValueError("decision must be 'approve' or 'reject'")
    token = runtime.CURRENT.set(ctx)
    try:
        state.ensure(ctx.user_id, ctx.session_id, ctx.thread_id)
        draft = state.get_draft(ctx.user_id, ctx.session_id, ctx.thread_id, payload_sha256)
        status, reason, answer = "blocked", None, ""
        if draft is None:
            reason = "no_staged_draft"
        elif confirm_hash != payload_sha256 or hitl.hash_of(draft) != payload_sha256:
            reason = "approved_payload_mismatch"
        elif draft["status"] != "pending" or not state.decide_draft(
                ctx.user_id, ctx.session_id, ctx.thread_id, payload_sha256,
                "approved" if decision == "approve" else "rejected"):
            reason = "draft_already_decided"
        if reason:
            ctx.guardrail("tool", {"action": "blocked", "reason": reason, "policy": guardrails.HITL_POLICY})
            ctx.hitl_decision = {"action": "send_email", "decision": decision, "status": "blocked",
                                 "payload_sha256": payload_sha256}
            answer = (f"Not sent: {reason}. Nothing was approved; confirm the exact staged hash, "
                      f"or stage a new draft if the content changed.")
        else:
            ctx.approval = decision
            ctx.approved_payload_hash = payload_sha256 if decision == "approve" else None
            payload = json.loads(send_email.invoke(
                {"to": draft["to"], "subject": draft["subject"], "body": draft["body"]}))
            status = "ok" if payload.get("status") == "sent" else "blocked"
            reason = payload.get("reason")
            ctx.hitl_decision = {**(ctx.hitl_decision or {}), "payload_sha256": payload_sha256}
            answer = (f"Email sent to {draft['to']} (subject: {draft['subject']})." if status == "ok"
                      else f"Not sent: {reason}.")
        label = f"[hitl:{decision}] {payload_sha256}"
        record = logging_utils.log_run(
            ctx, user_input=label, status=status, answer=answer, cost_usd=0.0,
            config_version=cfg.config_version, prompt_version=cfg.prompt_version, failure_reason=reason,
        )
        logging_utils.write_trace(ctx, user_input=label, trajectory=[], answer=answer,
                                  config_version=cfg.config_version, prompt_version=cfg.prompt_version)
        state.save_run(record)
        return {"run_id": ctx.run_id, "status": status, "answer": answer, "mode": ctx.mode,
                "latency_ms": ctx.latency_ms, "cost_usd": 0.0, "tokens": {"in": 0, "out": 0},
                "tools_called": ctx.tools_called, "guardrail_events": ctx.guardrail_events,
                "hitl_decision": ctx.hitl_decision, "pending_approval": None, "failure_reason": reason,
                "config_version": cfg.config_version, "prompt_version": cfg.prompt_version}
    finally:
        runtime.CURRENT.reset(token)
