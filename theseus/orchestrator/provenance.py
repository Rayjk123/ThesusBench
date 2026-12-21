"""Identify the actual checkout inputs, including local edits and new pack files."""
from __future__ import annotations

import hashlib
import platform
import sys
from pathlib import Path

from theseus.env.compose import RESOURCE_PROFILE

ROOT = Path(__file__).resolve().parents[2]
IGNORED = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "runs"}


def _digest(root: Path, entries: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for entry in entries:
        item = root / entry
        paths = sorted(item.rglob("*")) if item.is_dir() else (item,)
        for path in paths:
            relative = path.relative_to(root)
            if not path.is_file() or IGNORED.intersection(relative.parts):
                continue
            name = relative.as_posix().encode()
            digest.update(len(name).to_bytes(8, "big"))
            digest.update(name)
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def inputs(pack: Path) -> dict[str, str]:
    return {
        "resource_profile": RESOURCE_PROFILE,
        "harness_sha256": _digest(ROOT, ("theseus", "schemas", "docker", "pyproject.toml", "uv.lock")),
        "pack_sha256": _digest(pack, (".",)),
        "python": platform.python_version(),
        "platform": sys.platform,
        "architecture": platform.machine(),
    }
