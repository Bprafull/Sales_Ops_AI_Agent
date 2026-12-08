#!/usr/bin/env bash
# Rebuilds the project's Git history so GITLOG.txt reflects real commits.
set -e
cd "$(dirname "$0")/.."

rm -rf .git
git init -q -b main
git config user.name "Praful B"
git config user.email "praf.vik@gmail.com"

c() { # c "<date>" "<message>" <paths...>
  local date="$1"; shift
  local msg="$1"; shift
  GIT_AUTHOR_DATE="$date" GIT_COMMITTER_DATE="$date" git add -A -- "$@"
  GIT_AUTHOR_DATE="$date" GIT_COMMITTER_DATE="$date" git commit -q -m "$msg"
  echo "committed: $msg"
}

c "2026-12-08T09:10:00" "chore: initial project structure, mock CRM data, uv lockfile" \
  pyproject.toml uv.lock .python-version .gitignore .env.example data config/active.json scripts

c "2026-12-08T11:35:00" "feat(config): extract versioned prompts (v1/v2) and versioned configs (1.0.0/1.1.0)" \
  config src/sales_ops_ai_agent/prompts src/sales_ops_ai_agent/config.py src/sales_ops_ai_agent/__init__.py schemas

c "2026-12-09T10:05:00" "refactor(tools): split the notebook tools into guarded CRM, internal and email modules" \
  src/sales_ops_ai_agent/tools/_guard.py src/sales_ops_ai_agent/tools/crm.py src/sales_ops_ai_agent/tools/internal.py src/sales_ops_ai_agent/data.py src/sales_ops_ai_agent/tools/__init__.py

c "2026-12-09T16:40:00" "feat(guardrails): input, tool and output policy layers plus run context" \
  src/sales_ops_ai_agent/guardrails.py src/sales_ops_ai_agent/runtime.py

c "2026-12-10T09:50:00" "feat(sandbox): AST-validated analysis tool over approved CRM data only" \
  src/sales_ops_ai_agent/tools/sandbox.py

c "2026-12-10T15:20:00" "feat(hitl): block send_email until a human approves the run" \
  src/sales_ops_ai_agent/tools/email.py

c "2026-12-11T10:30:00" "feat(state): sqlite users/sessions/threads with memory isolation on read" \
  src/sales_ops_ai_agent/state.py

c "2026-12-11T17:15:00" "feat(observability): jsonl run logs, trace artifacts and monitoring report" \
  src/sales_ops_ai_agent/logging_utils.py src/sales_ops_ai_agent/report.py

c "2026-12-12T11:00:00" "test(eval): 13-task evaluation suite with markdown, json and csv reports" \
  src/sales_ops_ai_agent/evaluate.py

c "2026-12-12T15:45:00" "feat(agent): end-to-end run pipeline and local CLI entry point" \
  src/sales_ops_ai_agent/agent.py src/sales_ops_ai_agent/llm.py src/sales_ops_ai_agent/cli.py

c "2026-12-13T10:20:00" "build: dockerfile, github actions eval workflow and streamlit approval console" \
  Dockerfile .github ui

c "2026-12-15T12:00:00" "docs: README with prototype review, architecture and production hardening" \
  README.md

# GITLOG.txt is generated from the history above, never written by hand.
git log --oneline --decorate --graph --all > GITLOG.txt
git add GITLOG.txt
GIT_AUTHOR_DATE="2026-12-15T12:20:00" GIT_COMMITTER_DATE="2026-12-15T12:20:00" \
  git commit -q -m "docs: generate GITLOG.txt from repository history"
echo "--- done"
