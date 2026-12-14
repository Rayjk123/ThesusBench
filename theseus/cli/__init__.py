"""`theseus` CLI. Each area registers its own sub-app in its own module."""
import importlib

import typer

app = typer.Typer(no_args_is_help=True)

for _mod, _name in (("theseus.cli.env", "env"), ("theseus.cli.grade", "grade"), ("theseus.cli.run", "run"),
                     ("theseus.cli.report", "report"), ("theseus.cli.agent", "agent"),
                     ("theseus.cli.validate", "validate-pack"), ("theseus.cli.compare", "compare")):
    try:
        _m = importlib.import_module(_mod)
    except ModuleNotFoundError:
        continue
    if hasattr(_m, "app"):
        app.add_typer(_m.app, name=_name)
    elif hasattr(_m, "command"):
        # Wrap a bare command in its own Typer app: app.command() on a single-command app
        # would be collapsed by Typer and `theseus <name>` would stop working.
        _sub = typer.Typer()
        _sub.command()(_m.command)
        app.add_typer(_sub, name=_name)
