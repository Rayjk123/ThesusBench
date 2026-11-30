"""Reading endpoints.json (CONTRACTS.md section 2)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ENV_VAR = "THESEUS_ENDPOINTS"
REQUIRED = ("stack", "lb", "replicas", "clock_admin")


class EndpointsError(RuntimeError):
    pass


def endpoints_path(explicit: str | os.PathLike | None = None) -> Path | None:
    p = explicit or os.environ.get(ENV_VAR)
    return Path(p) if p else None


def load_endpoints(path: str | os.PathLike | None = None) -> dict[str, Any]:
    p = endpoints_path(path)
    if p is None:
        raise EndpointsError(f"no endpoints file: set {ENV_VAR} or pass --theseus-endpoints")
    try:
        data = json.loads(Path(p).read_text())
    except FileNotFoundError:
        raise EndpointsError(f"{p}: endpoints file not found") from None
    except ValueError as e:
        raise EndpointsError(f"{p}: invalid JSON: {e}") from None
    missing = [k for k in REQUIRED if k not in data]
    if missing:
        raise EndpointsError(f"{p}: missing keys {missing}")
    if not isinstance(data["replicas"], dict):
        raise EndpointsError(f"{p}: 'replicas' must be an object")
    return data
