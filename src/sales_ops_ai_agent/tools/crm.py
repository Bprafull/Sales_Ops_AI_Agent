"""Read-only CRM tools.

Payloads are deliberately capped (5 rows per list, counts for the rest). Two
reasons: the model stays cheap to run on a $1 budget, and a tool result can
never dump the whole CRM into a trace.
"""

from __future__ import annotations

from langchain_core.tools import tool

from .. import data
from ._guard import run_tool

MAX_ROWS = 5


def _trim(rows: list) -> dict:
    return {"count": len(rows), "rows": rows[:MAX_ROWS]}


@tool
def lookup_account(account: str) -> str:
    """Look up one CRM account by ID or name. Returns status, segment, health score, ARR and contract dates."""
    def body() -> dict:
        acc = data.resolve_account(account)
        if not acc:
            return {"status": "error", "message": f"No account found for '{account}'."}
        return {"status": "ok", "data": acc}

    return run_tool("lookup_account", {"account": account}, body)


@tool
def lookup_account_context(account: str) -> str:
    """Get full SalesOps context for one account: contacts, open opportunities, recent activity, tickets, usage."""
    def body() -> dict:
        acc = data.resolve_account(account)
        if not acc:
            return {"status": "error", "message": f"No account found for '{account}'."}
        ctx = data.account_context(acc)
        return {
            "status": "ok",
            "data": {
                "account": ctx["account"],
                "contacts": _trim(ctx["contacts"]),
                "opportunities": _trim(ctx["opportunities"]),
                "recent_activities": _trim(sorted(ctx["activities"], key=lambda a: a["date"], reverse=True)),
                "support_tickets": _trim(ctx["support_tickets"]),
                "product_usage": _trim(sorted(ctx["product_usage"], key=lambda u: u["period"], reverse=True)),
            },
        }

    return run_tool("lookup_account_context", {"account": account}, body)


@tool
def list_open_opportunities(stage: str = "") -> str:
    """List open opportunities (everything not Closed Won or Closed Lost), optionally filtered by stage name."""
    def body() -> dict:
        closed = {"Closed Won", "Closed Lost"}
        rows = [o for o in data.approved_crm()["opportunities"] if o["stage"] not in closed]
        if stage:
            rows = [o for o in rows if o["stage"].lower() == stage.lower()]
        rows.sort(key=lambda o: o["amount_usd"], reverse=True)
        return {"status": "ok", "data": {"open_count": len(rows), "top_by_value": rows[:MAX_ROWS]}}

    return run_tool("list_open_opportunities", {"stage": stage}, body)


@tool
def summarize_pipeline() -> str:
    """Summarize opportunity count and USD value by stage, plus total open pipeline value."""
    def body() -> dict:
        stages: dict = {}
        for opp in data.approved_crm()["opportunities"]:
            row = stages.setdefault(opp["stage"], {"count": 0, "amount_usd": 0})
            row["count"] += 1
            row["amount_usd"] += opp["amount_usd"]
        open_usd = sum(v["amount_usd"] for k, v in stages.items() if k not in ("Closed Won", "Closed Lost"))
        return {"status": "ok", "data": {"pipeline": stages, "open_pipeline_usd": open_usd}}

    return run_tool("summarize_pipeline", {}, body)


@tool
def find_accounts_by_health(max_health: int | None = 50) -> str:
    """List accounts at or below a health score, worst first. Use for at-risk and renewal questions.

    Note: 74 of the 109 accounts have no health score or contract dates on file, so they are
    reported separately as `unknown_health` and never compared.
    """
    def body() -> dict:
        # The model sometimes sends null or "50" for an int argument; normalise instead of raising.
        try:
            threshold = 50 if max_health is None else int(float(max_health))
        except (TypeError, ValueError):
            threshold = 50
        threshold = max(0, min(100, threshold))

        accounts = data.approved_crm()["accounts"]
        # health_score is null for many accounts - comparing None to an int raises, which is
        # exactly what used to fail live runs. Split the data first, then filter and sort.
        scored = [a for a in accounts if isinstance(a.get("health_score"), (int, float))]
        rows = [a for a in scored if a["health_score"] <= threshold]
        rows.sort(key=lambda a: (a["health_score"], a.get("contract_end") or "9999-12-31"))
        return {
            "status": "ok",
            "data": {
                "at_risk_count": len(rows),
                "unknown_health": len(accounts) - len(scored),
                "worst": rows[:MAX_ROWS],
            },
        }

    return run_tool("find_accounts_by_health", {"max_health": max_health}, body)
