"""E6: the shared package proxy (Verdaccio for npm, devpi for PyPI).

One Compose project for the whole host (default name `theseus-pkgproxy`, override
with THESEUS_PKGPROXY_PROJECT). Containers:

* `verdaccio`, `devpi`: on the `upstream` bridge, so they can reach the public
  registries. Their caches live in named volumes.
* `front`: nginx on `upstream` and on the internal `build` network. Every stack's
  app network gets it attached under the alias `pkg-proxy` (docker network connect).
  It forwards :4873 to Verdaccio and :3141 to devpi, and logs every request to
  runs/_pkgproxy/logs/installs.log.

The `build` network is internal: `build_image` runs RUN steps on it, so the only host
they can reach is pkg-proxy.
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import yaml

from theseus.env import dockercli as d
from theseus.env.endpoints import NPM_PORT, PKG_PROXY_HOST, PYPI_PORT

ROOT = Path(__file__).resolve().parents[2]
DEVPI_IMAGE = "theseus-devpi:dev"
VERDACCIO_IMAGE = "verdaccio/verdaccio:6"
NGINX_IMAGE = "nginx:1.29-alpine"


def project() -> str:
    return os.environ.get("THESEUS_PKGPROXY_PROJECT", "theseus-pkgproxy")


def build_network() -> str:
    return f"{project()}_build"


def front_container() -> str:
    return f"{project()}-front-1"


def _dir() -> Path:
    from theseus.env.stack import runs_dir

    return runs_dir() / "_pkgproxy" / project()


def log_path() -> Path:
    return _dir() / "logs" / "installs.log"


def _compose_file() -> Path:
    src = ROOT / "docker" / "pkgproxy"
    dd = _dir()
    (dd / "logs").mkdir(parents=True, exist_ok=True)
    shutil.copy(src / "front.conf", dd / "front.conf")
    shutil.copy(src / "verdaccio.yaml", dd / "verdaccio.yaml")
    doc = {
        "name": project(),
        "services": {
            "verdaccio": {
                "image": VERDACCIO_IMAGE,
                "volumes": ["verdaccio:/verdaccio/storage", f"{dd / 'verdaccio.yaml'}:/verdaccio/conf/config.yaml:ro"],
                "networks": ["upstream"],
                "restart": "unless-stopped",
            },
            "devpi": {
                "image": DEVPI_IMAGE,
                "volumes": ["devpi:/data"],
                "networks": ["upstream"],
                "restart": "unless-stopped",
            },
            "front": {
                "image": NGINX_IMAGE,
                "command": ["nginx", "-c", "/etc/theseus/front.conf", "-g", "daemon off;"],
                "volumes": [f"{dd / 'front.conf'}:/etc/theseus/front.conf:ro", f"{dd / 'logs'}:/var/log/theseus"],
                "networks": {"upstream": {}, "build": {"aliases": [PKG_PROXY_HOST]}},
                "restart": "unless-stopped",
            },
        },
        "networks": {"upstream": {}, "build": {"internal": True}},
        "volumes": {"verdaccio": {}, "devpi": {}},
    }
    p = dd / "compose.yaml"
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    return p


def is_running() -> bool:
    info = d.inspect(front_container())
    return bool(info and info["State"]["Running"])


def _probe(url: str) -> bool:
    p = d.run(["exec", front_container(), "wget", "-q", "-T", "5", "-O", "/dev/null", url], check=False, timeout=30)
    return p.returncode == 0


def ensure_up(timeout_s: float = 180) -> None:
    if not d.image_exists(DEVPI_IMAGE):
        d.run(["build", "-q", "-t", DEVPI_IMAGE, ROOT / "docker" / "pkgproxy" / "devpi"], timeout=900)
    f = _compose_file()
    d.compose(project(), f, ["up", "-d", "--remove-orphans"], timeout=600)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _probe(f"http://127.0.0.1:{NPM_PORT}/-/ping") and _probe(f"http://127.0.0.1:{PYPI_PORT}/+api"):
            _reattach_all()
            return
        time.sleep(1)
    raise TimeoutError("package proxy did not become ready")


def _reattach_all() -> None:
    """Re-join every live stack network (connections are lost if front is recreated)."""
    p = d.run(["network", "ls", "--filter", "label=com.docker.compose.network=default",
               "--format", "{{.Name}}"], check=False, timeout=30)
    from theseus.env.stack import runs_dir

    for net in p.stdout.split():
        stack = net[: -len("_default")]
        if (runs_dir() / stack / "spec.json").exists():
            try:
                attach(stack)
            except d.DockerError:
                pass


def down(remove_volumes: bool = False) -> None:
    f = _compose_file()
    # Detach from any stack networks first, or the stacks can't remove theirs.
    info = d.inspect(front_container())
    if info:
        for net in info["NetworkSettings"]["Networks"]:
            if not net.startswith(project() + "_"):
                d.run(["network", "disconnect", "-f", net, front_container()], check=False)
    d.compose(project(), f, ["down", "--remove-orphans", "-t", "5"] + (["-v"] if remove_volumes else []),
              timeout=300)


def attach(stack: str) -> None:
    net = f"{stack}_default"
    info = d.inspect(front_container())
    if info and net in info["NetworkSettings"]["Networks"]:
        return
    d.run(["network", "connect", "--alias", PKG_PROXY_HOST, net, front_container()])


def detach(stack: str) -> None:
    net = f"{stack}_default"
    info = d.inspect(front_container())
    if info and net in info["NetworkSettings"]["Networks"]:
        d.run(["network", "disconnect", "-f", net, front_container()], check=False)
