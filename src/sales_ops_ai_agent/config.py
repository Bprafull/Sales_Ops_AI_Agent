"""Config + prompt loading.

Two things are versioned on purpose: the config file and the prompt file.
Every run records which versions it used, so a behaviour change can be traced
back to a specific prompt/config pair instead of "it changed somehow".
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def project_root() -> Path:
    """Project root. SALESOPS_ROOT lets Docker/tests point somewhere else."""
    default = Path(__file__).resolve().parents[2]
    return Path(os.environ.get("SALESOPS_ROOT", default)).resolve()


@dataclass
class Config:
    config_version: str
    prompt_version: str
    model: str
    temperature: float
    max_iterations: int
    pricing: dict
    sandbox: dict
    guardrails: dict
    hitl: dict
    prompt_text: str = ""
    offline: bool = False

    def price(self, tokens_in: int, tokens_out: int) -> float:
        """Estimated USD cost of one run from the configured per-1k prices."""
        return round(
            tokens_in / 1000 * self.pricing["input"]
            + tokens_out / 1000 * self.pricing["output"],
            6,
        )


def load_prompt(version: str) -> str:
    """Read a versioned prompt file; the registry keeps the audit trail."""
    prompts_dir = Path(__file__).parent / "prompts"
    registry = json.loads((prompts_dir / "registry.json").read_text())
    entry = registry["prompts"][version]  # KeyError here means a bad config version
    return (prompts_dir / entry["file"]).read_text(encoding="utf-8")


def load_config(config_file: str | None = None, offline: bool | None = None) -> Config:
    """Load config/active.json -> the real config file, then attach its prompt."""
    # Loading .env here (not only in the CLI) means `uv run evaluate`, `uv run
    # generate-monitoring-report` and the UI all find OPENROUTER_API_KEY too.
    load_dotenv(project_root() / ".env")
    cfg_dir = project_root() / "config"
    if config_file is None:
        active = json.loads((cfg_dir / "active.json").read_text())["active_config"]
        config_file = active
    raw = json.loads((cfg_dir / config_file).read_text())
    if offline is None:  # env var wins when the CLI flag is absent
        offline = os.environ.get("SALESOPS_OFFLINE", "0") == "1"
    return Config(
        config_version=raw["config_version"],
        prompt_version=raw["prompt_version"],
        model=os.environ.get("SALESOPS_MODEL", raw["model"]),
        temperature=raw.get("temperature", 0),
        max_iterations=raw.get("max_iterations", 8),
        pricing=raw["pricing_usd_per_1k_tokens"],
        sandbox=raw["sandbox"],
        guardrails=raw.get("guardrails", {"enabled": False}),
        hitl=raw.get("hitl", {"requires_approval": ["send_email"]}),
        prompt_text=load_prompt(raw["prompt_version"]),
        offline=offline,
    )
