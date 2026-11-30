"""Thin wrapper over the `docker` CLI.

We use the CLI (through subprocess) rather than the Docker SDK: the CLI follows the
active Docker context, while the SDK reads DOCKER_HOST or /var/run/docker.sock, which
on a shared Mac can point at another user's Docker Desktop.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


class DockerError(RuntimeError):
    def __init__(self, cmd, rc, out, err):
        self.cmd, self.rc, self.out, self.err = cmd, rc, out, err
        super().__init__(f"{' '.join(map(str, cmd))} -> rc={rc}: {err.strip()[-2000:] or out.strip()[-2000:]}")


_ENV: dict | None = None
PLUGIN_DIRS = ["/Applications/Docker.app/Contents/Resources/cli-plugins", "/usr/local/lib/docker/cli-plugins",
               "/usr/libexec/docker/cli-plugins", "/usr/lib/docker/cli-plugins"]


def docker_env() -> dict:
    """Environment for every docker call.

    * DOCKER_CONFIG points at a credential-free config. Docker Desktop's default
      `credsStore: desktop` asks the macOS keychain on every pull and build, and that
      blocks forever when the keychain is locked (an unattended run). We only pull
      public images, so no credentials are needed.
    * DOCKER_HOST is pinned to the active context's socket, so the CLI doesn't need
      the user's config to find the daemon.
    Set THESEUS_DOCKER_KEEP_CONFIG=1 to use the user's own Docker config instead.
    """
    global _ENV
    if _ENV is not None:
        return _ENV
    env = dict(os.environ)
    if not env.get("THESEUS_DOCKER_KEEP_CONFIG"):
        if not env.get("DOCKER_HOST"):
            p = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                               capture_output=True, text=True, timeout=30)
            if p.returncode == 0 and p.stdout.strip():
                env["DOCKER_HOST"] = p.stdout.strip()
        home_plugins = Path.home() / ".docker" / "cli-plugins"
        cfg_dir = Path(env.get("THESEUS_RUNS_DIR", Path(__file__).resolve().parents[2] / "runs")) / ".docker-config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        dirs = [str(home_plugins)] + [d for d in PLUGIN_DIRS if Path(d).is_dir()]
        (cfg_dir / "config.json").write_text(json.dumps({"auths": {}, "cliPluginsExtraDirs": dirs}))
        env["DOCKER_CONFIG"] = str(cfg_dir)
    _ENV = env
    return env


def run(args: list, timeout: float = 300, check: bool = True, input: str | None = None,
        env: dict | None = None) -> subprocess.CompletedProcess:
    cmd = ["docker", *map(str, args)]
    full_env = {**docker_env(), **(env or {})}
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input, env=full_env)
    if check and p.returncode != 0:
        raise DockerError(cmd, p.returncode, p.stdout, p.stderr)
    return p


def compose(project: str, file: Path, args: list, timeout: float = 300, check: bool = True):
    return run(["compose", "-p", project, "-f", file, *args], timeout=timeout, check=check)


def image_exists(ref: str) -> bool:
    return run(["image", "inspect", ref], check=False, timeout=30).returncode == 0


def image_id(ref: str) -> str:
    return run(["image", "inspect", "--format", "{{.Id}}", ref], timeout=30).stdout.strip()


def inspect(obj: str) -> dict | None:
    p = run(["inspect", obj], check=False, timeout=30)
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)[0]


def container_name(stack: str, service: str) -> str:
    return f"{stack}-{service}-1"


def ps(stack: str) -> list[dict]:
    p = run(["ps", "-a", "--filter", f"label=com.docker.compose.project={stack}",
             "--format", "{{json .}}"], timeout=30)
    return [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
