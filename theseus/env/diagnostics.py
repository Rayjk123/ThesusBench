"""Extract bounded, allowlisted build and startup symptoms from candidate output."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from theseus.env.dockercli import DockerError

# Only these literal names can cross into the next ticket. An identifier-shaped
# string alone may still contain credentials or private application data.
PUBLIC_MODULES = frozenset({
    "asyncpg", "bcrypt", "django", "dotenv", "express", "fastapi", "flask", "gunicorn", "httpx", "jose",
    "motor", "orjson", "passlib", "psycopg", "psycopg2", "pydantic", "pydantic_core",
    "pymongo", "redis", "requests", "sqlalchemy", "starlette", "uvicorn", "yaml",
})
EXCEPTION_TYPES = {
    DockerError: "DockerError", ModuleNotFoundError: "ModuleNotFoundError", ImportError: "ImportError",
    SyntaxError: "SyntaxError", FileNotFoundError: "FileNotFoundError", TimeoutError: "TimeoutError",
    subprocess.TimeoutExpired: "TimeoutExpired",
}
# Docker BuildKit and Node can prefix exception lines with a step or Error marker.
_PREFIX = r"^(?:#\d+[ \t]+[\d.]+[ \t]+)?(?:Error(?: \[ERR_MODULE_NOT_FOUND\])?:[ \t]+)?"
_MODULE = r"['\"]([^'\"\n]+)['\"]"
_MESSAGES = tuple((kind, re.compile(_PREFIX + pattern, re.MULTILINE)) for kind, pattern in (
    ("missing_module", r"(?:ModuleNotFoundError: No module named|Cannot find (?:module|package)) " + _MODULE),
    ("import_incompatible", r"ImportError: cannot import name ['\"][^'\"\n]+['\"] from " + _MODULE),
    ("import_incompatible", r"(pydantic)\.errors\.PydanticImportError:"),
    ("dependency_conflict", r"ERROR: (?:ResolutionImpossible\b|Cannot install .+ because these package versions have conflicting dependencies)"),
    ("dependency_unavailable", r"ERROR: (?:No matching distribution found|Could not find a version that satisfies the requirement)\b"),
    ("syntax_error", r"SyntaxError:"),
))
_GUIDANCE = {
    "missing_module": ("Startup or build output reported a missing module", "Check that the image installs and copies the module."),
    "import_incompatible": ("Startup or build output reported an incompatible import", "Check imports against the versions installed in the image."),
    "dependency_conflict": ("The package installer reported conflicting dependencies", "Check the dependency version constraints."),
    "dependency_unavailable": ("The package installer could not find a matching distribution", "Check the dependency version and availability for the image's runtime."),
    "syntax_error": ("Startup or build output reported a syntax error", "Check that the image's language runtime supports the submitted source."),
    "missing_dockerfile": ("The submission is missing its root Dockerfile", "Provide a Dockerfile at the repository root."),
}


def _allow_module(raw: str) -> str | None:
    root = raw.partition(".")[0]
    return root if root in PUBLIC_MODULES else None


def tail(path: Path) -> str:
    try:
        with path.open("rb") as file:
            file.seek(max(0, path.stat().st_size - 32_768))
            return file.read(32_768).decode("utf-8", errors="replace")
    except OSError:
        return ""


def classify(output: str) -> dict[str, str]:
    output = output[-32_768:]
    for kind, pattern in _MESSAGES:
        match = pattern.search(output)
        if match:
            module = _allow_module(match.group(1)) if match.lastindex else None
            return {"kind": kind, **({"module": module} if module else {})}
    return {}


def from_exception(error: object, output: str = "") -> dict[str, str]:
    exception = EXCEPTION_TYPES.get(type(error))
    result = {"exception": exception} if exception else {}
    # Keep logs and exception messages local. Only a symptom and approved public
    # module name can be serialized as a retry diagnostic.
    if isinstance(error, BaseException):
        result.update(classify(output or str(error)))
    if isinstance(error, ImportError):
        module = _allow_module(error.name or "")
        result.setdefault("kind", "missing_module" if isinstance(error, ModuleNotFoundError) else "import_incompatible")
        if module:
            result.setdefault("module", module)
    elif isinstance(error, SyntaxError):
        result.setdefault("kind", "syntax_error")
    return result


def readiness_timeout(error: object, stack: str) -> int | None:
    if type(error) is TimeoutError:
        match = re.match(rf"stack {re.escape(stack)} not healthy after (120|180)(?:\.0)?s\n", str(error))
        if match:
            return int(match.group(1))
    return None


def describe(diagnostic: dict) -> str | None:
    exception = diagnostic.get("exception")
    exception_text = f"The step raised {exception}." if exception in EXCEPTION_TYPES.values() else None
    kind = diagnostic.get("kind")
    guidance = _GUIDANCE.get(kind) if isinstance(kind, str) else None
    if not guidance:
        return exception_text
    symptom, action = guidance
    module = diagnostic.get("module")
    subject = f" (`{module}`)" if isinstance(module, str) and module in PUBLIC_MODULES else ""
    return " ".join(filter(None, (f"{symptom}{subject}.", exception_text, action)))
