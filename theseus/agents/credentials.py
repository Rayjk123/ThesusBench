"""Model credentials (CONTRACTS.md section 12).

Read from the harness's environment by the names the profile lists, in order, first one
set wins; if none is set, from `<harness repo>/.env`. The value only ever goes to the
model proxy container (through `docker exec -i` stdin) or, in host mode, to the agent
process the tester runs on their own machine. It is never logged, written to the run
directory or put in an error message: `Credential.__repr__` hides it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Credential:
    env: str
    kind: str                      # api_key | subscription_token
    source: str                    # "environment" | ".env"
    value: str = field(repr=False)
    placeholder_env: dict[str, str] | None = None

    def __repr__(self) -> str:     # never the value
        return f"Credential(env={self.env!r}, kind={self.kind!r}, source={self.source!r})"

    __str__ = __repr__


def read_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def resolve(profile: dict[str, Any], environ: dict[str, str] | None = None,
            dotenv: Path | None = None) -> Credential | None:
    env = os.environ if environ is None else environ
    entries = profile["credentials"]
    for c in entries:
        v = env.get(c["env"], "").strip()
        if v:
            return Credential(c["env"], c["kind"], "environment", v, c.get("placeholder_env"))
    de = read_dotenv(dotenv or ROOT / ".env")
    for c in entries:
        v = de.get(c["env"], "").strip()
        if v:
            return Credential(c["env"], c["kind"], ".env", v, c.get("placeholder_env"))
    return None


def missing_message(profile: dict[str, Any]) -> str:
    names = " or ".join(c["env"] for c in profile["credentials"])
    return (f"no credential for agent {profile['name']!r}: set {names} in your shell or in "
            f"{ROOT / '.env'} (git-ignored)")
