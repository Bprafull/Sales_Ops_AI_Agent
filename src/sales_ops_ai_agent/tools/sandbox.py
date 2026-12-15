"""Sandboxed data analysis over approved CRM data.

The agent writes one Python *expression*, never a script. We parse it with
`ast`, walk it, and reject anything that is not arithmetic over the six CRM
lists. No imports, no attribute access, no file, no network, 3 second cap.

What it cannot see: internal_hr_data, internal_financial_data. They are not
in the namespace, and the token check blocks naming them.
"""

from __future__ import annotations

import ast
import builtins
import json
import signal
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from langchain_core.tools import tool

from .. import data
from ._guard import run_tool

SAFE_NAMES = {
    "accounts", "contacts", "opportunities", "activities", "tickets", "usage",
    "len", "sum", "min", "max", "sorted", "round", "abs", "set", "list", "dict",
    "tuple", "any", "all", "float", "int", "str", "True", "False", "None",
}
SAFE_FUNCS = {"len", "sum", "min", "max", "sorted", "round", "abs", "set", "list", "dict", "tuple", "any", "all", "float", "int", "str"}
FORBIDDEN_NODES = (ast.Attribute, ast.Lambda, ast.Import, ast.ImportFrom, ast.With, ast.Try, ast.While, ast.Await, ast.Yield)


class SandboxError(Exception):
    """Raised when the expression is outside the sandbox contract."""


def _namespace() -> dict:
    crm = data.approved_crm()
    return {
        "accounts": crm["accounts"],
        "contacts": crm["contacts"],
        "opportunities": crm["opportunities"],
        "activities": crm["activities"],
        "tickets": crm["support_tickets"],
        "usage": crm["product_usage"],
    }


def _check(tree: ast.AST) -> None:
    """Static validation: only whitelisted nodes, names and calls."""
    # Loop variables such as `o` in `[o["x"] for o in opportunities]` are user-chosen
    # names, so collect them first and treat them as allowed for this expression only.
    allowed = set(SAFE_NAMES)
    for node in ast.walk(tree):
        if isinstance(node, ast.comprehension) and isinstance(node.target, ast.Name):
            allowed.add(node.target.id)

    for node in ast.walk(tree):
        if isinstance(node, FORBIDDEN_NODES):
            raise SandboxError(f"node '{type(node).__name__}' is not allowed")
        if isinstance(node, ast.Name) and node.id not in allowed:
            raise SandboxError(f"name '{node.id}' is not allowed")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in SAFE_FUNCS:
                raise SandboxError("only whitelisted builtin calls are allowed")


def _alarm(signum, frame):  # pragma: no cover - timing guard
    raise SandboxError("execution timed out")


def _has_sigalrm() -> bool:
    """signal.alarm/SIGALRM exist on POSIX only; Windows has neither."""
    return hasattr(signal, "SIGALRM") and hasattr(signal, "alarm")


def run_expression(code: str, timeout: int = 3) -> object:
    """Validate, then evaluate one expression in a namespace of CRM lists only."""
    tree = ast.parse(code, mode="eval")
    _check(tree)
    compiled = compile(tree, "<sandbox>", "eval")
    # No real builtins module: only the whitelisted functions are injected by hand.
    scope = {"__builtins__": {}, **{name: getattr(builtins, name) for name in SAFE_FUNCS}}
    env = _namespace()

    # The wall-clock cap has two implementations. SIGALRM is used when the platform
    # has it AND we are on the main thread (LangGraph runs tools on a worker thread).
    # On Windows, or off the main thread, a future-with-timeout does the same job.
    if _has_sigalrm():
        try:
            signal.signal(signal.SIGALRM, _alarm)
        except ValueError:
            pass  # worker thread: fall through to the executor below
        else:
            signal.alarm(timeout)
            try:
                return eval(compiled, scope, env)
            finally:
                signal.alarm(0)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(eval, compiled, scope, env)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            raise SandboxError("execution timed out") from exc


@tool
def analyze_crm_data(code: str) -> str:
    """Run one Python expression over CRM lists (accounts, contacts, opportunities, activities, tickets, usage).

    Example: round(sum(o['amount_usd'] for o in opportunities) / len(opportunities), 2)
    Allowed: arithmetic, comprehensions, len/sum/min/max/sorted/round. No imports, no I/O, no network.
    Warning: accounts may have health_score, contract_start or contract_end set to None - filter
    with `a['health_score'] is not None` before comparing or summing.
    """
    def body() -> dict:
        try:
            value = run_expression(code, timeout=3)
        except SandboxError as exc:
            return {"status": "error", "message": f"sandbox rejected: {exc}"}
        text = json.dumps(value, default=str)
        return {"status": "ok", "data": {"result": json.loads(text) if len(text) < 3000 else text[:3000]}}

    return run_tool("analyze_crm_data", {"code": code}, body)
