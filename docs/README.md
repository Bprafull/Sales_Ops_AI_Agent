# docs/

`offline_eval_snapshot.json` is an **offline-router only** sample. It is a verbatim copy of
`reports/evaluation_report.json` produced by actually running:

    uv run evaluate --offline --golden

The offline mode uses a deterministic keyword router, not an LLM. The snapshot shows that the
guardrail, sandbox and HITL controls fire; it says nothing about live answer quality. Golden
pairs appear as `skipped` because they need a live model. Live LLM golden results are not
stored in this repository; reproduce them with `uv run evaluate --golden` and an OpenRouter key.
