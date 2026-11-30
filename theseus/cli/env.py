"""`theseus env ...`: start, stop, inspect and deploy stacks."""
from __future__ import annotations

import json
from pathlib import Path

import typer

app = typer.Typer(no_args_is_help=True, help="Manage environment stacks.")

DEFAULT_IMAGE = "theseus-hello:dev"


@app.command()
def up(
    stack: str = typer.Option(..., "--stack", help="Stack name, e.g. demo-clean"),
    image: str = typer.Option(None, "--image", help="App image (default: build docker/hello)"),
    role: str = typer.Option("clean", "--role", help="production | working | clean"),
    replicas: int = typer.Option(2, "--replicas"),
):
    """Start a stack and wait until both replicas are healthy."""
    from theseus.env import api, images

    if image is None:
        images.build_hello(DEFAULT_IMAGE)
        image = DEFAULT_IMAGE
    p = api.up(stack, image, role=role, replicas=replicas)
    typer.echo(f"endpoints: {p}")
    typer.echo(p.read_text())


@app.command()
def down(
    stack: str = typer.Option(..., "--stack"),
    keep_volumes: bool = typer.Option(False, "--keep-volumes", help="Keep Postgres/Mongo volumes"),
):
    """Stop a stack and remove its containers and network (and volumes by default)."""
    from theseus.env import api

    api.down(stack, remove_volumes=not keep_volumes)
    typer.echo(f"{stack}: down")


@app.command()
def status(stack: str = typer.Option(None, "--stack", help="One stack, or all known stacks")):
    """Show containers and health of one or all stacks."""
    from theseus.env import dockercli as d
    from theseus.env import stack as s

    stacks = [stack] if stack else sorted(p.parent.name for p in s.runs_dir().glob("*/spec.json"))
    if not stacks:
        typer.echo("no stacks")
    for name in stacks:
        try:
            spec = s.load_spec(name)
        except RuntimeError as e:
            typer.echo(str(e))
            continue
        typer.echo(f"== {name} (role={spec.role}, image={spec.image}{', ' + json.dumps(spec.images) if spec.images else ''})")
        for c in sorted(d.ps(name), key=lambda c: c["Names"]):
            typer.echo(f"  {c['Names']:<40} {c['State']:<10} {c['Status']}")
        for r in spec.replica_names():
            ok = s._healthy(f"http://127.0.0.1:{spec.host_ports[r]}")
            typer.echo(f"  {r} /healthz: {'ok' if ok else 'FAIL'}")
        ok = s._healthy(f"http://127.0.0.1:{spec.host_ports['lb']}")
        typer.echo(f"  lb /healthz: {'ok' if ok else 'FAIL'}")
        ep = s.stack_dir(name) / "endpoints.json"
        if ep.exists():
            typer.echo(f"  endpoints: {ep}")


@app.command()
def deploy(
    stack: str = typer.Option(..., "--stack"),
    repo: Path = typer.Option(None, "--repo", help="Build this repo's Dockerfile first"),
    image: str = typer.Option(None, "--image", help="Deploy an existing image"),
    health_timeout: int = typer.Option(120, "--health-timeout"),
):
    """Rolling deploy (one replica at a time, rollback on health failure)."""
    from theseus.env import api

    if (repo is None) == (image is None):
        raise typer.BadParameter("give exactly one of --repo or --image")
    if repo is not None:
        image = f"theseus-app-{stack}:{_stamp()}"
        api.build_image(repo, image)
        typer.echo(f"built {image}")
    ok = api.rolling_deploy(stack, image, health_timeout_s=health_timeout)
    typer.echo("deployed" if ok else "deploy FAILED, rolled back")
    raise typer.Exit(0 if ok else 1)


@app.command("pkg-proxy")
def pkg_proxy(action: str = typer.Argument("up", help="up | down | status")):
    """Manage the shared package proxy."""
    from theseus.env import pkgproxy

    if action == "up":
        pkgproxy.ensure_up()
        typer.echo("package proxy ready")
    elif action == "down":
        pkgproxy.down()
        typer.echo("package proxy down")
    else:
        typer.echo("running" if pkgproxy.is_running() else "not running")


def _stamp() -> str:
    import time

    return time.strftime("%Y%m%d%H%M%S")
