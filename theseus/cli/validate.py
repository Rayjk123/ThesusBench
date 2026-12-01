"""``theseus validate-pack <pack> --stages 1-3 [--repeat 3] [--jobs 2]`` (task V2)."""
from __future__ import annotations

from pathlib import Path

import typer

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  context_settings={"allow_interspersed_args": True})


@app.callback(invoke_without_command=True)
def command(
    pack: str = typer.Argument(..., help="pack name under packs/ or a pack directory"),
    stages: str = typer.Option(..., "--stages", help="e.g. 1-3"),
    repeat: int = typer.Option(3, "--repeat", help="runs of the reference suites for the flake check (1 = none)"),
    jobs: int = typer.Option(2, "--jobs", help="stacks of ours up at once (the reference run uses two)"),
    run_id: str = typer.Option(None, "--run-id", help="default vp-<mmdd-HHMMSS>; stacks are named <run-id>-*"),
    out: Path = typer.Option(None, "--out", help="report dir (default runs/<run-id>/validate)"),
    reference_run: Path = typer.Option(None, "--reference-run",
                                       help="reuse a finished `theseus run --agent reference` run dir"),
    mutant: list[str] = typer.Option(None, "--mutant", help="only these mutants (repeatable)"),
    skip_reference: bool = typer.Option(False, "--skip-reference", help="no reference run (mutants only)"),
    skip_mutants: bool = typer.Option(False, "--skip-mutants"),
    keep_images: bool = typer.Option(False, "--keep-images", help="don't remove the images built here"),
    seed: int = typer.Option(0, "--seed", help="run seed (ledger RNG)"),
) -> None:
    """Validate a pack: references pass with load headroom, every mutant is caught, no flakes."""
    from theseus.cli.run import parse_stages, resolve_pack
    from theseus.validate.report import text
    from theseus.validate.runner import ValidateConfig, validate_pack

    if run_id and not run_id.startswith("vp-"):
        raise typer.BadParameter("--run-id must start with vp-")
    cfg = ValidateConfig(pack=resolve_pack(pack), stages=parse_stages(stages), repeat=repeat, jobs=jobs,
                         run_id=run_id, out=out, reference_run=reference_run, mutants=mutant or None,
                         skip_reference=skip_reference, skip_mutants=skip_mutants, keep_images=keep_images,
                         seed=seed, extra_log=lambda m: typer.echo(m, err=True))
    report = validate_pack(cfg)
    typer.echo(text(report))
    raise typer.Exit(0 if report.get("ok") else 1)
