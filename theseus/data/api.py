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
    from theseus.data import seed as _seed
    from theseus.env import api as env_api
    from theseus.env.stack import stack_dir

    spec = _seed.load_spec(Path(stage_dir))
    if spec is None:
        _seed.write_summary(out_dir, {"spec": None, "created": 0, "seconds": 0.0})
        return SeedResult(created=0, total=0, seconds=0.0)
    eps = env_api.endpoints(stack)
    state = stack_dir(stack) / _seed.STATE_FILE
    rng = random.Random(f"seed:{stack}:{Path(stage_dir).name}:{_seed.read_state(state).get('seeded', 0)}")
    from theseus.packloader.auth import stage_auth_on

    s = _seed.run_seed(eps["lb"], eps["clock_admin"], spec, state, Path(out_dir), rng,
                       auth=stage_auth_on(Path(stage_dir)))
    return SeedResult(created=s["created"], total=spec.target_total, seconds=s["seconds"])


def write_ledger(stack: str, stage_dir: Path, stage: int, ledger: Path, rng: random.Random) -> int:
    """Run the stage's persistence/write.py and append its records to `ledger`. Returns the count."""
    from theseus.data import ledger as _ledger
    from theseus.env import api as env_api

    return _ledger.run_writer(env_api.endpoints(stack)["lb"], Path(stage_dir), stage, Path(ledger), rng)


def rollout(stack: str, image: str, prev_stage_dir: Path | None, out_dir: Path,
            health_timeout_s: int = 120) -> RolloutResult:
    """Lifecycle step 7: rolling deploy of `image` under background traffic, rollback on failure."""
    from theseus.data import rollout as _rollout

    return _rollout.run_rollout(stack, image, prev_stage_dir, out_dir, health_timeout_s)
