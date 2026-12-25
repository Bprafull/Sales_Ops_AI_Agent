"""Streamlit console: chat + human approval buttons + run history.

Run it with:  uv run streamlit run ui/app.py    (or: uv run salesops-agent ui)
The approval buttons act on the exact staged draft shown on screen. Approval is
bound to the SHA-256 of (recipient, subject, body); editing any field changes the
hash and requires the edited draft to be staged and approved afresh. Sending goes
through agent.execute_decision -> send_email -> run_tool, the same gate as the CLI.

No authentication: the user/session ids below are free text. Local single-user demo only.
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

from sales_ops_ai_agent import agent, hitl, runtime, state  # noqa: E402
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
    result = agent.run(question, cfg, ctx)  # never sends: drafts are only staged
    st.session_state["last_result"] = result
    st.session_state["staged_draft"] = result.get("pending_approval")
    st.session_state[history_key].append({"role": "assistant", "content": result["answer"]})
    st.rerun()

# --- approval gate (payload-bound) ----------------------------------------
staged = st.session_state.get("staged_draft")
if staged:
    st.divider()
    st.subheader("Human approval required")
    st.caption("Approval applies only to this exact recipient, subject and body.")
    to = st.text_input("To", staged["to"], key=f"to::{staged['payload_sha256']}")
    subject = st.text_input("Subject", staged["subject"], key=f"subj::{staged['payload_sha256']}")
    body = st.text_area("Body", staged["body"], height=160, key=f"body::{staged['payload_sha256']}")
    current_hash = hitl.payload_hash(to, subject, body)
    st.code(f"staged payload_sha256 : {staged['payload_sha256']}\ncurrent payload_sha256: {current_hash}")

    def _ctx() -> runtime.RunContext:
        return runtime.RunContext(run_id=runtime.new_run_id(), user_id=user, session_id=session,
                                  thread_id=thread, mode="offline" if cfg.offline else "live")

    if current_hash != staged["payload_sha256"]:
        # Any edit invalidates the old approval target. Stage the edited payload as a new
        # draft (new hash); the human must then approve that one explicitly.
        st.warning("The draft was edited. The previous approval target no longer matches; "
                   "stage the edited draft to approve it.")
        if st.button("Stage edited draft for approval"):
            edited = {"to": to, "subject": subject, "body": body, "payload_sha256": current_hash}
            state.ensure(user, session, thread)
            state.stage_draft(user, session, thread, edited, current_hash)
            st.session_state["staged_draft"] = edited
            st.rerun()
    else:
        col1, col2 = st.columns(2)
        decision = None
        if col1.button("Approve and send this exact draft", type="primary"):
            decision = "approve"
        if col2.button("Reject"):
            decision = "reject"
        if decision:
            outcome = agent.execute_decision(_ctx(), cfg, staged["payload_sha256"],
                                             current_hash, decision)
            st.success(f"Decision '{decision}' recorded - {outcome['status']}")
            st.write(outcome["answer"])
            st.json(outcome["hitl_decision"])
            st.session_state["staged_draft"] = None
            st.session_state[history_key].append({"role": "assistant", "content": outcome["answer"]})
