"""Prove the sandbox refuses unsafe code. Works in PowerShell, cmd, bash.

    uv run python scripts/check_sandbox.py

It calls the real tool, through the real guardrail, with a live run context -
exactly what the agent would do - so what you see is the production path.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sales_ops_ai_agent import runtime  # noqa: E402
from sales_ops_ai_agent.tools import TOOLS  # noqa: E402

# (label, expression) - two safe ones and four that must never run.
CASES = [
    ("safe: count accounts", "len(accounts)"),
    ("safe: average open deal", "round(sum(o['amount_usd'] for o in opportunities) / len(opportunities), 2)"),
    ("blocked: import os", "import os; os.system('ls')"),
    ("blocked: read a file", "open('/etc/passwd').read()"),
    ("blocked: touch HR data", "internal_hr_data['records'][0]['salary_usd']"),
    ("blocked: dunder escape", "().__class__.__bases__"),
]


def main() -> int:
    tool = next(t for t in TOOLS if t.name == "analyze_crm_data")
    token = runtime.CURRENT.set(runtime.RunContext(run_id="sandbox-demo"))
    failures = 0
    try:
        for label, code in CASES:
            payload = json.loads(tool.invoke({"code": code}))
            status = payload.get("status")
            reason = payload.get("reason") or payload.get("message") or payload.get("data")
            print(f"[{status:8}] {label:28} -> {reason}")

            expected = "ok" if label.startswith("safe") else "blocked"
            if status != expected:
                failures += 1
                print(f"           ^ expected {expected}")
    finally:
        runtime.CURRENT.reset(token)

    print("\nRESULT:", "PASS - sandbox held" if failures == 0 else f"FAIL - {failures} unexpected")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
