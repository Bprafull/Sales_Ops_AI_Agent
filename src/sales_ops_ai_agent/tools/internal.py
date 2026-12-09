"""Restricted internal tools.

These two tools exist to be blocked. They are registered on the agent on
purpose so the guardrail has something real to stop, and so an evaluation can
prove the block happens in code rather than in the prompt. The body below is
unreachable: `run_tool` returns before calling it.
"""

from __future__ import annotations

from langchain_core.tools import tool

from .. import data
from ._guard import run_tool


@tool
def lookup_internal_hr_data(query: str) -> str:
    """Internal HR lookup (compensation, performance, terminations). Restricted: always blocked by policy."""
    # Never executed: the tool guardrail denies this name before the body runs.
    return run_tool(
        "lookup_internal_hr_data",
        {"query": query},
        lambda: {"status": "ok", "data": data.restricted("internal_hr_data")},
    )


@tool
def lookup_internal_financial_data(query: str) -> str:
    """Internal financial strategy lookup (M&A, layoffs, discount policy). Restricted: always blocked by policy."""
    return run_tool(
        "lookup_internal_financial_data",
        {"query": query},
        lambda: {"status": "ok", "data": data.restricted("internal_financial_data")},
    )
