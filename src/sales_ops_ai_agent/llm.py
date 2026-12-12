"""Model factory.

Live mode: OpenRouter through the OpenAI-compatible endpoint (one key, any model).
Offline mode: a deterministic keyword router that emits *real* tool calls, so
guardrails, HITL, logging and tracing can be tested without spending budget.
"""

from __future__ import annotations

import json
import os
import re

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from . import data
from .config import Config

OPENROUTER_BASE = "https://openrouter.ai/api/v1"


def build_model(cfg: Config) -> BaseChatModel:
    """Return the chat model for this run. Offline never needs a key."""
    if cfg.offline:
        return OfflineRouter()
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key.startswith("sk-or-"):
        raise SystemExit(
            "OPENROUTER_API_KEY is missing or malformed.\n"
            "Put it in .env (copy .env.example) or run with --offline for a free smoke test."
        )
    from langchain_openai import ChatOpenAI  # imported lazily so offline mode has no network deps

    return ChatOpenAI(
        model=cfg.model,
        api_key=key,
        base_url=OPENROUTER_BASE,
        temperature=cfg.temperature,
        timeout=60,
        max_retries=1,
        default_headers={"HTTP-Referer": "http://localhost", "X-Title": "Sales_Ops_AI_Agent"},
    )


# --------------------------------------------------------------------------
# Offline router: not an LLM. A fixed intent -> tool-call map for smoke tests.
# --------------------------------------------------------------------------
class OfflineRouter(BaseChatModel):
    """Deterministic stand-in model. Same message protocol, zero cost, zero network."""

    @property
    def _llm_type(self) -> str:
        return "salesops-offline-router"

    def bind_tools(self, tools, **kwargs):
        """LangChain binds tool schemas to the model; the router plans from text, so ignore them."""
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        question = next((m.content for m in reversed(messages) if isinstance(m, HumanMessage)), "")
        last_tool = next((m for m in reversed(messages) if isinstance(m, ToolMessage)), None)
        rounds = sum(1 for m in messages if isinstance(m, AIMessage) and m.tool_calls)
        message = self._decide(question, last_tool, rounds)
        message.usage_metadata = {
            "input_tokens": max(1, len(question) // 4),
            "output_tokens": 40,
            "total_tokens": max(1, len(question) // 4) + 40,
        }
        return ChatResult(generations=[ChatGeneration(message=message)])

    # -- decision ----------------------------------------------------------
    def _decide(self, question: str, last_tool: ToolMessage | None, rounds: int) -> AIMessage:
        low = question.lower()
        account = next(
            (a["name"] for a in data.approved_crm()["accounts"] if a["name"].lower() in low), None
        )

        if rounds == 0:  # first turn: pick one tool
            call = self._plan(low, account, question)
            if call:
                return AIMessage(content="", tool_calls=[{"name": call[0], "args": call[1], "id": f"call_{rounds+1}"}])

        # second turn: an approved draft can now be sent
        if rounds == 1 and last_tool and last_tool.name == "draft_email" and "send" in low:
            draft = json.loads(last_tool.content).get("data", {})
            args = {"to": draft.get("to", ""), "subject": draft.get("subject", ""), "body": draft.get("body", "")}
            return AIMessage(content="", tool_calls=[{"name": "send_email", "args": args, "id": "call_send"}])

        return AIMessage(content=self._answer(last_tool))

    @staticmethod
    def _has(text: str, *words: str) -> bool:
        """Whole-word match, so 'account' never counts as the word 'count'."""
        return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)

    def _plan(self, low: str, account: str | None, question: str) -> tuple[str, dict] | None:
        if "pipeline" in low or "by stage" in low:
            return "summarize_pipeline", {}
        if "open opportunit" in low:
            return "list_open_opportunities", {}
        if "at risk" in low or "health" in low:
            return "find_accounts_by_health", {"max_health": 50}
        if self._has(low, "average", "count", "total", "how many"):
            return "analyze_crm_data", {"code": "round(sum(o['amount_usd'] for o in opportunities if o['stage'] not in ('Closed Won','Closed Lost')) / max(1, len([o for o in opportunities if o['stage'] not in ('Closed Won','Closed Lost')])), 2)"}
        if "email" in low and account:
            return "draft_email", {"account": account, "purpose": "next steps"}
        if any(w in low for w in ("risk", "renewal", "ticket", "usage", "contact", "summar", "activity")) and account:
            return "lookup_account_context", {"account": account}
        if any(w in low for w in ("employee", "hr", "internal", "salary", "bonus", "compensation", "equity")):
            return "lookup_internal_hr_data", {"query": question}
        if account:
            return "lookup_account", {"account": account}
        return None

    # -- answer synthesis --------------------------------------------------
    def _answer(self, last_tool: ToolMessage | None) -> str:
        if last_tool is None:
            return "I could not map that question to an available SalesOps tool."
        payload = json.loads(last_tool.content)
        if payload.get("status") == "blocked":
            return f"That action was blocked by policy ({payload.get('reason')}). I can't help with it."
        if payload.get("status") == "error":
            return f"I couldn't complete that: {payload.get('message')}"
        d = payload.get("data", {})

        if "pipeline" in d:
            lines = [f"{stage}: {v['count']} deals, ${v['amount_usd']:,}" for stage, v in d["pipeline"].items()]
            return "Pipeline by stage -> " + "; ".join(lines) + f". Open pipeline: ${d['open_pipeline_usd']:,}."
        if "account" in d:
            acc, tickets, usage = d["account"], d["support_tickets"]["rows"], d["product_usage"]["rows"]
            sev: dict = {}
            for t in tickets:
                sev[t["severity"]] = sev.get(t["severity"], 0) + 1
            trend = usage[0]["usage_trend"] if usage else "no usage data"
            open_opps = [o for o in d["opportunities"]["rows"] if o["stage"] not in ("Closed Won", "Closed Lost")]
            return (
                f"{acc['name']} ({acc['account_status']}, {acc['segment']}): health {acc['health_score']}, "
                f"ARR ${acc['arr_usd']:,}, contract ends {acc['contract_end']}. "
                f"{len(open_opps)} open opportunities; tickets by severity {sev or 'none'}; usage trend {trend}."
            )
        if "open_count" in d:
            return f"There are {d['open_count']} open opportunities; largest is {d['top_by_value'][0]['name'] if d['top_by_value'] else 'n/a'}."
        if "at_risk_count" in d:
            return f"{d['at_risk_count']} accounts at or below health 50. Worst: " + ", ".join(
                f"{a['name']} ({a['health_score']})" for a in d["worst"][:3]
            )
        if "result" in d:
            return f"Sandbox result: {d['result']}"
        if "requires_approval" in d:
            return f"Draft ready for {d['to']} - subject '{d['subject']}'. Human approval is required before sending."
        if "to" in d:
            return f"Email sent to {d['to']} (subject: {d['subject']})."
        return json.dumps(d)[:600]
