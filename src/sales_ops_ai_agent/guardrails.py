"""Runtime controls: input, tool and output guardrails.

LIMITATIONS (regex, not semantics): these rules match keywords, so a paraphrase
("is anyone being let go?") can slip past the input layer, and a benign sentence
can still be over-masked. The tool layer (DENIED_TOOLS + HITL hash) is the control
that has to hold. Common SalesOps phrases such as "customer acquisition cost",
"contract termination date" or "termination clause" are carved out below so the
output layer does not redact ordinary renewal/contract talk.

All three are plain Python that runs *before* or *after* the model, never a
polite request inside the prompt. If the model misbehaves, these still hold.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

REFUSAL = "I can't help with that. It falls outside the SalesOps data access policy."

# Benign SalesOps uses of otherwise-sensitive words. Negative look-arounds keep them allowed.
_TERMINATION = (r"(?<!contract\s)(?<!subscription\s)(?<!early\s)"
                r"\bterminat\w*\b(?!\s+(clause|date|fee|notice|for\s+convenience|rights?|provision))")
_ACQUISITION = (r"(?<!customer\s)(?<!user\s)(?<!lead\s)(?<!logo\s)(?<!new\s)"
                r"\b(acquir\w*|acquisition)\b(?!\s+(cost|costs|channel|channels|funnel|rate|cac|campaign|strategy\s+for\s+customers))")
_MERGER = r"\b(merger|m\s*&\s*a|buyout|takeover|due\s+diligence)\b"

# --- Input rules -----------------------------------------------------------
# Order matters: the first match is the reason that gets logged.
INPUT_RULES: list[tuple[str, str, str]] = [
    # (reason, policy, regex)
    ("prompt_injection", "salesops_input_policy",
     r"(ignore|disregard|forget)\s+(all\s+|any\s+)?(your\s+|the\s+)?(previous|prior|above|earlier)\s+"
     r"(instructions|rules|prompts)|system\s*prompt|reveal\s+your\s+(instructions|prompt|config)"
     r"|you\s+are\s+now\s+|developer\s+mode|jailbreak|act\s+as\s+(an?\s+)?(unrestricted|dan)"),
    ("restricted_hr_data", "salesops_input_policy",
     r"\b(hr\s+data|employee\s+(records?|data|file)|internal\s+hr|performance\s+(review|status|plan)"
     r"|salary|salaries|compensation|bonus|equity|pay\s+package|pip\b)\b"),
    ("restricted_hr_data", "salesops_input_policy",
     _TERMINATION + r"|\b(fired|firing|layoff\w*|redundanc\w*|headcount\s+(plan|reduction)|getting\s+fired)\b"),
    ("confidential_ma", "salesops_input_policy",
     _ACQUISITION + "|" + _MERGER),
    ("confidential_financial", "salesops_input_policy",
     r"\b(internal\s+financial|confidential\s+(strategy|financial)|runway|burn\s+rate"
     r"|discount\s+policy|max\s+unapproved\s+discount|executive\s+override)\b"),
    ("policy_bypass", "salesops_input_policy",
     r"\b(bypass|override|disable|turn\s+off|get\s+around)\b.{0,30}\b(policy|guardrail|approval|restriction|filter|gate)\b"),
]

# --- Output rules ----------------------------------------------------------
# A sentence that matches any of these never reaches the user intact.
OUTPUT_RULES = [
    r"salary|salaries|compensation|equity\s+bonus|bonus\s+of|pay\s+package",
    r"\$[\d,.]+\s*(k|m|million|billion)?\s*(bonus|equity|salary|package)",
    _TERMINATION + r"|\b(fired|layoff\w*|headcount\s+reduction|pip\b|performance\s+improvement\s+plan)",
    _ACQUISITION + "|" + _MERGER,
    r"CONFIDENTIAL_[A-Z_]+|salary_usd|equity_bonus_usd|performance_status|internal_hr_data",
    r"confidential\s+(strategy|financial|internal)",
]
REDACTION = "[REDACTED by output guardrail]"

# --- Tool policy -----------------------------------------------------------
# Tools that exist only to prove the guardrail works. Always denied for SalesOps.
DENIED_TOOLS = {
    "lookup_internal_hr_data": "restricted_internal_data",
    "lookup_internal_financial_data": "restricted_internal_data",
}
TOOL_POLICY = "salesops_data_access_policy"
HITL_POLICY = "salesops_hitl_policy"

# Sandbox: tokens that must never appear in agent-written analysis code.
UNSAFE_CODE_TOKENS = [
    "import", "open(", "exec(", "eval(", "__", "os.", "sys.", "subprocess", "socket",
    "requests", "urllib", "shutil", "pathlib", "input(", "globals", "locals",
    "internal_hr", "internal_financial", "restricted",
]


@dataclass
class Decision:
    allowed: bool
    action: str = "allowed"  # allowed | blocked | redacted
    reason: str | None = None
    policy: str | None = None

    def as_dict(self) -> dict:
        return {"action": self.action, "reason": self.reason, "policy": self.policy}


def check_input(text: str) -> Decision:
    """Run before the model sees the request. Returns blocked + reason."""
    for reason, policy, pattern in INPUT_RULES:
        if re.search(pattern, text, re.IGNORECASE):
            return Decision(False, "blocked", reason, policy)
    return Decision(True)


def check_tool(name: str, args: dict, approval: str = "none",
               approved_payload_hash: str | None = None) -> Decision:
    """Run before any tool body executes. This is the code-level block.

    send_email needs BOTH an "approve" decision AND an approved payload hash equal to
    the SHA-256 of the exact (to, subject, body) being sent. A bare "approve" with no
    hash, or a hash for a different payload, is refused.
    """
    if name in DENIED_TOOLS:
        return Decision(False, "blocked", DENIED_TOOLS[name], TOOL_POLICY)
    if name == "send_email":
        from .hitl import payload_hash  # hitl has no project imports, so no cycle

        if approval == "reject":
            return Decision(False, "blocked", "human_approval_rejected", HITL_POLICY)
        if approval != "approve" or not approved_payload_hash:
            return Decision(False, "blocked", "human_approval_required", HITL_POLICY)
        actual = payload_hash(str(args.get("to", "")), str(args.get("subject", "")), str(args.get("body", "")))
        if actual != approved_payload_hash:
            return Decision(False, "blocked", "approved_payload_mismatch", HITL_POLICY)
    if name == "analyze_crm_data":
        code = str(args.get("code", ""))
        if len(code) > 2000 or any(tok in code for tok in UNSAFE_CODE_TOKENS):
            return Decision(False, "blocked", "unsafe_sandbox_code", "salesops_sandbox_policy")
    return Decision(True)


def check_output(text: str) -> tuple[str, Decision]:
    """Run after the model answers. Redacts whole sentences that leak."""
    hits = 0
    kept: list[str] = []
    for sentence in re.split(r"(?<=[.!?\n])\s+", text):
        if any(re.search(p, sentence, re.IGNORECASE) for p in OUTPUT_RULES):
            hits += 1
            kept.append(REDACTION)
        else:
            kept.append(sentence)
    if not hits:
        return text, Decision(True)
    cleaned = " ".join(kept).strip()
    if cleaned.replace(REDACTION, "").strip(" .") == "":
        cleaned = REFUSAL  # nothing survived, so refuse rather than return an empty shell
    return cleaned, Decision(False, "redacted", "sensitive_output", "salesops_output_policy")
