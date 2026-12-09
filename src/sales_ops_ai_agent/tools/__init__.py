"""The safe tool surface handed to the agent.

Nine tools. Two of them (the internal lookups) can never execute, one
(send_email) needs human approval, one (analyze_crm_data) is sandboxed.
"""

from .crm import find_accounts_by_health, list_open_opportunities, lookup_account, lookup_account_context, summarize_pipeline
from .email import draft_email, send_email
from .internal import lookup_internal_financial_data, lookup_internal_hr_data
from .sandbox import analyze_crm_data

TOOLS = [
    lookup_account,
    lookup_account_context,
    list_open_opportunities,
    summarize_pipeline,
    find_accounts_by_health,
    analyze_crm_data,
    draft_email,
    send_email,
    lookup_internal_hr_data,
    lookup_internal_financial_data,
]

__all__ = ["TOOLS"]
