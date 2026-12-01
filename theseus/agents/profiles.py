"""Agent profiles: theseus/agents/profiles/<name>.yaml, validated by
schemas/agent-profile.schema.json (CONTRACTS.md section 12)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[2]
PROFILES_DIR = Path(__file__).resolve().parent / "profiles"
SCHEMA = ROOT / "schemas" / "agent-profile.schema.json"
SPECIAL = ("reference", "external")


class ProfileError(Exception):
    pass


def schema() -> dict[str, Any]:
    return json.loads(SCHEMA.read_text())


def names() -> list[str]:
    return sorted(p.stem for p in PROFILES_DIR.glob("*.yaml"))


def validate(doc: Any, where: str = "profile") -> dict[str, Any]:
    try:
        jsonschema.validate(doc, schema(), cls=jsonschema.Draft202012Validator)
    except jsonschema.ValidationError as e:
        path = "/".join(str(p) for p in e.absolute_path) or "(root)"
        raise ProfileError(f"{where}: {path}: {e.message}") from None
    return doc


def load(name: str) -> dict[str, Any]:
    p = Path(name)
    if not p.suffix:
        p = PROFILES_DIR / f"{name}.yaml"
    if not p.exists():
        raise ProfileError(f"no agent profile {name!r} (have: {', '.join(names())}, plus {', '.join(SPECIAL)})")
    doc = validate(yaml.safe_load(p.read_text()), str(p))
    if p.parent == PROFILES_DIR and doc["name"] != p.stem:
        raise ProfileError(f"{p}: name {doc['name']!r} doesn't match the file name")
    return doc


def as_list(v: str | list[str] | None) -> list[str]:
    if v is None:
        return []
    return [v] if isinstance(v, str) else list(v)


def fill(argv: list[str], **vals: str) -> list[str]:
    """Replace {placeholders} in each argv item (only whole known names; no format spec)."""
    out = []
    for a in argv:
        for k, v in vals.items():
            a = a.replace("{" + k + "}", v)
        out.append(a)
    return out
