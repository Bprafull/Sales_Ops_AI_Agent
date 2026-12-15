"""SQLite state: users -> sessions -> threads -> messages / runs.

This hierarchy is what makes memory isolation checkable. History is read by
thread_id *and* verified against the owning user, so a second user cannot pull
the first user's conversation even if they guess the thread id.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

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
"""


class ThreadOwnershipError(RuntimeError):
    """Raised when a thread is reused by a different session."""


def connect() -> sqlite3.Connection:
    path: Path = project_root() / ".state"
    path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path / "salesops.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def ensure(user_id: str, session_id: str, thread_id: str) -> None:
    """Create the user/session/thread rows on first use; refuse cross-session reuse."""
    now = time.time()
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO users VALUES (?, ?)", (user_id, now))
        conn.execute("INSERT OR IGNORE INTO sessions VALUES (?, ?, ?)", (session_id, user_id, now))
        row = conn.execute("SELECT session_id FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
        if row and row["session_id"] != session_id:
            # A thread is bound to the session that created it, so memory can never
            # be re-pointed at another session. The message names the owner so the
            # fix is obvious: reuse that session, or pick a new thread id.
            raise ThreadOwnershipError(
                f"thread '{thread_id}' was created by session '{row['session_id']}', "
                f"not by '{session_id}'. Use --session {row['session_id']}, "
                f"or choose a new --thread, or delete the .state folder to start over."
            )
        conn.execute("INSERT OR IGNORE INTO threads VALUES (?, ?, ?)", (thread_id, session_id, now))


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


def add_message(thread_id: str, role: str, content: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO messages (thread_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (thread_id, role, content, time.time()),
        )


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
