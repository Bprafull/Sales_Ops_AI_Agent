"""Sandboxed data analysis over approved CRM data.

The agent writes one Python *expression*, never a script. We parse it with
`ast`, walk it, and reject anything that is not arithmetic over the six CRM
lists. No imports, no attribute access, no file, no network.

Evaluation runs in a separate `python -I` worker process that is killed after 3 s
(see run_expression). Residual risk is documented in the README: same OS user, no
container, memory capped only on POSIX.

What it cannot see: internal_hr_data, internal_financial_data. They are not
in the namespace, and the token check blocks naming them.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

from langchain_core.tools import tool

from .. import data
from ._guard import run_tool

SAFE_NAMES = {
    "accounts", "contacts", "opportunities", "activities", "tickets", "usage",
    "len", "sum", "min", "max", "sorted", "round", "abs", "set", "list", "dict",
    "tuple", "any", "all", "float", "int", "str", "True", "False", "None",
}
SAFE_FUNCS = {"len", "sum", "min", "max", "sorted", "round", "abs", "set", "list", "dict", "tuple", "any", "all", "float", "int", "str"}
WORKER = Path(__file__).with_name("_sandbox_worker.py")
MAX_MEMORY_MB = 512  # enforced by the worker on POSIX only (no `resource` module on Windows)

# Static size bounds. They stop the obvious CPU/memory bombs before any process starts;
# the killable worker is the backstop for whatever slips through.
MAX_POW_EXPONENT = 64        # 10 ** 64 is fine; 9 ** 9 ** 9 is not
MAX_SEQ_REPEAT = 10_000      # [0] * 10_000 is fine; [0] * 10 ** 9 is not
MAX_INT_LITERAL = 10 ** 12
MAX_COMPREHENSION_DEPTH = 3
MAX_AST_NODES = 400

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

    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise SandboxError(f"expression too large ({len(nodes)} AST nodes > {MAX_AST_NODES})")
    generators = sum(len(n.generators) for n in nodes if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)))
    if generators > MAX_COMPREHENSION_DEPTH:
        raise SandboxError(f"too many nested comprehension loops (> {MAX_COMPREHENSION_DEPTH})")

    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            if abs(node.value) > MAX_INT_LITERAL:
                raise SandboxError("integer literal too large")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            exp = node.right
            if not (isinstance(exp, ast.Constant) and isinstance(exp.value, (int, float))
                    and abs(exp.value) <= MAX_POW_EXPONENT) or isinstance(node.left, ast.BinOp) and isinstance(node.left.op, ast.Pow):
                raise SandboxError(f"exponent must be a literal <= {MAX_POW_EXPONENT}")
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.LShift, ast.RShift)):
            raise SandboxError("bit shifts are not allowed")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            # Sequence repetition (list/tuple/str literal * n): n must be a small int literal.
            for seq, count in ((node.left, node.right), (node.right, node.left)):
                is_seq = isinstance(seq, (ast.List, ast.Tuple, ast.Set, ast.ListComp)) or (
                    isinstance(seq, ast.Constant) and isinstance(seq.value, str))
                if is_seq and not (isinstance(count, ast.Constant) and isinstance(count.value, int)
                                   and count.value <= MAX_SEQ_REPEAT):
                    raise SandboxError(f"sequence repetition must be an int literal <= {MAX_SEQ_REPEAT}")
        if isinstance(node, FORBIDDEN_NODES):
            raise SandboxError(f"node '{type(node).__name__}' is not allowed")
        if isinstance(node, ast.Name) and node.id not in allowed:
            raise SandboxError(f"name '{node.id}' is not allowed")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in SAFE_FUNCS:
                raise SandboxError("only whitelisted builtin calls are allowed")


def run_expression(code: str, timeout: int = 3) -> object:
    """Validate in-process, then evaluate in a separate, killable Python process.

    The child is started with `python -I` (isolated mode: no site, no env vars, no cwd
    on sys.path), receives only the CRM lists as JSON on stdin, and is killed by
    subprocess.run if it exceeds `timeout` seconds of wall clock. On POSIX it also caps
    its own CPU time and address space. This is OS-process separation, NOT a container:
    the child runs as the same OS user with the same filesystem/network rights, and the
    AST whitelist is what keeps it from reaching them.
    """
    tree = ast.parse(code, mode="eval")
    _check(tree)
    request = json.dumps({"code": code, "env": _namespace(), "cpu_s": timeout, "mem_mb": MAX_MEMORY_MB},
                         default=str)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(WORKER)], input=request, capture_output=True,
            text=True, encoding="utf-8", timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:  # subprocess.run kills the child before raising
        raise SandboxError("execution timed out (worker process killed)") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise SandboxError(f"worker exited abnormally (code {proc.returncode})")
    try:
        reply = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SandboxError("worker output was not valid JSON (possibly truncated)") from exc
    if not reply.get("ok"):
        raise SandboxError(reply.get("error", "evaluation failed"))
    return reply["value"]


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
