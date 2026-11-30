"""Images the environment layer builds itself (clock, hello test app)."""
from __future__ import annotations

import hashlib
from pathlib import Path

from theseus.env import dockercli as d

ROOT = Path(__file__).resolve().parents[2]
CLOCK_IMAGE = "theseus-clock:dev"
HELLO_DIR = ROOT / "docker" / "hello"


def _digest(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def ensure_clock_image(force: bool = False) -> str:
    """Build theseus-clock:dev from docker/clock with theseus/clock as context.

    Rebuilt when service.py or the Dockerfile change (label theseus.src).
    """
    df = ROOT / "docker" / "clock" / "Dockerfile"
    src = ROOT / "theseus" / "clock" / "service.py"
    want = _digest(df, src)
    if not force and d.image_exists(CLOCK_IMAGE):
        got = d.run(["image", "inspect", "--format", '{{index .Config.Labels "theseus.src"}}', CLOCK_IMAGE],
                    timeout=30).stdout.strip()
        if got == want:
            return CLOCK_IMAGE
    d.run(["build", "-q", "-t", CLOCK_IMAGE, "--label", f"theseus.src={want}", "-f", df, src.parent],
          timeout=900)
    return CLOCK_IMAGE


def build_hello(tag: str, broken: bool = False, version: str = "v1") -> str:
    """Plain build of docker/hello (stdlib only, needs no packages)."""
    d.run(["build", "-q", "-t", tag, "--build-arg", f"BROKEN={1 if broken else 0}",
           "--build-arg", f"VERSION={version}", HELLO_DIR], timeout=600)
    return d.image_id(tag)
