"""``theseus agent check <name>`` and ``theseus agent list``."""
from __future__ import annotations

import typer

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Agent profiles and the model proxy.")


@app.command("check")
def check_cmd(name: str = typer.Argument(..., help="profile name, e.g. claude_code"),
              model: str = typer.Option(None, "--model", help="override the profile's check model")) -> None:
    """Send one tiny prompt from the agent's container through the model proxy."""
    import os

    from theseus.agents import api

    if model:
        os.environ["THESEUS_CHECK_MODEL"] = model
    ok, msg = api.check(name)
    typer.echo(msg)
    raise typer.Exit(0 if ok else 1)


@app.command("list")
def list_cmd() -> None:
    """List agent profiles and which credential each would use (never the value)."""
    from theseus.agents import credentials, profiles

    for n in profiles.names():
        p = profiles.load(n)
        c = credentials.resolve(p)
        typer.echo(f"{n:14s} {p['model_api']['provider']:10s} model={p.get('model', '-'):22s} "
                   f"credential={'%s (%s, %s)' % (c.env, c.kind, c.source) if c else 'none'}")
    typer.echo("reference      (applies packs/<pack>/reference/NN)")
    typer.echo("external       (waits for a DONE file)")
