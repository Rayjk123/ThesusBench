"""``theseus grade --pack packs/twitter --stage 3 --endpoints runs/x/endpoints.json --out results/``

Exit code: 0 verdict pass, 1 fail, 2 error (harness or collection problem).
"""
from __future__ import annotations

from pathlib import Path

import typer

# Exported as a one-command Typer app (not a bare `command`) so `theseus grade ...`
# works even while it's the only CLI area: Typer collapses an app whose only member
# is a single command, which would turn `theseus grade` into `theseus`.
app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback(invoke_without_command=True)
def command(
    pack: Path = typer.Option(..., "--pack", help="pack directory (holds pack.yaml)"),
    stage: int = typer.Option(..., "--stage", min=1, help="stage to grade"),
    endpoints: Path = typer.Option(..., "--endpoints", help="the stack's endpoints.json"),
    out: Path = typer.Option(Path("results"), "--out", help="directory for NN.json"),
    suite: list[str] | None = typer.Option(
        None, "--suite",
        help="suite(s) to run, repeatable: feature regression retirement persistence security. "
             "Default: the clean-stack suites (all but persistence).",
    ),
    workers: int = typer.Option(4, "--workers", min=1, help="pytest-xdist workers for the parallel batch"),
    commit: str = typer.Option("unknown", "--commit"),
    deploy_clean: str = typer.Option("healthy", "--deploy-clean"),
    env_adapter: str | None = typer.Option(None, "--env-adapter", help="module:attr (default theseus.env.api)"),
    timeout: float = typer.Option(60, "--timeout", help="per-test timeout in seconds (0 = none)"),
    ledger: Path | None = typer.Option(None, "--ledger"),
    take_empty_snapshot: bool = typer.Option(False, "--take-empty-snapshot",
                                             help="snapshot 'empty' first (normally the orchestrator does)"),
    work_dir: Path | None = typer.Option(None, "--work-dir", help="keep pytest logs and batch records here"),
) -> None:
    """Grade one stage of a pack against a running stack."""
    from theseus.grader.runner import grade

    o = grade(
        pack, stage, endpoints, out, suites=suite, workers=workers, commit=commit,
        deploy_clean=deploy_clean, env_adapter=env_adapter, timeout_s=timeout or None,
        ledger=str(ledger) if ledger else None, take_empty_snapshot=take_empty_snapshot, work_dir=work_dir,
    )
    d = o.doc
    for name, s in d["suites"].items():
        typer.echo(f"{name:12s} passed={s['passed']} failed={s['failed']} skipped={s.get('skipped', 0)}"
                   f" critical_failed={s.get('critical_failed', 0)}")
        for f in s.get("failures", []):
            typer.echo(f"  {f['kind']:9s} {f['id']}: {f.get('message', '')[:160]}")
    for e in o.errors:
        typer.echo(f"error: {e}", err=True)
    typer.echo(f"contract_violations={d['contract_violations']} verdict={d['verdict']} -> {o.results_path}")
    raise typer.Exit(o.exit_code)
