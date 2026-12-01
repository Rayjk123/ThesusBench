"""D3: production rollout under background traffic (lifecycle step 7).

Background traffic comes from `theseus.load.api.background()` (looked up at call time, so
tests and integration runs can substitute `theseus.data.traffic.host_background()`). If
that isn't implemented yet the rollout still runs, with no traffic, and rollout.json says
so (`traffic: "unavailable"`). The deploy itself is `theseus.env.api.rolling_deploy`,
which rolls back and returns False when the new replicas don't get healthy.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

from theseus.data.api import RolloutResult

SETTLE_S = 2.0  # traffic before and after the deploy, so both old-only and new-only serving count


def run_rollout(stack: str, image: str, prev_stage_dir: Path | None, out_dir: Path,
                health_timeout_s: int = 120, settle_s: float | None = None) -> RolloutResult:
    from theseus.env import api as env_api
    from theseus.load import api as load_api

    settle_s = SETTLE_S if settle_s is None else settle_s
    t0 = time.monotonic()
    info: dict = {"stack": stack, "image": image,
                  "prev_stage_dir": str(prev_stage_dir) if prev_stage_dir else None,
                  "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    traffic = None
    if prev_stage_dir is None:
        info["traffic"] = "none"
    else:
        try:
            traffic = load_api.background(stack, Path(prev_stage_dir), 0.1)
            info["traffic"] = "background" if traffic is not None else "none"
        except NotImplementedError:
            info["traffic"] = "unavailable"
            info["traffic_note"] = "theseus.load.api.background() is not implemented; deployed without traffic"
    ok = False
    stats = None
    try:
        if traffic is not None:
            time.sleep(settle_s)
        t_deploy = time.monotonic()
        ok = bool(env_api.rolling_deploy(stack, image, health_timeout_s))
        info["deploy_seconds"] = round(time.monotonic() - t_deploy, 3)
        if traffic is not None:
            time.sleep(settle_s)
    except Exception as e:
        info["exception"] = f"{type(e).__name__}: {e}"[:1000]
        raise
    finally:
        if traffic is not None:
            stats = traffic.stop()
            samples = getattr(traffic, "samples", None)
            if samples:
                info["error_samples"] = samples[:20]
        requests = stats.requests if stats else 0
        errors = stats.errors if stats else 0
        res = RolloutResult(ok=ok, rolled_back=not ok and "exception" not in info, requests=requests, errors=errors,
                            error_rate=(errors / requests) if requests else 0.0,
                            seconds=round(time.monotonic() - t0, 3))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "rollout.json").write_text(json.dumps({**asdict(res), **info}, indent=2, ensure_ascii=False))
    return res
