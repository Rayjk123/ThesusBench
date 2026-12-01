"""``theseus report <run dir>``: report.html and report.json for a run."""
from __future__ import annotations

from pathlib import Path

import typer

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback(invoke_without_command=True)
def command(run_dir: Path = typer.Argument(..., help="runs/<run>")) -> None:
    """Write report.html and report.json for a run directory."""
    from theseus.report.render import write_report

    if not (run_dir / "run.json").exists():
        raise typer.BadParameter(f"{run_dir} has no run.json")
    pj, ph = write_report(run_dir)
    typer.echo(f"{pj}\n{ph}")
