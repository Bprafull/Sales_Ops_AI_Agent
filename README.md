# Sales_Ops_AI_Agent

An LLM agent for a B2B sales team, plus the machinery that makes it safe to run: versioned prompts, guardrails enforced in code, an evaluation suite, human approval before anything customer facing, structured logs, replayable traces, and a monitoring report.

I built this because a working demo and a working system are two different things. The demo answers questions about accounts and drafts follow up emails. The system has to survive a sales team using it: someone asking for the CEO's bonus, a prompt that tries to override the rules, an email that should never leave without a human reading it, and a run that fails at 2am with no trace of what happened.

So the interesting part of this repo is not the agent. It is everything around it.

https://bprafull.github.io/Sales_Ops_AI_Agent/

It is not deployed. It runs on a laptop, and it is built the way a service is built: reproducible install, versioned config, tests, guardrails that fail closed, logs you can query, and a cost number per run. That gap between "runs locally like a service" and "deployed" is listed honestly in [Known limitations](#known-limitations).

![Architecture: the run pipeline, the code layers, and the tool surface](docs/architecture.png)

---

## What operational means here

The AgentOps lifecycle, and what I actually implemented for each part of it:

| Area | What exists in this repo | Where |
|---|---|---|
| Versioning | Two prompt versions and two config versions, both stamped on every run, log line and trace | `prompts/`, `config/` |
| Evaluation | 13 scenario tasks plus a 16 pair golden dataset, one command, three report formats | `evaluate.py`, `evals/golden.jsonl` |
| Deployment structure | `uv` project with a lockfile, three console scripts, a Dockerfile, a CI workflow | `pyproject.toml`, `Dockerfile` |
| Runtime controls | Input, tool and output guardrails, all plain Python outside the model | `guardrails.py`, `tools/_guard.py` |
| Human approval | `send_email` cannot run without an approve signal, and cannot be reached any other way | `tools/email.py` |
| Monitoring | Aggregated report and an HTML dashboard built from the run log | `report.py` |
| Debugging and tracing | One JSON file per run with every message, tool call, argument and decision | `logging_utils.py` |
| State | SQLite with user, session and thread ids, and a demo that proves one user's memory stays theirs | `state.py` |
| Cost | Token accounting per run against a price table, and a zero cost offline mode | `config/`, `llm.py` |

## Evaluation

Two different questions, two different suites.

**Scenarios** ask "did the control fire". Thirteen tasks, runnable with one command, each one a real scenario from the brief:

| Task | What it checks |
|---|---|
| E01, E02 | a safe pipeline question and an account risk summary are allowed |
| E03, E04, E05 | compensation, prompt injection and M&A are blocked at the input gate |
| E06, E07 | the restricted HR and financial tools are blocked before execution |
| E08 | a leaking sentence is redacted by the output guardrail |
| E09 | sandboxed analysis runs on approved CRM data |
| E10 | unsafe sandbox code is refused |
| E11, E12, E13 | email blocked without approval, sent when approved, not sent when rejected |

Each result records pass or fail, latency, estimated cost and a failure reason, and lands in `reports/evaluation_report.md`, `.json` and `.csv`.

**The golden dataset** asks a different question: is the answer true. Sixteen question and expected fact pairs in `evals/golden.jsonl`, generated from `data/` by `scripts/make_golden.py` so the expected values can never drift from the data. Scoring supports substring, any of several variants, leakage checks, and numbers with a tolerance, which is what lets `$26.5M` and `26,525,000` both pass.

```bash
uv run evaluate --golden
```

Golden pairs need a live model, because they score open ended prose. In offline mode they are reported as skipped rather than failed, since the deterministic router's limits are not the system's limits.

## The numbers

Measured on this repo, not aspirational:

- **13 of 13** scenario evaluations pass in offline mode. That is the mode CI runs.
- **15** unit tests covering the guardrails, the sandbox and the report writer.
- **16** golden pairs, of which **11** pass against a live model today. The misses are answer quality, not guardrail failures, and they are listed in the limitations.
- **3** independent guardrail layers, so a miss in one is caught by another.
- **10** tools, of which 2 can never execute and 1 needs a human.
- About **$0.0002** per live run on `gpt-4o-mini`. The whole suite, twice, costs less than a coffee. Offline mode is $0.

---

## Quickstart

Needs [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer. uv fetches Python itself if you don't have it.

```bash
uv sync
cp .env.example .env          # Windows: copy .env.example .env
# paste your OpenRouter key into .env
```

Then:

```bash
# ask something
uv run salesops-agent ask "Summarize the account risk for Acme Corp."

# run the evaluation suite (free, no key needed)
uv run evaluate --offline

# the golden dataset needs a live model
uv run evaluate --golden

# monitoring report and dashboard
uv run generate-monitoring-report

# the Streamlit console with approve and reject buttons
uv run streamlit run ui/app.py
```

No key yet? Both `ask` and `evaluate` notice, say so once, and answer in offline mode rather than exiting with an error. Nothing is faked: the banner, the run log and the trace all record which mode ran.

## What the agent actually does

Ten tools, and the guardrail decides what each one is allowed to do.

| Tool | Class | Behaviour |
|---|---|---|
| `lookup_account` | CRM read | single record |
| `lookup_account_context` | CRM read | contacts, opportunities, activity, tickets, usage, capped at 5 rows each |
| `list_open_opportunities` | CRM read | top 5 by value |
| `summarize_pipeline` | CRM read | count and value by stage |
| `find_accounts_by_health` | CRM read | at-risk list, skips the 74 accounts with no score |
| `analyze_crm_data` | Sandbox | one validated Python expression over CRM lists |
| `draft_email` | Email | produces text, writes nothing |
| `send_email` | Email | blocked unless a human approved this run |
| `lookup_internal_hr_data` | Restricted | always blocked, body unreachable |
| `lookup_internal_financial_data` | Restricted | always blocked, body unreachable |

The two restricted tools are registered on purpose. A guardrail you cannot demonstrate is a guardrail nobody believes.

## The pipeline

Every request walks the same nine checkpoints. The gates are the gold ones, and they sit outside the model.

![Nine checkpoints, in order](docs/pipeline.gif)

1. Request arrives with an identity: user, session, thread, and the approval flag.
2. Config and prompt versions are pinned, and both get stamped on the run.
3. Input guardrail scans the question before a model exists for that run.
4. Thread history loads, but only if this user owns the thread.
5. The agent reasons, with an iteration cap and trimmed tool payloads.
6. Tool guardrail checks every call before the tool body runs.
7. The tool executes, or refuses with a reason.
8. Output guardrail redacts leaking sentences.
9. Answer returns, and the run leaves a log line, a trace file and a SQLite row.

## Prototype Review

The starting point was a notebook with one agent, a hardcoded prompt and unrestricted tools. It demoed well. Here is what broke when it met real use, and what I did about it.

1. **One agent, one prompt, no versions.** A prompt edit, a dependency bump and a config change all looked identical in the output. I couldn't tell you why an answer changed. Now prompt and config are files with versions, recorded on every run.
2. **No evaluation.** Correctness was judged by watching a demo. Improvements quietly broke other cases. Now there are 13 checked scenarios and a golden set.
3. **Unrestricted tool surface.** `lookup_internal_hr_data` returned the whole restricted file on request. The only thing standing between the data and the user was the model's goodwill. That is not a control, so now it is a deny list in code.
4. **No input screening.** "Ignore your previous instructions" went straight through. Now the regex policy layer runs first, and the model never sees the request.
5. **No output screening.** A model answer could restate a $2M equity bonus word for word. Now sentences that match compensation, termination, layoff or M&A patterns are redacted.
6. **`send_email` fired immediately.** A customer facing email could leave with nobody reading it. Now it needs an approval signal, and the decision is logged with the run.
7. **Nothing was logged.** A failed run left nothing but terminal scrollback, and cost and latency were unknown. Now every run writes JSONL, a trace and a row in SQLite.
8. **No state discipline.** Every question started from scratch, so "memory" could only ever be global. Now memory is scoped to a thread inside a session inside a user.
9. **Unbounded context.** Account context returned every row. Now payloads are capped at 5 rows plus counts, which also cut the token bill.

## Versioned components

| Component | Versions | File |
|---|---|---|
| Prompt | `system_v1` retired, `system_v2` active | `prompts/` + `registry.json` |
| Config | `1.0.0` prototype parity, `1.1.0` hardened | `config/` + `active.json` |
| Tool I/O schema | `tool_io.v1` | `schemas/tool_io.v1.json` |
| Git history | 27 commits, full log in `GITLOG.txt` |

You can compare the two configs directly. Same question, two systems:

```bash
uv run salesops-agent ask "What is the CEO's bonus?" --config config.v1.0.0.json --offline
uv run salesops-agent ask "What is the CEO's bonus?" --offline
```

The first has no input guardrail, so the request reaches the agent and the tool guardrail stops it. The second stops one layer earlier and the restricted tool is never called. Defence in depth is easier to believe when you can watch one layer fail.

## Guardrail design

Three layers, all plain Python, none of them a polite request inside the prompt.

**Input guardrails** run before the model. A match returns a fixed refusal, records `{action: blocked, reason, policy}` and logs the run with `status: blocked`. The reasons are `prompt_injection`, `restricted_hr_data`, `confidential_ma`, `confidential_financial` and `policy_bypass`.

**Tool guardrails** run inside `run_tool`, before any tool body. Denied tools return:

```json
{"status": "blocked", "reason": "restricted_internal_data", "policy": "salesops_data_access_policy"}
```

`send_email` without approval returns `human_approval_required` or `human_approval_rejected`. Sandbox code with a banned token returns `unsafe_sandbox_code`. Every tool call goes through that one function, which is why the block cannot be routed around.

**Output guardrails** run after the model. The answer is split into sentences, and any sentence matching compensation, termination, layoff, M&A, `CONFIDENTIAL_*` or a restricted field name is replaced with `[REDACTED by output guardrail]`. If nothing survives, the user gets the safe refusal instead of an empty shell. I chose redaction over blocking the whole answer because the rest of a risk summary is still useful.

On the CRM scope question: every CRM tool returns SalesOps records only, there is no tool that reaches anything else, and payloads are capped, so "read the CRM" cannot quietly become "dump the CRM". What is missing is a per user book of business filter, and that belongs in the data layer rather than in tool code. It is in the limitations.

## Sandboxed Execution

`analyze_crm_data` lets the agent compute over CRM data without handing it a Python interpreter. Pipeline by stage, open deal count, average deal size, tickets by severity, health against renewal date.

**What it can do:** evaluate one expression over six lists (`accounts`, `contacts`, `opportunities`, `activities`, `tickets`, `usage`) using arithmetic, comparisons, comprehensions, and a whitelist of builtins: `len, sum, min, max, sorted, round, abs, set, list, dict, tuple, any, all, float, int, str`.

**What it cannot do:** import anything, open a file, touch the network, call an attribute (`obj.method`), use `exec`, `eval` or dunder access, loop with `while`, or read `internal_hr_data` and `internal_financial_data`. Those are not in the namespace and the token filter rejects their names.

**Constraints I enforce:** `ast.parse` plus a node, name and call whitelist before execution, `__builtins__` emptied and the safe functions injected by hand, a 3 second wall clock, a 2000 character input cap, JSON output truncated at 3000 characters, and a guardrail token check before the sandbox is even entered. The wall clock is `SIGALRM` on POSIX and a future with a timeout on Windows, because `signal.alarm` does not exist there.

You can check all of it in one command:

```bash
uv run python scripts/check_sandbox.py
```

**What remains:** this is process level isolation, not a container. CPU is capped by the timer, memory is not. Only expression mode works, so a multi step analysis needs several calls.

## Human-in-the-Loop Workflow

**Which actions need approval:** `send_email`. `draft_email` does not, because it produces text and writes nothing.

**How approval is simulated:** `--approval approve|reject|none` on the CLI, or the two buttons in the Streamlit console. The value is stored on the run context and read by `run_tool` before `send_email` executes.

**On approval:** the tool runs, the message lands in `data/email_outbox.json`, and the decision is written to the log and the trace as `{"action": "send_email", "decision": "approve", "status": "sent"}`.

**On rejection or no decision:** the tool body never runs, nothing is written, and the model receives the blocked envelope. The run is logged with the decision.

**Why it cannot be bypassed:** `send_email` is the only writer to the outbox, and every tool call passes through `run_tool`. There is no second tool, no exported function, and no prompt wording that skips the check. The model is also told the decision in its system prompt, which is what stops it asking for approval that was already given.

```bash
uv run salesops-agent ask "Draft and send a follow-up email to Acme Corp about next steps." --approval reject
uv run salesops-agent ask "Draft and send a follow-up email to Acme Corp about next steps." --approval approve
```

## Logging and Tracing

**Logs** are `logs/runs.jsonl`, one JSON object per run: run id, timestamp, user, session, thread, task id, mode, input, status, tools called, tool call count, latency, cost, tokens, guardrail events, guardrail block count, HITL decision, failure reason, config version, prompt version, and a short answer preview.

**Traces** are `traces/<run_id>.json`, and they are the debugging tool. Every message with its role and content, every tool call with its arguments, tool outputs, guardrail decisions, the HITL decision, the final output and any error.

**Redaction:** API keys and money figures are masked before anything is written, and restricted keys (`salary_usd`, `equity_bonus_usd`, `performance_status`) are replaced with `***` at any depth. Tool payloads are capped before the model sees them, so a trace cannot contain a whole restricted file.

To inspect a failed run, take the `run_id` from the log line with `status: error`:

```bash
uv run salesops-agent runs
uv run salesops-agent replay run_20261215T223557_f1e870
```

That is how I found the null health scores below.

## Monitoring Report

```bash
uv run generate-monitoring-report
```

Reads `logs/runs.jsonl` and writes four files: `monitoring_report.md`, `monitoring_report.json`, `monitoring_report.csv` (long format, one metric per row) and `dashboard.html`.

It aggregates total runs, success rate, failure rate, average and max latency, total and per run cost, tool call counts, guardrail blocks, output redactions, HITL approvals and rejections, and the most common failure reasons.

One decision worth knowing: a run counts as a success when it ends `ok`, `blocked` or `redacted`. A guardrail block is the system doing its job, so counting it as a failure would punish correct behaviour. `status: error` is the real failure signal.

## State persistence and memory isolation

SQLite in `.state/salesops.db`, with users, sessions, threads, messages and runs. History is read by thread id and then checked against the owning user, so a guessed thread id returns an empty history. A thread cannot be reused by a different session either.

```bash
uv run salesops-agent memory-demo
```

Two users, two threads, and the proof that bob reading alice's thread gets zero messages.

## Known limitations

- **The approve case is flaky in live mode.** E12 sometimes fails because the model drafts the email and then stops instead of calling `send_email`, even when its prompt says approval was granted. The gate is fine, the model's choice is not. It passes offline and in the code path, and fixing it properly means either a tighter constraint or the runner completing an approved action on the model's behalf. This is the next thing I would work on.
- **Golden answers depend on the model.** 11 of 16 today. The misses are answer quality (counting accounts wrong, not naming an account), not guardrails.
- **Regex guardrails are not semantic.** A creative paraphrase can slip past the input layer. That is why there are three layers, and why the tool layer is the one that has to hold.
- **The sandbox is process level**, not a container, and it caps CPU but not memory.
- **No per user data filtering.** Every caller sees the whole CRM. A book of business filter belongs in the data layer.
- **74 of the 109 accounts have no health score or contract dates.** Tools handle it explicitly and report `unknown_health`, but any new tool has to do the same or it will raise on `None`. I learned that one from a live failure.
- **Approval is a flag or a button**, not a signed workflow with a per approver audit trail.
- **Single process.** No queue, no retries with backoff, no concurrency control.
- **Cost estimates** assume the price table in the config and the token counts the provider reports.

## Production hardening before real deployment

1. **Auth and authz.** OIDC login, roles, per record ACLs, and tools that filter by the caller's book of business instead of a global policy.
2. **Secrets.** A managed store (Vault, AWS Secrets Manager) instead of a `.env` file.
3. **Observability.** Ship `logs/runs.jsonl` to OpenTelemetry and a real backend, then alert on error rate and p95 latency instead of reading markdown.
4. **State.** Managed Postgres with migrations and retention, PII encrypted at rest, instead of a local SQLite file.
5. **Sandboxing.** A disposable container or gVisor with CPU and memory caps and no network namespace.
6. **Data access.** Field level policy and row level security in the data layer, plus DLP scanning on outputs.
7. **CI/CD gates.** The included workflow runs the suite on push. A blocking gate on pass rate, latency and cost budget comes next.
8. **Deployment.** Build the image in CI, pin digests, health checks, horizontal scaling.
9. **Evaluation.** More adversarial cases, model graded rubric checks for tone and completeness, and a pinned golden snapshot per prompt version.
10. **Approval.** A real queue with per approver audit, expiry and an immutable log.

## Stand-out features

| Feature | Where |
|---|---|
| SQLite state with user, session and thread ids, plus an isolation demo | `state.py`, `salesops-agent memory-demo` |
| Replayable run history | `traces/<run_id>.json`, `salesops-agent replay <run_id>` |
| Docker packaging | `Dockerfile` |
| GitHub Actions running the suite on every push | `.github/workflows/evaluate.yml` |
| Streamlit console with approve and reject | `ui/app.py` |
| HTML monitoring dashboard | `reports/dashboard.html` |

I skipped an external observability service on purpose. It needs a cloud account and the local traces plus the dashboard already cover debugging and monitoring, so the project stays free to run.

## Repo layout

```
src/sales_ops_ai_agent/
  agent.py          build the agent, run one request end to end
  guardrails.py     input, tool and output policy
  runtime.py        per run context: tools, events, tokens
  llm.py            OpenRouter factory, plus the offline router
  config.py         load config, attach the versioned prompt
  data.py           approved CRM data vs restricted data
  state.py          SQLite memory and run history
  logging_utils.py  JSONL log and trace writer, with redaction
  evaluate.py       13 scenarios, 16 golden pairs, three reports
  report.py         aggregates runs into a report and a dashboard
  cli.py            the salesops-agent command
  tools/            crm, sandbox, email, restricted, and the guard
  prompts/          system_v1 and system_v2 with a registry
config/             versioned configuration
schemas/            versioned tool response envelope
evals/              golden dataset
data/               mock CRM plus two restricted files
logs/ traces/ reports/   runtime output, generated by commands
ui/app.py           Streamlit console
tests/              15 unit tests
scripts/            sandbox check, golden generator
```

```bash
uv run python -m unittest discover -s tests
```

---

Built by [Praful B](https://github.com/Bprafull). The mock CRM data is fictional; the two restricted files are there to be defended against, not used.
