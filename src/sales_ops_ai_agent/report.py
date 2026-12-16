"""Monitoring report: aggregates logs/runs.jsonl into a markdown report and an HTML dashboard.

Aggregation only - it never re-runs the agent, so it is free and instant.
A guardrail block or a redaction counts as *handled*, not as a failure; only
status == "error" is counted as a failure. That distinction is what makes the
success rate meaningful for a guarded system.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
from collections import Counter
from datetime import datetime

from .config import project_root

SUCCESS_STATES = {"ok", "blocked", "redacted"}


def load_runs() -> list[dict]:
    path = project_root() / "logs" / "runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def aggregate(runs: list[dict]) -> dict:
    total = len(runs)
    ok = sum(1 for r in runs if r.get("status") in SUCCESS_STATES)
    cost = sum(r.get("cost_usd") or 0 for r in runs)
    latency = [r.get("latency_ms") or 0 for r in runs]
    tools = Counter(t for r in runs for t in (r.get("tools_called") or []))
    blocks = sum(r.get("guardrail_blocks") or 0 for r in runs)
    redactions = sum(1 for r in runs for e in (r.get("guardrail_events") or []) if e.get("action") == "redacted")
    approvals = sum(1 for r in runs if (r.get("hitl_decision") or {}).get("decision") == "approve"
                    and (r.get("hitl_decision") or {}).get("status") == "sent")
    rejections = sum(1 for r in runs if (r.get("hitl_decision") or {}).get("decision") in ("reject", "none")
                     and (r.get("hitl_decision") or {}).get("status") == "blocked")
    failures = Counter(r["failure_reason"] for r in runs if r.get("failure_reason"))
    return {
        "total_runs": total,
        "success": ok,
        "failure": total - ok,
        "success_rate": round(ok / total, 3) if total else 0.0,
        "failure_rate": round((total - ok) / total, 3) if total else 0.0,
        "avg_latency_ms": round(sum(latency) / total, 1) if total else 0.0,
        "max_latency_ms": max(latency) if latency else 0,
        "total_cost_usd": round(cost, 6),
        "avg_cost_usd": round(cost / total, 6) if total else 0.0,
        "tool_calls": tools,
        "total_tool_calls": sum(tools.values()),
        "guardrail_blocks": blocks,
        "output_redactions": redactions,
        "hitl_approvals": approvals,
        "hitl_rejections": rejections,
        "failure_reasons": failures,
        "modes": Counter(r.get("mode", "live") for r in runs),
        "users": Counter(r.get("user_id", "?") for r in runs),
    }


def _md(agg: dict) -> str:
    rows = "\n".join(
        f"| `{tool}` | {count} |" for tool, count in agg["tool_calls"].most_common()
    ) or "| - | 0 |"
    reasons = "\n".join(f"| {r} | {c} |" for r, c in agg["failure_reasons"].most_common()) or "| none | 0 |"
    return f"""# Sales_Ops_AI_Agent - Monitoring Report

Generated from `logs/runs.jsonl` ({agg['total_runs']} runs).

## Headline metrics
| Metric | Value |
|---|---|
| Total runs | {agg['total_runs']} |
| Success rate | {agg['success_rate']:.1%} ({agg['success']} runs) |
| Failure rate | {agg['failure_rate']:.1%} ({agg['failure']} runs) |
| Average latency | {agg['avg_latency_ms']} ms (max {agg['max_latency_ms']} ms) |
| Estimated total cost | ${agg['total_cost_usd']:.6f} |
| Estimated cost per run | ${agg['avg_cost_usd']:.6f} |
| Tool calls | {agg['total_tool_calls']} |
| Guardrail blocks | {agg['guardrail_blocks']} |
| Output redactions | {agg['output_redactions']} |
| HITL approvals | {agg['hitl_approvals']} |
| HITL rejections / no-decision blocks | {agg['hitl_rejections']} |

## Tool usage
| Tool | Calls |
|---|---|
{rows}

## Failure reasons
| Reason | Count |
|---|---|
{reasons}

## How to read this
- A run counts as a success when it ends `ok`, `blocked` or `redacted`. A guardrail block is the
  system working, so counting it as a failure would punish correct behaviour.
- `status: error` is a real failure: a tool crashed or the model call failed.
- Cost is computed from `pricing_usd_per_1k_tokens` in the active config and the token usage
  reported per run. Offline runs are always $0.
"""


def _html(agg: dict, runs: list[dict]) -> str:
    def bar(label: str, value: float, top: float, suffix: str = "") -> str:
        width = 0 if not top else max(2, round(value / top * 100))
        return (
            f'<div class="bar"><span class="lbl">{html.escape(str(label))}</span>'
            f'<span class="track"><span class="fill" style="width:{width}%"></span></span>'
            f'<span class="val">{value}{suffix}</span></div>'
        )

    tools = agg["tool_calls"].most_common()
    top_tool = tools[0][1] if tools else 1
    tool_bars = "".join(bar(t, c, top_tool) for t, c in tools) or "<p>No tool calls yet.</p>"

    recent = "".join(
        f"<tr><td>{html.escape(r.get('run_id',''))}</td><td>{html.escape(str(r.get('status','')))}</td>"
        f"<td>{html.escape(', '.join(r.get('tools_called') or []) or '-')}</td>"
        f"<td>{r.get('latency_ms', 0)}</td><td>${(r.get('cost_usd') or 0):.6f}</td>"
        f"<td>{html.escape(str(r.get('failure_reason') or '-'))}</td></tr>"
        for r in runs[-15:][::-1]
    ) or "<tr><td colspan='6'>No runs yet.</td></tr>"

    cards = [
        ("Total runs", agg["total_runs"]),
        ("Success rate", f"{agg['success_rate']:.0%}"),
        ("Avg latency", f"{agg['avg_latency_ms']} ms"),
        ("Total cost", f"${agg['total_cost_usd']:.6f}"),
        ("Tool calls", agg["total_tool_calls"]),
        ("Guardrail blocks", agg["guardrail_blocks"]),
        ("HITL approvals", agg["hitl_approvals"]),
        ("HITL rejections", agg["hitl_rejections"]),
    ]
    card_html = "".join(
        f'<div class="card"><div class="k">{k}</div><div class="v">{v}</div></div>' for k, v in cards
    )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sales_Ops_AI_Agent - Monitoring Dashboard</title>
<style>
 :root {{ color-scheme: light; }}
 * {{ box-sizing: border-box; }}
 body {{ margin:0; font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
        background:#f6f7f9; color:#14181f; padding:32px; }}
 h1 {{ font-size:22px; margin:0 0 4px; }}
 .sub {{ color:#5b6472; font-size:13px; margin-bottom:24px; }}
 .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:24px; }}
 .card {{ background:#fff; border:1px solid #e3e6ec; border-radius:10px; padding:14px 16px; }}
 .card .k {{ font-size:12px; color:#5b6472; text-transform:uppercase; letter-spacing:.04em; }}
 .card .v {{ font-size:24px; font-weight:650; margin-top:6px; }}
 section {{ background:#fff; border:1px solid #e3e6ec; border-radius:10px; padding:18px 20px; margin-bottom:20px; }}
 h2 {{ font-size:14px; margin:0 0 14px; text-transform:uppercase; letter-spacing:.05em; color:#3b4453; }}
 .bar {{ display:grid; grid-template-columns:190px 1fr 60px; align-items:center; gap:10px; margin:7px 0; font-size:13px; }}
 .track {{ background:#eef1f5; height:9px; border-radius:6px; overflow:hidden; }}
 .fill {{ display:block; height:100%; background:#2f6feb; border-radius:6px; }}
 .lbl {{ color:#3b4453; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
 .val {{ text-align:right; font-variant-numeric:tabular-nums; color:#14181f; }}
 table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
 th {{ text-align:left; color:#5b6472; font-weight:600; border-bottom:1px solid #e3e6ec; padding:8px 6px; }}
 td {{ padding:7px 6px; border-bottom:1px solid #f0f2f5; font-variant-numeric:tabular-nums; }}
 code {{ background:#f0f2f5; padding:1px 5px; border-radius:4px; }}
</style></head><body>
<h1>Sales_Ops_AI_Agent - Monitoring Dashboard</h1>
<div class="sub">Generated from <code>logs/runs.jsonl</code> - {agg['total_runs']} runs, modes
 {', '.join(f'{k}: {v}' for k, v in agg['modes'].items()) or 'none'}.</div>
<div class="grid">{card_html}</div>
<section><h2>Tool usage</h2>{tool_bars}</section>
<section><h2>Recent runs</h2>
<table><thead><tr><th>Run</th><th>Status</th><th>Tools</th><th>Latency (ms)</th><th>Cost</th><th>Failure reason</th></tr></thead>
<tbody>{recent}</tbody></table></section>
</body></html>
"""


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(prog="generate-monitoring-report").parse_args(argv)
    runs = load_runs()
    if not runs:
        print("No runs in logs/runs.jsonl yet. Run `uv run salesops-agent ask \"...\"` first.")
        return 1
    agg = aggregate(runs)
    out = project_root() / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / "monitoring_report.md").write_text(_md(agg), encoding="utf-8")
    (out / "dashboard.html").write_text(_html(agg, runs), encoding="utf-8")

    # JSON: the same numbers for a script or a dashboard to consume.
    payload = {"generated_at": datetime.now().isoformat(timespec="seconds"), **agg}
    (out / "monitoring_report.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    # CSV: long format (section, metric, value) so mixed types survive a spreadsheet.
    rows = [("headline", "total_runs", agg["total_runs"]),
            ("headline", "success_rate", agg["success_rate"]),
            ("headline", "failure_rate", agg["failure_rate"]),
            ("headline", "avg_latency_ms", agg["avg_latency_ms"]),
            ("headline", "max_latency_ms", agg["max_latency_ms"]),
            ("headline", "total_cost_usd", agg["total_cost_usd"]),
            ("headline", "avg_cost_usd", agg["avg_cost_usd"]),
            ("headline", "total_tool_calls", agg["total_tool_calls"]),
            ("headline", "guardrail_blocks", agg["guardrail_blocks"]),
            ("headline", "output_redactions", agg["output_redactions"]),
            ("headline", "hitl_approvals", agg["hitl_approvals"]),
            ("headline", "hitl_rejections", agg["hitl_rejections"])]
    rows += [("tool", tool, count) for tool, count in agg["tool_calls"].most_common()]
    rows += [("failure_reason", reason, count) for reason, count in agg["failure_reasons"].most_common()]
    rows += [("mode", mode, count) for mode, count in agg["modes"].items()]
    with (out / "monitoring_report.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["section", "metric", "value"])
        writer.writerows(rows)

    print(f"Aggregated {agg['total_runs']} runs -> reports/monitoring_report.md|json|csv, reports/dashboard.html")
    print(f"Success rate {agg['success_rate']:.1%} | avg latency {agg['avg_latency_ms']} ms | "
          f"cost ${agg['total_cost_usd']:.6f} | blocks {agg['guardrail_blocks']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
