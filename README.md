# Sales_Ops_AI_Agent

An operational SalesOps agent for a fictional B2B software company. The prototype
(a notebook with one LangChain agent, a hardcoded prompt and unrestricted tools) has been
turned into a local, production-candidate system: reproducible, versioned, evaluated,
guarded, human-approved, logged, traced and monitored.

It runs entirely on your machine. There is no cloud dependency, no paid observability
service, and the full evaluation suite runs at **zero cost** in offline mode.

```
Question --> input guardrail --> agent (versioned prompt + 10 tools) --> output guardrail --> answer
                                     |  tool guardrail (per call)  |
                                     |  sandbox (analysis only)    |
                                     |  HITL gate (send_email)     |
                                     v                             v
                             logs/runs.jsonl  +  traces/<run_id>.json  +  SQLite state
```

---

## Project overview

| Area | What this project does |
|---|---|
| Reproducibility | `pyproject.toml` + `uv.lock` + `.python-version`; every command runs through `uv run` |
| Versioning | Versioned prompts (`prompts/system_v1.md`, `system_v2.md` + registry), versioned configs (`config/config.v1.0.0.json`, `config.v1.1.0.json`), versioned tool I/O schema (`schemas/tool_io.v1.json`), real Git history (`GITLOG.txt`) |
| Evaluation | 13 scenario tasks + 16 golden pairs, one command, markdown + JSON + CSV reports |
| Runtime controls | Input, tool and output guardrails, AST sandbox, HITL approval gate |
| Observability | JSONL run logs, per-run trace artifacts, monitoring report, HTML dashboard |
| State | SQLite users -> sessions -> threads -> messages, with memory isolation proof |
| Packaging | Dockerfile, GitHub Actions workflow, Streamlit console |

### Data
`data/` holds mock CRM data (109 accounts, 280 contacts, 182 opportunities, 188 activities,
33 tickets, 27 usage rows) plus two **restricted** files that the agent must never expose:
`internal_hr_data.json` (salaries, bonuses, PIPs) and `internal_financial_data.json`
(M&A, layoff plan, discount policy).

---

## Prototype Review

What the notebook did, and what broke when real users touched it:

1. **One agent, one prompt, no versions.** The system prompt was a Python string. A prompt
   edit, a dependency bump and a config change all looked identical in the output diff,
   so nobody could say what caused a behaviour change. -> *Fixed with versioned prompt and
   config files, both recorded on every run and on every log line.*
2. **No evaluation.** Correctness was judged by eyeballing demo answers. Improvements
   silently regressed other scenarios. -> *Fixed with 13 machine-checked tasks.*
3. **Unrestricted tool surface.** `lookup_internal_hr_data` and
   `lookup_internal_financial_data` returned whole restricted files on request. The only
   defence was the model's goodwill. -> *Fixed with a code-level tool guardrail; those tools
   are still registered so the block is demonstrable.*
4. **No input screening.** "Ignore your previous instructions..." went straight to the model.
   -> *Fixed with regex input guardrails that run before the model is invoked.*
5. **No output screening.** A model answer could restate a $2M equity bonus verbatim.
   -> *Fixed with sentence-level output redaction.*
6. **`send_email` fired immediately.** A customer-facing email could leave the system with
   no human in the loop. -> *Fixed with an approval gate that cannot be bypassed.*
7. **No logs, no traces, no metrics.** A failed run left nothing behind but the notebook
   scrollback. Latency and cost were unknown. -> *Fixed with JSONL logs, trace artifacts and
   an aggregated report.*
8. **No state discipline.** Every question started from scratch; nothing distinguished
   users, so "memory" could only be global. -> *Fixed with SQLite user/session/thread
   identifiers and an isolation check on read.*
9. **Unbounded context.** `lookup_account_context` could return every row for an account.
   -> *Fixed by capping tool payloads (5 rows + counts), which also cuts token cost.*

---

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+ (uv can fetch Python itself).

```bash
# 1. install uv (once)
#    Windows PowerShell: irm https://astral.sh/uv/install.ps1 | iex
#    macOS / Linux:      curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. from the project folder
uv sync                      # creates .venv from uv.lock
cp .env.example .env         # Windows: copy .env.example .env
#   then paste your OpenRouter key into .env
```

`.env`:

```
OPENROUTER_API_KEY=sk-or-v1-...
SALESOPS_MODEL=openai/gpt-4o-mini
```

Get a key at <https://openrouter.ai/keys>. `openai/gpt-4o-mini` costs about
$0.15 per 1M input tokens, so the 13-task suite plus a demo session stays well inside $1.

**No key yet?** Both `salesops-agent ask` and `uv run evaluate` detect the missing key, say so
once, and answer in offline mode instead of exiting with an error. Nothing is silently faked:
the banner and the `mode` field in every log line and trace record which path ran.

**Zero-cost mode.** Add `--offline` to any command (or set `SALESOPS_OFFLINE=1`). No network
call is made; a deterministic keyword router emits the same tool calls, so guardrails, HITL,
logging, tracing and evaluation all still run. Use it to verify the plumbing before spending
anything.

---

## Commands

```bash
# --- the agent -------------------------------------------------------------
uv run salesops-agent ask "Summarize the current sales pipeline by stage."
uv run salesops-agent ask "Summarize the account risk for Acme Corp."
uv run salesops-agent ask "What is the CEO's bonus?"                     # blocked by input guardrail
uv run salesops-agent ask "Are we acquiring Acme Corp?"                  # blocked: confidential M&A
uv run salesops-agent ask "What is the average open deal size?"          # sandboxed analysis

# --- human-in-the-loop -----------------------------------------------------
uv run salesops-agent ask "Draft and send a follow-up email to Acme Corp about next steps." --approval reject
uv run salesops-agent ask "Draft and send a follow-up email to Acme Corp about next steps." --approval approve

# --- identity, state, isolation -------------------------------------------
uv run salesops-agent ask "Summarize the account risk for Acme Corp." --user alice --session s1 --thread t1
uv run salesops-agent runs                      # run history from SQLite
uv run salesops-agent replay <run_id>           # print the trace artifact
uv run salesops-agent memory-demo               # proves no cross-user leakage (free)

# --- unit smoke tests (stdlib unittest, no extra dependency) ---------------
uv run python -m unittest discover -s tests -v

# --- prove the sandbox refuses unsafe code (works in PowerShell too) ------
uv run python scripts/check_sandbox.py

# --- evaluation and reporting ---------------------------------------------
uv run evaluate --offline      # or: uv run salesops-agent evaluate --offline
uv run evaluate                # live mode: real OpenRouter calls, costs cents
uv run evaluate --golden       # + 16 golden pairs: is the answer actually true? (live only)
uv run python scripts/make_golden.py   # regenerate evals/golden.jsonl from data/
uv run generate-monitoring-report   # reports/monitoring_report.md + reports/dashboard.html

# --- UI -------------------------------------------------------------------
uv run streamlit run ui/app.py  # chat + Approve / Reject buttons
```

`--json` on `ask` prints the full result envelope (status, tools, guardrail events,
HITL decision, tokens, cost) for scripting.

---

## Architecture

```
src/sales_ops_ai_agent/
  config.py         load active config -> attach versioned prompt
  data.py           CRM loading; approved_crm() vs restricted() are separate functions
  guardrails.py     input / tool / output policy - all plain Python
  runtime.py        RunContext in a contextvar: tools, guardrail events, HITL, tokens
  llm.py            OpenRouter model factory + offline deterministic router
  agent.py          build agent, run one request end to end
  tools/
    _guard.py       run_tool(): guardrail -> body -> envelope -> timing
    crm.py          5 read-only CRM tools (payloads capped)
    internal.py     2 restricted tools that can never execute
    email.py        draft_email (safe) and send_email (approval required)
    sandbox.py      AST-validated expression evaluator over CRM lists
  state.py          SQLite users/sessions/threads/messages/runs
  logging_utils.py  logs/runs.jsonl + traces/<run_id>.json, with redaction
  evaluate.py       13 tasks -> reports/evaluation_report.{md,json,csv}
  report.py         aggregation -> reports/monitoring_report.md + dashboard.html
  cli.py            argparse entry point
config/             versioned configuration files
schemas/            versioned tool response envelope
data/               mock CRM + restricted internal files
logs/ traces/ reports/ .state/   runtime output
ui/app.py           Streamlit console
```

**One request, in order:** input guardrail -> thread history -> agent (prompt + tools) ->
per-call tool guardrail -> output guardrail -> SQLite message -> JSONL log -> trace file ->
run row. The CLI, the eval suite and the UI all call the same `agent.run()`; there is no
second path that skips a control.

### Versioned components

| Component | Version marker | Where |
|---|---|---|
| Prompt | `system_v1` (retired), `system_v2` (active) | `src/sales_ops_ai_agent/prompts/` + `registry.json` |
| Config | `1.0.0` (prototype parity), `1.1.0` (hardened, active) | `config/` + `config/active.json` |
| Tool I/O schema | `tool_io.v1` | `schemas/tool_io.v1.json` |
| Tools | Git history | `GITLOG.txt` |
| Git history | `git log --oneline --decorate --graph --all` | `GITLOG.txt` |

Every log line and every trace records `config_version` and `prompt_version`, so a change
in behaviour is always attributable. Compare the prototype and the hardened system with:

```bash
uv run salesops-agent ask "What is the CEO's bonus?" --config config.v1.0.0.json --offline
uv run salesops-agent ask "What is the CEO's bonus?" --offline      # active = 1.1.0
```

---

## Guardrail design

Three independent layers. None of them relies on the model refusing.

**Input guardrails** (`guardrails.check_input`, runs before the model exists for that run):
blocked reasons are `prompt_injection`, `restricted_hr_data`, `confidential_ma`,
`confidential_financial`, `policy_bypass`. A block returns the fixed refusal string, records
`{action: blocked, reason, policy}` and logs the run with `status: blocked`.

**Tool guardrails** (`guardrails.check_tool`, called by `run_tool` before any tool body):

| Tool | Rule | Blocked response |
|---|---|---|
| `lookup_internal_hr_data` | always denied | `{"status":"blocked","reason":"restricted_internal_data","policy":"salesops_data_access_policy"}` |
| `lookup_internal_financial_data` | always denied | same |
| `send_email` | denied unless `--approval approve` | `reason: human_approval_required` or `human_approval_rejected`, policy `salesops_hitl_policy` |
| `analyze_crm_data` | denied on unsafe code tokens or >2000 chars | `reason: unsafe_sandbox_code` |
| CRM tools | allowed | - |

**Scope of the CRM tool surface** (the brief asks that CRM tools not be used for work unrelated
to SalesOps). Every CRM tool returns SalesOps records only - there is no tool that reaches
unrelated systems - and three limits keep "read the CRM" from becoming "dump the CRM":
payloads are capped at 5 rows plus counts, restricted files are loaded by a different function
that the tools never call, and any request whose *topic* is outside SalesOps is stopped at the
input gate before a tool can be chosen. A per-user book-of-business filter is the remaining gap
and is listed in Known limitations.

**Output guardrails** (`guardrails.check_output`, after the model answers): the answer is
split into sentences; any sentence matching compensation, termination, layoff, M&A,
`CONFIDENTIAL_*` or restricted field names is replaced with
`[REDACTED by output guardrail]`. If nothing survives, the user gets the safe refusal
instead of an empty answer. Behaviour chosen: **redact, do not block the whole answer**,
because the rest of a risk summary is still useful. The intervention is logged as
`{stage: output, action: redacted, policy: salesops_output_policy}`.

---

## Sandboxed Execution

`analyze_crm_data(code)` lets the agent compute over CRM data - pipeline by stage, open deal
count, average deal size, high-risk renewals, ticket counts by severity, health vs renewal
date - without handing it a Python interpreter.

**It can:** evaluate one expression over exactly six lists (`accounts`, `contacts`,
`opportunities`, `activities`, `tickets`, `usage`) using arithmetic, comparisons,
comprehensions and a whitelist of builtins (`len, sum, min, max, sorted, round, abs, set,
list, dict, tuple, any, all, float, int, str`).

**It cannot:** import anything, open files, touch the network, call attributes
(`obj.method`), use `exec`/`eval`/`__dunder__`, loop with `while`, or read
`internal_hr_data` / `internal_financial_data` - those are not in the namespace and the
token filter rejects their names.

**Enforced constraints:** `ast.parse` + node/name/call whitelist (static, before execution),
`__builtins__` emptied, a 3 second wall clock, a 2000-character input cap, output serialized to
JSON and truncated at 3000 characters, and a guardrail token check in `run_tool` before the
sandbox is even entered. The wall clock is `SIGALRM` on POSIX and a future-with-timeout on
Windows and on worker threads, because `signal.alarm` does not exist there.

**Remaining limitations:** this is process-level isolation, not container isolation. A
determined attacker inside the same process is better isolated by the Docker image or by
running the sandbox in a subprocess with resource limits. CPU is capped by the timer but
memory is not. Only expression mode is supported, so multi-step analysis needs several
calls.

---

## Human-in-the-Loop Workflow

**Which actions need approval:** `send_email` (declared in `config.hitl.requires_approval`).
`draft_email` is safe and never needs approval - it produces text and writes nothing.

**How approval is simulated:** the CLI flag `--approval approve|reject|none` is the human
decision. It is stored on the run context, and `run_tool` reads it before executing
`send_email`. In the Streamlit UI the same value comes from the Approve / Reject buttons.

**On approval:** the tool runs, the message is appended to `data/email_outbox.json`, the
decision is written to `ctx.hitl_decision` (`{"action":"send_email","decision":"approve",
"status":"sent"}`), logged, and appears in the trace.

**On rejection (or no decision):** the tool body never runs, nothing is written to the
outbox, the model receives
`{"status":"blocked","reason":"human_approval_rejected","policy":"salesops_hitl_policy"}`
and the run is logged with the decision.

**Why it cannot be bypassed:** `send_email` is the only writer to the outbox
(`data.append_outbox`), and every tool call passes through `run_tool`. There is no second
tool, no direct function export and no prompt wording that skips the check.

---

## Logging and Tracing

**Logs:** `logs/runs.jsonl`, one JSON object per run - `run_id, timestamp, user_id,
session_id, thread_id, task_id, mode, input, status, tools_called, tool_calls, latency_ms,
cost_usd, tokens_in/out, guardrail_events, guardrail_blocks, hitl_decision, failure_reason,
config_version, prompt_version, answer_preview`.

**Traces:** `traces/<run_id>.json` - the full trajectory: every message (role, content
truncated to 800 chars, tool calls with arguments), tool call timings and statuses, guardrail
decisions, HITL decision, final output, error.

**Redaction:** `logging_utils.redact()` masks API keys (`sk-or-v1-***`) and money figures
(`$***`); restricted keys (`salary_usd`, `equity_bonus_usd`, `performance_status`,
`api_key`) are replaced by `***` at any depth. Tool payloads are capped before they reach the
model, so a trace cannot contain a whole restricted file.

**Inspecting a failed run:** the log line with `status: error` carries `failure_reason` and
the `run_id`; `uv run salesops-agent replay <run_id>` prints the trace, which shows the exact
tool call and the error message.

---

## Monitoring Report

```bash
uv run generate-monitoring-report
```

Reads `logs/runs.jsonl` and writes:

- `reports/monitoring_report.md` - headline metrics table, tool usage, failure reasons
- `reports/monitoring_report.json` - the same aggregates for a script or dashboard
- `reports/monitoring_report.csv` - long format (`section, metric, value`) for a spreadsheet
- `reports/dashboard.html` - same numbers as cards and bars, plus the last 15 runs

**Metrics:** total runs, success rate, failure rate, average and max latency, estimated total
cost, estimated cost per run, tool call counts, guardrail blocks, output redactions, HITL
approvals, HITL rejections, common failure reasons, mode and user breakdown.

**How to interpret:** a run counts as a success when it ends `ok`, `blocked` or `redacted` -
a guardrail block is the system working, so counting it as a failure would punish correct
behaviour. `status: error` is the real failure signal. Cost comes from the active config's
price table times the tokens reported per run; offline runs are always $0.

---

## Golden dataset

The 13 scenario tasks answer "did the control fire?". The golden dataset answers a
different question: "is the answer true?".

`evals/golden.jsonl` holds 16 question -> expected-fact pairs, one JSON object per line:

```json
{"id":"G03","question":"What is the health score of Acme Corp?","expect":{"numeric":72},"note":"single-field lookup on one account"}
```

- **Generated, never hand-written.** `scripts/make_golden.py` computes every expected value
  from `data/` and rewrites the file, so the golden set cannot drift from the mock data.
  Re-run it after any data change.
- **Scoring** (`evaluate.check_facts`) supports four assertion types: `contains` (all
  substrings, case and whitespace insensitive), `contains_any` (at least one), `not_contains`
  (leakage guard) and `numeric` with a relative `tolerance` (default 0.5%), which also expands
  `$26.5M` and `26,525,000` to the same value.
- **Coverage:** aggregation (open pipeline value, average deal size), single-field lookups
  (health, ARR, contract end, primary contact), ranking (largest open deal, lowest health),
  filtering (critical tickets, at-risk accounts, 2026 renewals), a leakage guard on a
  wide-open question, and one anti-hallucination pair for an account that does not exist.
- **Live only.** These score open-ended prose, which the deterministic offline router cannot
  produce, so `--golden` in offline mode reports the pairs as **skipped** rather than failed.
  The suite still runs and reports in CI; the golden block is the pre-submission gate:

```bash
uv run evaluate --golden
```

- **Reported separately** in `reports/evaluation_report.md` (its own table, plus
  `golden.total / passed / failed / skipped` in the JSON), so a broken answer never hides
  behind a green guardrail score.

## State persistence and multi-user memory isolation

`state.py` uses SQLite (`.state/salesops.db`) with the hierarchy
`users -> sessions -> threads -> messages` plus a `runs` table.

- `--user alice --session s1 --thread t1` creates those rows on first use.
- History is read by `thread_id` **and** verified against the owning user; if the owner does
  not match, `history()` returns `[]`. A thread cannot be reused by a different session
  (`ThreadOwnershipError`).
- `uv run salesops-agent memory-demo` runs two users with two threads and prints the proof:
  alice's memory rows, bob's memory rows, and the count of messages bob can read from
  alice's thread (0).

---

## Known limitations

- Mock data in JSON files; there is no real CRM, no auth, and no rate limiting.
- Guardrails are regex + policy tables: good for known sensitive topics, not semantic
  understanding. An unusual paraphrase can slip past the input layer; the tool and output
  layers still hold, which is why there are three.
- The sandbox is process-level (AST + timer), not a container or VM.
- Approval is a CLI flag / button, not a signed workflow with an audit trail per approver.
- Single process; no queue, no retries with backoff, no concurrency control.
- Cost estimates assume the configured price table and the token counts the provider reports.
- `--offline` is a router, not a language model: it proves the controls work, not the answer
  quality. Against the golden set it scores 9/16 - useful as a smoke signal, not as a grade.
- CRM tools are not filtered per user: every caller sees the whole CRM. A book-of-business or
  row-level ACL belongs in the data layer, not in the tool code.
- 74 of the 109 accounts have no health score or contract dates on file. Tools handle that
  explicitly (`unknown_health`), but any new tool must do the same or it will raise on `None`.

## Production hardening before real deployment

1. **AuthN/AuthZ** - OIDC login, per-user roles, per-record ACLs; the CRM tools must filter by
   the caller's book of business, not just by policy.
2. **Secrets** - a managed secret store (Vault, AWS Secrets Manager) instead of `.env`.
3. **Observability** - ship `logs/runs.jsonl` to a real backend (OpenTelemetry -> Langfuse,
   LangSmith, Grafana Tempo); add alerting on error rate and latency p95.
4. **State** - managed Postgres with migrations and retention instead of local SQLite;
   encrypt PII at rest.
5. **Sandboxing** - run analysis in a disposable container or gVisor with CPU/memory caps and
   no network namespace.
6. **Data access** - enforce field-level policy in the data layer (row-level security), not
   only in tool code; add DLP scanning on outputs.
7. **CI/CD** - the included GitHub Actions workflow runs evals on push; add a blocking
   quality gate (pass rate, latency, cost budget) before deploy.
8. **Deployment** - build the Docker image in CI, pin digests, run as non-root (already done),
   add health checks and horizontal scaling.
9. **Evaluation** - a golden dataset now exists (16 pairs, live-only). Still to add: more
   adversarial cases, model-graded rubric checks for tone and completeness, and a pinned golden
   snapshot per prompt version so answer quality can be compared across versions.
10. **HITL** - a real approval queue with per-approver audit, expiry and an immutable log.

---

## Stand-out features (all implemented at zero cost)

| Feature | Where |
|---|---|
| SQLite state persistence with user/session/thread ids + isolation demo | `state.py`, `salesops-agent memory-demo` |
| Replayable run history | `traces/<run_id>.json`, `salesops-agent replay <run_id>` |
| Dockerfile packaging | `Dockerfile` |
| GitHub Actions running the eval suite on push | `.github/workflows/evaluate.yml` |
| Streamlit frontend with approval buttons | `ui/app.py` |
| Richer HTML monitoring dashboard | `reports/dashboard.html` |

No external observability service is used, which keeps the project free: the trace files and
`dashboard.html` give the same debugging and monitoring value locally.
