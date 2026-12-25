"""SQLite state: users -> sessions -> threads -> messages / runs.

This hierarchy is what makes memory isolation checkable. History is read by
thread_id *and* verified against the owning user, so a second user cannot pull
the first user's conversation even if they guess the thread id.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import project_root

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, user_id TEXT, session_id TEXT, thread_id TEXT,
    status TEXT, tools TEXT, cost_usd REAL, latency_ms REAL, created_at REAL);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id);
CREATE TABLE IF NOT EXISTS staged_drafts_v2 (
    payload_hash TEXT NOT NULL, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
    thread_id TEXT NOT NULL, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
    status TEXT NOT NULL, created_at REAL NOT NULL, decided_at REAL,
    PRIMARY KEY (payload_hash, user_id, session_id, thread_id));
"""


class ThreadOwnershipError(RuntimeError):
    """Raised when a thread is reused by a different session."""


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Open, commit on success / roll back on error, and ALWAYS close.

    (`with sqlite3.connect(...)` alone only manages the transaction; it leaves the
    connection open, which leaks file handles and locks the DB file on Windows.)
    """
    path: Path = project_root() / ".state"
    path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path / "salesops.db")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()


def ensure(user_id: str, session_id: str, thread_id: str) -> None:
    """Create the user/session/thread rows on first use; refuse cross-owner reuse."""
    now = time.time()
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO users VALUES (?, ?)", (user_id, now))
        conn.execute("INSERT OR IGNORE INTO sessions VALUES (?, ?, ?)", (session_id, user_id, now))
        conn.execute("INSERT OR IGNORE INTO threads VALUES (?, ?, ?)", (thread_id, session_id, now))
        _require_owner(conn, user_id, session_id, thread_id)


def _require_owner(conn: sqlite3.Connection, user_id: str, session_id: str, thread_id: str) -> None:
    """Every read-modify path calls this. Errors never reveal who owns the thread."""
    srow = conn.execute("SELECT user_id FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    if srow is None or srow["user_id"] != user_id:
        raise ThreadOwnershipError(
            f"session '{session_id}' is not available to this user. Choose a different --session.")
    trow = conn.execute("SELECT session_id FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
    if trow is None or trow["session_id"] != session_id:
        raise ThreadOwnershipError(
            f"thread '{thread_id}' is not available to this session. Choose a new --thread, "
            f"or delete the .state folder to start over.")

def _owner_of(conn: sqlite3.Connection, thread_id: str) -> str | None:
    row = conn.execute(
        "SELECT s.user_id FROM threads t JOIN sessions s ON s.session_id = t.session_id WHERE t.thread_id = ?",
        (thread_id,),
    ).fetchone()
    return row["user_id"] if row else None


def history(thread_id: str, user_id: str, limit: int = 6) -> list[dict]:
    """Last `limit` messages, but only if this user owns the thread."""
    with connect() as conn:
        if _owner_of(conn, thread_id) != user_id:
            return []  # isolation: no ownership, no memory
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE thread_id = ? ORDER BY id DESC LIMIT ?",
            (thread_id, limit),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def add_message(user_id: str, session_id: str, thread_id: str, role: str, content: str) -> None:
    """Append one message, but only into a thread this user/session owns."""
    with connect() as conn:
        _require_owner(conn, user_id, session_id, thread_id)
        conn.execute(
            "INSERT INTO messages (thread_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (thread_id, role, content, time.time()),
        )


def stage_draft(user_id: str, session_id: str, thread_id: str, draft: dict, digest: str) -> None:
    """Persist a draft awaiting human approval, bound to its owner and payload hash.

    Re-drafting an identical payload in the same thread is a new draft event, so it
    goes back to 'pending' and needs a fresh human decision.
    """
    with connect() as conn:
        _require_owner(conn, user_id, session_id, thread_id)
        conn.execute(
            """INSERT INTO staged_drafts_v2 VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL)
               ON CONFLICT (payload_hash, user_id, session_id, thread_id)
               DO UPDATE SET status = 'pending', created_at = excluded.created_at, decided_at = NULL""",
            (digest, user_id, session_id, thread_id, draft["to"], draft["subject"], draft["body"], time.time()),
        )


def get_draft(user_id: str, session_id: str, thread_id: str, digest: str) -> dict | None:
    """Fetch a staged draft only if it belongs to this user/session/thread."""
    with connect() as conn:
        _require_owner(conn, user_id, session_id, thread_id)
        row = conn.execute(
            "SELECT * FROM staged_drafts_v2 WHERE payload_hash = ? AND user_id = ? AND session_id = ? AND thread_id = ?",
            (digest, user_id, session_id, thread_id),
        ).fetchone()
    if not row:
        return None
    return {"to": row["to_addr"], "subject": row["subject"], "body": row["body"],
            "payload_sha256": row["payload_hash"], "status": row["status"]}


def decide_draft(user_id: str, session_id: str, thread_id: str, digest: str, status: str) -> bool:
    """Atomically move this owner's pending draft to approved/rejected. False if already decided."""
    with connect() as conn:
        _require_owner(conn, user_id, session_id, thread_id)
        cur = conn.execute(
            """UPDATE staged_drafts_v2 SET status = ?, decided_at = ?
               WHERE payload_hash = ? AND user_id = ? AND session_id = ? AND thread_id = ?
                 AND status = 'pending'""",
            (status, time.time(), digest, user_id, session_id, thread_id),
        )
        return cur.rowcount == 1

def save_run(run: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run["run_id"], run["user_id"], run["session_id"], run["thread_id"],
                run["status"], json.dumps(run["tools_called"]), run["cost_usd"],
                run["latency_ms"], time.time(),
            ),
        )


def recent_runs(user_id: str | None = None, limit: int = 20) -> list[dict]:
    """Newest runs first, for the CLI `runs` command and the Streamlit history."""
    query = "SELECT * FROM runs {} ORDER BY created_at DESC LIMIT ?"
    with connect() as conn:
        if user_id:
            rows = conn.execute(query.format("WHERE user_id = ?"), (user_id, limit)).fetchall()
        else:
            rows = conn.execute(query.format(""), (limit,)).fetchall()
    return [dict(r) for r in rows]


def memory_snapshot(user_id: str) -> list[dict]:
    """Every stored message this user can see - used by the isolation demo."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT t.thread_id, m.role, m.content FROM messages m
               JOIN threads t ON t.thread_id = m.thread_id
               JOIN sessions s ON s.session_id = t.session_id
               WHERE s.user_id = ? ORDER BY m.id""",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]
