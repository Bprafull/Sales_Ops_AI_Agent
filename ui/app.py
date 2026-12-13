"""Streamlit console: chat + human approval buttons + run history.

Run it with:  uv run streamlit run ui/app.py    (or: uv run salesops-agent ui)
The approval buttons are the real HITL gate: they only change the `approval`
value passed to the same agent.run() the CLI uses. There is no second send path.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))  # so `streamlit run` works without an install step

from dotenv import load_dotenv  # noqa: E402

from sales_ops_ai_agent import agent, runtime, state  # noqa: E402
from sales_ops_ai_agent.config import load_config, project_root  # noqa: E402

load_dotenv(project_root() / ".env")
st.set_page_config(page_title="Sales_Ops_AI_Agent", page_icon="S", layout="wide")

# --- sidebar: identity + mode -------------------------------------------------
with st.sidebar:
    st.header("Run settings")
    user = st.text_input("User id", "praful")
    session = st.text_input("Session id", "ui-session")
    thread = st.text_input("Thread id", "ui-thread")
    offline = st.toggle("Offline (free, no API calls)", value=not os.environ.get("OPENROUTER_API_KEY"))
    st.caption("Config: " + json.loads((project_root() / "config" / "active.json").read_text())["active_config"])
    st.divider()
    st.subheader("Recent runs")
    for r in state.recent_runs(user if user != "all" else None, limit=8):
        st.write(f"`{r['status']}` {r['run_id'][-13:]} - {r['latency_ms']:.0f} ms")

cfg = load_config(offline=offline)
st.title("Sales_Ops_AI_Agent")
st.caption(f"{'offline' if cfg.offline else 'live'} mode - config {cfg.config_version} - prompt {cfg.prompt_version}")

history_key = f"messages::{user}::{session}::{thread}"
st.session_state.setdefault(history_key, [])

# --- chat --------------------------------------------------------------------
for msg in st.session_state[history_key]:
    with st.chat_message(msg["role"]):
        st.write(msg["content"])

question = st.chat_input("Ask about pipeline, account risk, renewals, tickets...")
if question:
    st.session_state[history_key].append({"role": "user", "content": question})
    ctx = runtime.RunContext(run_id=runtime.new_run_id(), user_id=user, session_id=session,
                             thread_id=thread, mode="offline" if cfg.offline else "live")
    result = agent.run(question, cfg, ctx)  # first pass: no approval yet
    st.session_state["last_result"] = result
    st.session_state[history_key].append({"role": "assistant", "content": result["answer"]})
    st.rerun()

# --- approval gate -----------------------------------------------------------
result = st.session_state.get("last_result")
if result and (result["hitl_decision"] or any("draft" in t["tool"] for t in result["tools_called"])):
    st.divider()
    st.subheader("Human approval required")
    st.json(result["hitl_decision"] or {"action": "send_email", "status": "pending"})
    col1, col2 = st.columns(2)
    decision = None
    if col1.button("Approve and send", type="primary"):
        decision = "approve"
    if col2.button("Reject"):
        decision = "reject"
    if decision:
        ctx = runtime.RunContext(run_id=runtime.new_run_id(), user_id=user, session_id=session,
                                 thread_id=thread, mode="offline" if cfg.offline else "live")
        again = agent.run(
            "Draft and send a follow-up email to Acme Corp about next steps.", cfg, ctx, approval=decision
        )
        st.success(f"Decision '{decision}' recorded - {again['status']}")
        st.write(again["answer"])
        st.session_state["last_result"] = again
        st.session_state[history_key].append({"role": "assistant", "content": again["answer"]})
