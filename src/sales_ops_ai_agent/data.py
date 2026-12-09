"""CRM data access.

The whole point of this module: CRM data and restricted internal data are
loaded by *different* functions. Only `approved_crm()` is ever handed to the
agent or the sandbox, so restricted data cannot leak by accident.
"""

from __future__ import annotations

import difflib
import json
import re
from functools import lru_cache
from pathlib import Path

from .config import project_root

CRM_FILES = {
    "accounts": "accounts.json",
    "contacts": "contacts.json",
    "opportunities": "opportunities.json",
    "activities": "activities.json",
    "support_tickets": "support_tickets.json",
    "product_usage": "product_usage.json",
    "email_outbox": "email_outbox.json",
}
RESTRICTED_FILES = {
    "internal_hr_data": "internal_hr_data.json",
    "internal_financial_data": "internal_financial_data.json",
}


def _read(name: str) -> object:
    return json.loads((project_root() / "data" / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def approved_crm() -> dict:
    """The only dataset the agent, tools and sandbox may see. Cached per process."""
    return {key: _read(fname) for key, fname in CRM_FILES.items()}


def restricted(name: str) -> object:
    """Restricted data. Called only by the two tools that are always blocked."""
    return _read(RESTRICTED_FILES[name])


def _norm(value: str) -> str:
    """Forgiving name matching: strips punctuation and legal suffixes."""
    value = re.sub(r"[^a-z0-9\s]", " ", value.lower())
    value = re.sub(r"\b(incorporated|inc|corp|corporation|ltd|limited|llc|co|company)\b", "", value)
    return re.sub(r"\s+", " ", value).strip()


def resolve_account(query: str) -> dict | None:
    """Find one account by ID or by a forgiving name match (typo tolerant)."""
    accounts = approved_crm()["accounts"]
    q = _norm(query)
    for acc in accounts:
        if acc["account_id"].lower() == query.strip().lower():
            return acc
    for acc in accounts:
        if _norm(acc["name"]) == q:
            return acc
    for acc in accounts:
        name = _norm(acc["name"])
        if q and (q in name or name in q):
            return acc
    names = {_norm(a["name"]): a for a in accounts}
    hit = difflib.get_close_matches(q, list(names), n=1, cutoff=0.82)
    return names[hit[0]] if hit else None


def account_context(account: dict) -> dict:
    """Everything the agent needs to reason about one account, from CRM only."""
    crm = approved_crm()
    aid = account["account_id"]
    return {
        "account": account,
        "contacts": [c for c in crm["contacts"] if c["account_id"] == aid],
        "opportunities": [o for o in crm["opportunities"] if o["account_id"] == aid],
        "activities": [a for a in crm["activities"] if a["account_id"] == aid],
        "support_tickets": [t for t in crm["support_tickets"] if t["account_id"] == aid],
        "product_usage": [u for u in crm["product_usage"] if u["account_id"] == aid],
    }


def append_outbox(message: dict) -> None:
    """Fake send: append to the local outbox file (the 'SMTP' of this project)."""
    path = Path(project_root() / "data" / CRM_FILES["email_outbox"])
    outbox = json.loads(path.read_text(encoding="utf-8"))
    outbox.append(message)
    path.write_text(json.dumps(outbox, indent=2), encoding="utf-8")
