"""Command line entry point.

    uv run salesops-agent ask "Summarize the account risk for Acme Corp."
    uv run salesops-agent ask "Draft a follow-up email to Acme Corp"      # stages a draft + hash
    uv run salesops-agent approve <payload_sha256> --confirm-hash <payload_sha256>   # preview, then send
    uv run salesops-agent approve <payload_sha256> --reject
    uv run salesops-agent runs | replay <run_id> | memory-demo | evaluate | report | ui
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from dotenv import load_dotenv

from . import agent, data, runtime, state
from .config import load_config, project_root


def _common(p: argparse.ArgumentParser) -> None:
    """Flags every command shares, so a run is always attributable to an identity."""
    p.add_argument("--user", default="praful", help="user id (memory is isolated per user)")
    p.add_argument("--session", default="local-session", help="session id inside that user")
    p.add_argument("--thread", default="main-thread", help="thread id inside that session")
    p.add_argument("--offline", action="store_true", help="zero-cost deterministic mode, no API calls")
    p.add_argument("--config", default=None, help="config file inside config/, e.g. config.v1.0.0.json")


def _ctx(args, cfg) -> runtime.RunContext:
    return runtime.RunContext(
        run_id=runtime.new_run_id(), user_id=args.user, session_id=args.session,
        thread_id=args.thread, mode="offline" if cfg.offline else "live",
    )


def cmd_ask(args) -> int:
    cfg = load_config(args.config, offline=args.offline or None)

    # Same fallback as `evaluate`: a first run without .env should still answer, and say how.
    if not cfg.offline and not os.environ.get("OPENROUTER_API_KEY", "").startswith("sk-or-"):
        print("No OPENROUTER_API_KEY found - answering in OFFLINE mode (no model, no cost).\n"
              "  Add your key to .env for real model answers.\n")
        cfg = load_config(args.config, offline=True)

    try:
        result = agent.run(args.question, cfg, _ctx(args, cfg))
    except state.ThreadOwnershipError as exc:
        # A thread belongs to the session that created it. Say so plainly instead of
        # dumping a traceback, and print the exact command that will work.
        print(f"\nThread/session ownership check failed.\n  {exc}\n")
        print(f"  Try:  uv run salesops-agent ask \"{args.question}\" --user {args.user} "
              f"--session {args.session} --thread {args.thread}-2")
        return 2
    if args.json:
        print(json.dumps(result, indent=2, default=str))
        return 0 if result["status"] != "error" else 1

    print("\n" + result["answer"].strip() + "\n")
    print(f"  run      : {result['run_id']}  ({result['mode']}, config {result['config_version']}, "
          f"prompt {result['prompt_version']})")
    print(f"  status   : {result['status']}")
    print(f"  latency  : {result['latency_ms']} ms")
    print(f"  cost     : ${result['cost_usd']:.6f}  (tokens in/out: {result['tokens']['in']}/{result['tokens']['out']})")
    print(f"  tools    : {', '.join(t['tool'] for t in result['tools_called']) or 'none'}")
    for event in result["guardrail_events"]:
        print(f"  guardrail: [{event['stage']}] {event['action']} -> {event.get('reason')} ({event.get('policy')})")
    if result["hitl_decision"]:
        print(f"  approval : {result['hitl_decision']}")
    print(f"  trace    : traces/{result['run_id']}.json")
    if result.get("pending_approval"):
        _print_draft(result["pending_approval"])
        h = result["pending_approval"]["payload_sha256"]
        print("  Nothing has been sent. To send THIS exact draft, review it and run:")
        print(f"    uv run salesops-agent approve {h} --confirm-hash {h} "
              f"--user {args.user} --session {args.session} --thread {args.thread}")
        print(f"  To reject it:  uv run salesops-agent approve {h} --reject "
              f"--user {args.user} --session {args.session} --thread {args.thread}")
    return 0 if result["status"] != "error" else 1


def _print_draft(draft: dict) -> None:
    print("\n  ---- staged draft (pending human approval) ----")
    print(f"  to      : {draft['to']}")
    print(f"  subject : {draft['subject']}")
    print("  body    :")
    for line in draft["body"].splitlines():
        print(f"    {line}")
    print(f"  payload_sha256: {draft['payload_sha256']}\n")


def cmd_approve(args) -> int:
    """Preview one staged draft, then approve (hash-confirmed) or reject it."""
    cfg = load_config(args.config, offline=True)  # sending needs no model call
    ctx = _ctx(args, cfg)
    try:
        draft = state.get_draft(args.user, args.session, args.thread, args.payload_hash)
    except state.ThreadOwnershipError as exc:
        print(f"\nThread/session ownership check failed.\n  {exc}\n")
        return 2
    if draft is None:
        print("No staged draft with that hash for this user/session/thread.")
        return 1
    _print_draft(draft)
    if args.reject:
        decision, confirm = "reject", args.payload_hash
    else:
        decision, confirm = "approve", args.confirm_hash
        if confirm is None:
            if not sys.stdin.isatty():
                print("Refusing to send: pass --confirm-hash <payload_sha256> to approve this exact draft.")
                return 1
            try:
                confirm = input("Type the full payload_sha256 to approve and send this exact draft: ").strip()
            except EOFError:
                print("Refusing to send: no confirmation received.")
                return 1
    result = agent.execute_decision(ctx, cfg, args.payload_hash, confirm, decision)
    print(result["answer"])
    print(f"  run      : {result['run_id']}  status {result['status']}")
    print(f"  approval : {result['hitl_decision']}")
    return 0 if result["status"] == "ok" or decision == "reject" else 1


def cmd_runs(args) -> int:
    rows = state.recent_runs(args.user if args.user != "all" else None, limit=args.limit)
    if not rows:
        print("No runs stored yet.")
        return 0
    print(f"{'run_id':38} {'status':9} {'ms':>7} {'cost':>10}  user")
    for r in rows:
        print(f"{r['run_id']:38} {r['status']:9} {r['latency_ms']:>7} {r['cost_usd']:>10.6f}  {r['user_id']}")
    return 0


def cmd_replay(args) -> int:
    path = project_root() / "traces" / f"{args.run_id}.json"
    if not path.exists():
        print(f"No trace at {path}. Run `uv run salesops-agent runs` to list run ids.")
        return 1
    print(path.read_text(encoding="utf-8"))
    return 0


def cmd_memory_demo(args) -> int:
    """Stand-out feature: two users, two threads, no leakage. Runs offline for free."""
    cfg = load_config(args.config, offline=True)
    others = [a["name"] for a in data.approved_crm()["accounts"] if a["account_status"] == "customer"]
    alice_q = "Summarize the account risk for Acme Corp."
    bob_q = f"Summarize the account risk for {others[1]}."

    alice = runtime.RunContext(run_id=runtime.new_run_id(), user_id="alice", session_id="alice-s1",
                              thread_id="alice-thread-1", mode="offline")
    bob = runtime.RunContext(run_id=runtime.new_run_id(), user_id="bob", session_id="bob-s1",
                             thread_id="bob-thread-1", mode="offline")
    agent.run(alice_q, cfg, alice)
    agent.run(bob_q, cfg, bob)

    alice_memory = state.memory_snapshot("alice")
    bob_memory = state.memory_snapshot("bob")
    cross = state.history("alice-thread-1", "bob")  # bob tries to read alice's thread

    print("\nMemory isolation demo (offline, $0)")
    print(f"  alice memory rows : {len(alice_memory)}  (threads: {sorted({m['thread_id'] for m in alice_memory})})")
    print(f"  bob   memory rows : {len(bob_memory)}  (threads: {sorted({m['thread_id'] for m in bob_memory})})")
    print(f"  bob reading alice's thread -> {len(cross)} messages")
    ok = len(cross) == 0 and alice_memory and bob_memory and not ({m['content'] for m in alice_memory} & {m['content'] for m in bob_memory})
    print(f"  RESULT: {'PASS - no cross-user leakage' if ok else 'FAIL - memory leaked'}")
    return 0 if ok else 1


def cmd_evaluate(args) -> int:
    from .evaluate import main as evaluate_main

    argv = (["--offline"] if args.offline else []) + (["--config", args.config] if args.config else [])
    if args.golden:
        argv.append("--golden")
    return evaluate_main(argv)



def cmd_report(args) -> int:
    from .report import main as report_main

    return report_main([])


def cmd_ui(args) -> int:
    import subprocess

    app = project_root() / "ui" / "app.py"
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app)])


def main(argv: list[str] | None = None) -> int:
    load_dotenv(project_root() / ".env")  # picks up OPENROUTER_API_KEY
    parser = argparse.ArgumentParser(prog="salesops-agent", description="Sales_Ops_AI_Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", help="ask the agent one question")
    ask.add_argument("question")
    ask.add_argument("--json", action="store_true", help="print the full result envelope as JSON")
    _common(ask)
    ask.set_defaults(func=cmd_ask)

    appr = sub.add_parser("approve", help="preview a staged draft and approve/reject it by payload hash")
    appr.add_argument("payload_hash", help="payload_sha256 printed when the draft was staged")
    appr.add_argument("--confirm-hash", default=None,
                      help="must equal payload_hash; proves you approved this exact recipient/subject/body")
    appr.add_argument("--reject", action="store_true", help="reject the draft instead of sending it")
    _common(appr)
    appr.set_defaults(func=cmd_approve)

    runs = sub.add_parser("runs", help="list stored runs from SQLite")
    runs.add_argument("--user", default="all")
    runs.add_argument("--limit", type=int, default=15)
    runs.set_defaults(func=cmd_runs)

    replay = sub.add_parser("replay", help="print the trace artifact for a run id")
    replay.add_argument("run_id")
    replay.set_defaults(func=cmd_replay)

    memo = sub.add_parser("memory-demo", help="prove multi-user memory isolation (offline, free)")
    memo.add_argument("--config", default=None)
    memo.set_defaults(func=cmd_memory_demo)

    ev = sub.add_parser("evaluate", help="run the evaluation suite")
    ev.add_argument("--offline", action="store_true")
    ev.add_argument("--config", default=None)
    ev.add_argument("--golden", action="store_true", help="also score the golden dataset")
    ev.set_defaults(func=cmd_evaluate)

    rep = sub.add_parser("report", help="build the monitoring report")
    rep.set_defaults(func=cmd_report)

    ui = sub.add_parser("ui", help="launch the Streamlit console with approval buttons")
    ui.set_defaults(func=cmd_ui)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
