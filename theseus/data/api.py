"""Data steps of the stage lifecycle (CONTRACTS.md section 10). Signatures are frozen.

The `data` session fills in the bodies. The orchestrator calls only these.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SeedResult:
    created: int          # messages created by this call
    total: int            # target total after the top-up
    seconds: float


@dataclass
class RolloutResult:
    ok: bool              # new replicas healthy; False means rolled back
    rolled_back: bool
    requests: int         # background requests sent during the deploy
    errors: int           # of those, non-2xx/3xx/4xx-by-design or connection errors
    error_rate: float
    seconds: float


def seed(stack: str, stage_dir: Path, out_dir: Path) -> SeedResult:
    """Top up the stack to the stage's seed target through the API (lifecycle step 9)."""
    raise NotImplementedError


def write_ledger(stack: str, stage_dir: Path, stage: int, ledger: Path, rng: random.Random) -> int:
    """Run the stage's persistence/write.py and append its records to `ledger`. Returns the count."""
    raise NotImplementedError


def rollout(stack: str, image: str, prev_stage_dir: Path | None, out_dir: Path,
            health_timeout_s: int = 120) -> RolloutResult:
    """Lifecycle step 7: rolling deploy of `image` under background traffic, rollback on failure."""
    raise NotImplementedError
