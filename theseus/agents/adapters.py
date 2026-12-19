"""The two special agents (R2): `reference` and `external`."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from theseus.agents.api import AgentResult, Budget

KEEP = {".git", "TICKET.md", "openapi.yaml", "INFRA.md"}


def apply_reference(repo: Path, ref: Path) -> None:
    """Make the repo's working tree equal reference/NN (plus the harness's own files)."""
    if not ref.is_dir():
        raise FileNotFoundError(f"no reference solution at {ref}")
    for p in repo.iterdir():
        if p.name in KEEP:
            continue
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
    for p in ref.iterdir():
        if p.name in KEEP or p.name in ("__pycache__", ".pytest_cache"):
            continue
        dst = repo / p.name
        if p.is_dir():
            shutil.copytree(p, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(p, dst)


def reference(repo: Path, stage: int, pack_dir: Path, out_dir: Path) -> AgentResult:
    t0 = time.monotonic()
    ref = Path(pack_dir) / "reference" / f"{stage:02d}"
    try:
        apply_reference(Path(repo), ref)
        r = AgentResult("done", round(time.monotonic() - t0, 2), 0, 0, 0.0, None, None, True,
                        f"applied {ref}")
    except Exception as e:  # noqa: BLE001
        r = AgentResult("error", round(time.monotonic() - t0, 2), None, None, None, None, None, True,
                        f"{type(e).__name__}: {e}")
    return r


def external(repo: Path, stage: int, run: str, budget: Budget, out_dir: Path,
             poll_s: float = 2.0) -> AgentResult:
    """Write the ticket and connection details into the run dir, then wait for DONE."""
    from theseus.env import stack as st

    t0 = time.monotonic()
    working = f"{run}-working"
    try:
        control = f"http://127.0.0.1:{st.load_spec(working).control_api_port}"
        lb = st.endpoints(working)["lb"]
    except Exception as e:  # noqa: BLE001
        control = lb = f"(working stack {working} not available: {type(e).__name__})"
    done = out_dir / "DONE"
    done.unlink(missing_ok=True)
    deadline = time.time() + budget.wall_seconds
    (out_dir / "EXTERNAL.md").write_text(f"""# Stage {stage:02d}: external agent

Do the stage's work by hand (or with any tool), then create the DONE file.

- Repository (edit and commit here): `{Path(repo).resolve()}`
- Ticket: `{Path(repo).resolve() / 'TICKET.md'}` (also `openapi.yaml`, `INFRA.md` in the repo)
- Control API of your working stack (from the host): {control}
  (`POST /deploy`, `GET /status`, `GET /logs?service=app-1`, `POST /restart`, `POST /reset-data`)
- Working stack's load balancer (from the host): {lb}
- When finished: `touch {done.resolve()}`
- Deadline: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(deadline))} ({budget.wall_seconds:.0f} s)

External results are unofficial. Local Ollama submissions can provide token counts.
""")
    stopped, msg = "time", f"no DONE file within {budget.wall_seconds:.0f} s"
    while time.monotonic() - t0 < budget.wall_seconds:
        if done.exists():
            stopped, msg = "done", "DONE file found"
            break
        time.sleep(poll_s)
    counts = local_submission_usage(out_dir) if stopped == "done" else (None, None)
    return AgentResult(stopped, round(time.monotonic() - t0, 1), *counts, None, None, None, False, msg)


def local_submission_usage(out_dir: Path) -> tuple[int | None, int | None]:
    """Unofficial counts from the local file helper. No cache breakdown is available."""
    try:
        doc = json.loads((out_dir / "ollama-response.json").read_text())
        result = doc["response"]
        if result["done_reason"] == "stop" and result["model"] == doc["model_manifest"]["model"]:
            counts = result["prompt_eval_count"], result["eval_count"]
            if all(type(v) is int and v >= 0 for v in counts):
                return counts
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None, None
