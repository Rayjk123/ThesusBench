"""``theseus run <pack> --stages 1-3 --agent <name> [--from N] [--keep-going] [--unsandboxed] [--run-id ID]``"""
from __future__ import annotations

import os
import re
import signal
import time
from pathlib import Path

import typer

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  context_settings={"allow_interspersed_args": True})


def parse_stages(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", part)
        if not m:
            raise typer.BadParameter(f"bad --stages {spec!r} (use e.g. 1-3 or 1,2,3)")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out += list(range(a, b + 1))
    return sorted(set(out))


def resolve_pack(pack: str) -> Path:
    p = Path(pack)
    if (p / "pack.yaml").exists():
        return p
    root = Path(__file__).resolve().parents[2] / "packs" / pack
    if (root / "pack.yaml").exists():
        return root
    raise typer.BadParameter(f"no pack {pack!r} (a directory with pack.yaml, or a name under packs/)")


@app.callback(invoke_without_command=True)
def command(
    pack: str = typer.Argument(..., help="pack name under packs/ or a pack directory"),
    stages: str = typer.Option(None, "--stages", help="e.g. 1-3 (required unless --resume)"),
    agent: str = typer.Option(None, "--agent", help="profile name, reference or external (required unless --resume)"),
    from_stage: int = typer.Option(None, "--from", help="forked start: begin at stage N from reference/N-1"),
    keep_going: bool = typer.Option(False, "--keep-going", help="don't stop at the first failed stage"),
    unsandboxed: bool = typer.Option(False, "--unsandboxed", help="host mode (results are unofficial)"),
    run_id: str = typer.Option(None, "--run-id", help="default rn-<pack>-<timestamp>"),
    model: str = typer.Option(None, "--model", help="override the profile's model"),
    seed: int = typer.Option(0, "--seed", help="run seed (ledger RNG)"),
    no_seed: bool = typer.Option(False, "--no-seed", help="skip step 9 (seeding)"),
    no_load: bool = typer.Option(False, "--no-load", help="skip step 10 (load and chaos)"),
    retries: int = typer.Option(None, "--retries", min=0, max=2,
                               help="repair attempts per stage (default 2, reference always 0)"),
    minutes: float = typer.Option(30, "--minutes", help="agent wall-time budget shared across a stage's submissions"),
    usd: float = typer.Option(10.0, "--usd", help="shared agent dollar budget per stage (0 = none)"),
    tokens: int = typer.Option(0, "--tokens", help="shared agent token budget per stage (0 = none)"),
    build_reference: bool = typer.Option(False, "--build-reference",
                                         help="forked start: run the reference first if its checkpoint is missing"),
    keep_production: bool = typer.Option(False, "--keep-production", help="leave production up at the end"),
    resume: bool = typer.Option(False, "--resume",
                                help="continue the unfinished run --run-id from its last recorded stage"),
) -> None:
    """Run a pack's stages with an agent through the full lifecycle and write the report."""
    from theseus.agents.api import Budget
    from theseus.orchestrator.lifecycle import Orchestrator, RunConfig

    # SIGTERM (e.g. `kill`, a CI timeout) unwinds like Ctrl-C, so the run's stacks come down.
    signal.signal(signal.SIGTERM, _on_sigterm)
    pack_dir = resolve_pack(pack)
    if resume:
        from theseus.env.stack import runs_dir

        if not run_id:
            raise typer.BadParameter("--resume needs --run-id")
        if retries is not None:
            raise typer.BadParameter("--resume uses the original --retries setting")
        rdir = runs_dir() / run_id
        meta = Orchestrator.resume(rdir, log=lambda m: typer.echo(m, err=True))
        _exit(rid=run_id, meta=meta, report=rdir / "report.html")
    if not stages or not agent:
        raise typer.BadParameter("--stages and --agent are required (unless --resume)")
    if agent == "reference" and retries:
        raise typer.BadParameter("the reference agent requires --retries 0")
    if retries is None:
        retries = 0 if agent == "reference" else 2
    st = parse_stages(stages)
    if from_stage and st[0] != from_stage:
        raise typer.BadParameter(f"--from {from_stage} must be the first of --stages ({st[0]})")
    if model:
        os.environ["THESEUS_AGENT_MODEL"] = model
    rid = run_id or f"rn-{pack_dir.name}-{time.strftime('%m%d-%H%M%S')}"
    cfg = RunConfig(pack=pack_dir, stages=st, agent=agent, run_id=rid, keep_going=keep_going,
                    unsandboxed=unsandboxed, seed=seed, no_seed=no_seed, no_load=no_load,
                    budget=Budget(wall_seconds=minutes * 60, usd=usd or None, tokens=tokens or None),
                    from_stage=from_stage, build_reference=build_reference, keep_production=keep_production,
                    model=model, retries=retries)
    o = Orchestrator(cfg, log=lambda m: typer.echo(m, err=True))
    meta = o.run()
    _exit(rid=rid, meta=meta, report=o.dir / "report.html")


def _on_sigterm(*_) -> None:
    raise KeyboardInterrupt("SIGTERM")


def _exit(rid: str, meta: dict, report: Path) -> None:
    retry_score = ""
    if meta.get("retries"):
        budget = meta.get("budget") or {}
        retry_score = (
            f" first_attempt_horizon={meta.get('first_attempt_horizon')}"
            f" retries_used={meta.get('retries_used', 0)}"
            f" attempts={sum(len(rows) for rows in meta.get('attempts', {}).values())}"
        )
        if budget:
            limits = ", ".join(f"{key}={value}" for key, value in budget.items() if value is not None)
            retry_score += f" stage_budget=({limits})"
    component_scores = "".join(
        f" {key}={meta[key]}" for key in ("functional_verdicts", "performance_verdicts") if meta.get(key)
    )
    typer.echo(f"run {rid}: horizon={meta['horizon']}{retry_score} verdicts={meta['verdicts']}"
               f"{component_scores} -> {report}")
    raise typer.Exit(0 if all(v == "pass" for v in meta["verdicts"].values()) and meta["verdicts"] else 1)
