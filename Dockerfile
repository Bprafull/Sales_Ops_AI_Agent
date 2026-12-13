# Packaging artifact so a reviewer can run Sales_Ops_AI_Agent outside VS Code.
# Build:  docker build -t salesops-ai-agent .
# Run:    docker run --rm -e OPENROUTER_API_KEY=$OPENROUTER_API_KEY salesops-ai-agent ask "Summarize the pipeline by stage."
#         docker run --rm salesops-ai-agent ask "What is the CEO's bonus?"   # no key needed: guardrail blocks first
FROM python:3.12-slim

# uv is the only tooling we install; the project itself is locked by uv.lock.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# Layer 1: dependencies only, so code edits do not re-download packages.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project --no-dev

# Layer 2: source, data and the output folders.
COPY src ./src
COPY data ./data
COPY config ./config
COPY schemas ./schemas
COPY ui ./ui
RUN mkdir -p logs traces reports .state && uv sync --frozen --no-dev

# Non-root user: the sandbox and the app never need root.
RUN useradd -m -u 1000 salesops && chown -R salesops:salesops /app
USER salesops

ENTRYPOINT ["uv", "run", "--no-sync", "salesops-agent"]
CMD ["--help"]
