"""Agent runner (CONTRACTS.md section 12). Signatures are frozen.

The `run` session fills in the bodies. The orchestrator calls only these.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass
class Budget:
    wall_seconds: float = 1800
    usd: float | None = 10.0
    tokens: int | None = None   # input + output


@dataclass
class AgentResult:
    stopped: Literal["done", "budget", "time", "error"]
    wall_seconds: float
    tokens_in: int | None
    tokens_out: int | None
    usd: float | None
    credential_kind: str | None     # "api_key" | "subscription_token" | None; never the value
    transcript: Path | None
    official: bool                  # False for --unsandboxed and external
    message: str = ""


def run_agent(agent: str, repo: Path, stage: int, run: str, budget: Budget, out_dir: Path,
              pack_dir: Path, unsandboxed: bool = False) -> AgentResult:
    """Lifecycle step 2 for one stage. The working stack `<run>-working` is already up."""
    raise NotImplementedError


def check(agent: str) -> tuple[bool, str]:
    """`theseus agent check`: one small request through the model proxy. Never prints the credential."""
    raise NotImplementedError
