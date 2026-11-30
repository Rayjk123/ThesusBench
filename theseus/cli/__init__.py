"""`theseus` CLI. Each area registers its own sub-app in its own module."""
import importlib

import typer

app = typer.Typer(no_args_is_help=True)

for _mod, _name in (("theseus.cli.env", "env"), ("theseus.cli.grade", "grade")):
    try:
        _m = importlib.import_module(_mod)
    except ModuleNotFoundError:
        continue
    if hasattr(_m, "app"):
        app.add_typer(_m.app, name=_name)
    elif hasattr(_m, "command"):
        app.command(_name)(_m.command)
