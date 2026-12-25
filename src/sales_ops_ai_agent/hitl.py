"""Payload-bound human approval for send_email.

An approval is never a run-level flag. It is a decision about one exact staged
draft (recipient, subject, body), identified by the SHA-256 of those three
fields. If any field changes, the hash changes and a fresh approval is needed.

Flow:
    1. A normal agent run calls draft_email. The draft is staged in SQLite with
       its payload hash, bound to the user/session/thread that created it.
       send_email is always blocked inside that run.
    2. A human previews the staged draft and confirms its payload hash
       (CLI: `salesops-agent approve <hash> --confirm-hash <hash>`, or the UI button).
    3. `execute_decision` re-hashes the stored payload, checks it against the
       confirmed hash, and only then calls send_email through the same run_tool gate.
"""

from __future__ import annotations

import hashlib
import json


def payload_hash(to: str, subject: str, body: str) -> str:
    """Canonical SHA-256 over the exact fields that would be sent."""
    canonical = json.dumps({"to": to, "subject": subject, "body": body},
                           sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def hash_of(draft: dict) -> str:
    return payload_hash(str(draft.get("to", "")), str(draft.get("subject", "")), str(draft.get("body", "")))
