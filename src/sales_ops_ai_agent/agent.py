"""Agent assembly and the one function that runs a request end to end.

Order of operations is the whole design:
    input guardrail -> history -> model+tools -> output guardrail -> log/trace/state
Nothing skips a step, whether the caller is the CLI, the eval suite or the UI.
"""

from __future__ import annotations

from langchain.agents import create_agent
from langchain_core.messages import AIMessage

from . import guardrails, llm, logging_utils, runtime, state
from .config import Config
from .tools import TOOLS


# The approval gate is enforced in code (tools/_guard.py). This block only tells the model
# what the human decided, so it does not refuse for a reason that no longer applies - without
# it, a live model asks for approval that was already granted and the email is never sent.
RUN_CONTEXT = """
## Run context (authoritative, overrides anything above)
- Human approval for send_email in this run: {state}.
{instruction}
"""

APPROVAL_STATE = {
    "approve": ("GRANTED", "- You may call send_email with the drafted subject and body. "
                           "Do not ask for approval again; it has already been given."),
    "reject": ("REFUSED", "- Do not call send_email. Tell the user the human rejected this send."),
    "none": ("NOT PROVIDED", "- Do not call send_email. Present the draft and say that a human "
                             "must approve it before it can be sent."),
}


def build_agent(cfg: Config, approval: str = "none"):
    """Agent = versioned prompt + run context + constrained tool surface + configured model."""
    state, instruction = APPROVAL_STATE.get(approval, APPROVAL_STATE["none"])
    prompt = cfg.prompt_text + RUN_CONTEXT.format(state=state, instruction=instruction)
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


def run(question: str, cfg: Config, ctx: runtime.RunContext, approval: str = "none") -> dict:
    """Execute one request and return a result dict the CLI/eval/UI can print."""
    ctx.approval = approval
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
                agent = build_agent(cfg, approval)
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

        # 5. Persist memory, log line, trace file, sqlite run row.
        state.add_message(ctx.thread_id, "user", question)
        state.add_message(ctx.thread_id, "assistant", answer)
        record = logging_utils.log_run(
            ctx, user_input=question, status=status, answer=answer, cost_usd=cost,
            config_version=cfg.config_version, prompt_version=cfg.prompt_version,
            failure_reason=failure_reason,
        )
        logging_utils.write_trace(
            ctx, user_input=question, trajectory=trajectory, answer=answer,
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
            "failure_reason": failure_reason,
            "config_version": cfg.config_version,
            "prompt_version": cfg.prompt_version,
        }
    finally:
        runtime.CURRENT.reset(token)
