"""Load and chaos (CONTRACTS.md section 11). Signatures are frozen.

The `load` session fills in the bodies. The orchestrator and theseus.data call only these.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LoadResult:
    p95_ms: float              # steady window
    error_rate: float          # steady window
    chaos_error_rate: float | None
    lost_writes: int
    thresholds_met: bool       # steady and chaos thresholds from load.yaml
    reruns: int = 0            # 1 if a near-miss triggered the single re-run
    extra: dict = field(default_factory=dict)   # per-window detail, request counts
    unverified_writes: int = 0
    verification_error: bool = False

    def as_results(self) -> dict:
        """The `load` object for results/NN.json."""
        d = {
            "p95_ms": self.p95_ms, "error_rate": self.error_rate,
            "lost_writes": self.lost_writes, "unverified_writes": self.unverified_writes,
            "thresholds_met": self.thresholds_met, "verification_error": self.verification_error,
        }
        if self.chaos_error_rate is not None:
            d["chaos_error_rate"] = self.chaos_error_rate
        return d


@dataclass
class TrafficStats:
    requests: int
    errors: int
    error_rate: float


class BackgroundTraffic:
    """Handle returned by background(). stop() ends the traffic and returns its stats."""

    def stop(self) -> TrafficStats:
        raise NotImplementedError

    def created_ids(self) -> list:
        """IDs the traffic created (201) and never tried to delete (revision 5). Read after stop()."""
        return []


def run(stack: str, stage_dir: Path, out_dir: Path, chaos: bool = True) -> LoadResult | None:
    """Lifecycle step 10. Returns None if the stage has no load/load.yaml."""
    from theseus.load import runner
    return runner.run(stack, stage_dir, out_dir, chaos=chaos)


def background(stack: str, stage_dir: Path, rate_scale: float = 0.1, *, mix: dict | None = None,
               anon_writes_401_ok: bool = False) -> BackgroundTraffic | None:
    """Start the stage's load mix at rate_scale of its rate, open-ended. None if no load.yaml.

    Revision 5: ``mix`` overrides the stage's mix and ``anon_writes_401_ok`` counts a 401 on an
    anonymous write as expected (used by the rollout into a pack's ``auth_from`` stage)."""
    from theseus.load import runner
    return runner.background(stack, stage_dir, rate_scale, mix=mix, anon_writes_401_ok=anon_writes_401_ok)
