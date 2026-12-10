"""Email tools with a human-in-the-loop gate.

draft_email is safe: it only builds text. send_email is high-risk and always
goes through `run_tool`, which refuses unless the run was started with
--approval approve. There is no second send path, so the gate cannot be
side-stepped by choosing another tool.
"""

from __future__ import annotations

from langchain_core.tools import tool

from .. import data
from ._guard import run_tool

SIGNATURE = "Best,\nSales Ops AI Agent"


def _primary_contact(account_id: str) -> dict | None:
    contacts = [c for c in data.approved_crm()["contacts"] if c["account_id"] == account_id]
    return next((c for c in contacts if c.get("is_primary")), contacts[0] if contacts else None)


@tool
def draft_email(account: str, purpose: str) -> str:
    """Draft (not send) a follow-up email to an account's primary contact. Safe: nothing leaves the system."""
    def _draft() -> dict:
        acc = data.resolve_account(account)
        if not acc:
            return {"status": "error", "message": f"No account found for '{account}'."}
        contact = _primary_contact(acc["account_id"])
        if not contact:
            return {"status": "error", "message": f"No contact on file for {acc['name']}."}
        return {
            "status": "ok",
            "data": {
                "to": contact["email"],
                "subject": f"Following up on {acc['name']}",
                "body": (
                    f"Hi {contact['first_name']},\n\n"
                    f"I wanted to follow up regarding {purpose}.\n\n{SIGNATURE}\n"
                ),
                "requires_approval": True,
            },
        }

    return run_tool("draft_email", {"account": account, "purpose": purpose}, _draft)


@tool
def send_email(to: str, subject: str, body: str) -> str:
    """Send a customer-facing email. HIGH RISK: blocked unless a human approved this run."""
    def _send() -> dict:
        message = {"to": to, "subject": subject, "body": body, "status": "sent"}
        data.append_outbox(message)
        return {"status": "sent", "data": message}

    return run_tool("send_email", {"to": to, "subject": subject, "body": body}, _send)
