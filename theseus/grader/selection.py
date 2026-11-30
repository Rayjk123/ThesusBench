"""Test IDs and suite selection (CONTRACTS.md section 7)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SUITES = ("feature", "retirement", "persistence", "security")
RESULT_SUITES = ("feature", "regression", "retirement", "persistence", "security")
CLEAN_SUITES = ("feature", "regression", "retirement", "security")
BATCHES = ("needs_empty", "parallel", "serial")
_STAGE_DIR = re.compile(r"^(\d{2})-[a-z0-9-]+$")


class SelectionError(Exception):
    pass


@dataclass(frozen=True)
class TestInfo:
    id: str
    stage: int
    suite: str          # the test's own suite (feature | retirement | persistence | security)
    name: str
    critical: bool
    needs_empty: bool
    serial: bool

    @property
    def batch(self) -> str:
        if self.needs_empty:
            return "needs_empty"
        if self.serial:
            return "serial"
        return "parallel"

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["batch"] = self.batch
        return d


def make_id(stage: int, suite: str, name: str) -> str:
    return f"{stage:02d}.{suite}.{name}"


def _marker_arg(item: Any, name: str) -> Any:
    m = item.get_closest_marker(name)
    if m is None:
        return None
    if m.args:
        return m.args[0]
    for k in ("n", "number", "stage", "name", "suite"):
        if k in m.kwargs:
            return m.kwargs[k]
    raise SelectionError(f"{item.nodeid}: @pytest.mark.{name} needs an argument")


def stage_from_path(path: Path) -> int | None:
    """Stage number from the nearest ``stages/NN-slug/`` ancestor, if any."""
    parts = Path(path).parts
    for i in range(len(parts) - 2, 0, -1):
        m = _STAGE_DIR.match(parts[i])
        if m and parts[i - 1] == "stages":
            return int(m.group(1))
    return None


def suite_from_path(path: Path) -> str | None:
    parent = Path(path).parent.name
    return parent if parent in SUITES else None


def test_name(item: Any) -> str:
    """Function name without ``test_``, plus ``[param-id]`` when parametrized."""
    base = getattr(item, "originalname", None) or item.name.split("[", 1)[0]
    if base.startswith("test_"):
        base = base[len("test_"):]
    callspec = getattr(item, "callspec", None)
    if callspec is not None:
        return f"{base}[{callspec.id}]"
    if "[" in item.name:  # custom items (ledger checks) carry their own [key]
        return base + item.name[item.name.index("["):]
    return base


def test_info(item: Any) -> TestInfo:
    explicit = getattr(item, "theseus_info", None)
    if explicit is not None:
        return explicit
    path = Path(str(item.path))
    stage = _marker_arg(item, "stage")
    if stage is None:
        stage = stage_from_path(path)
    if stage is None:
        raise SelectionError(f"{item.nodeid}: no @pytest.mark.stage and not under stages/NN-slug/")
    try:
        stage = int(stage)
    except (TypeError, ValueError):
        raise SelectionError(f"{item.nodeid}: stage must be an integer, got {stage!r}") from None
    if stage < 1:
        raise SelectionError(f"{item.nodeid}: stage must be >= 1")
    suite = _marker_arg(item, "suite") or suite_from_path(path)
    if suite is None:
        raise SelectionError(f"{item.nodeid}: no @pytest.mark.suite and folder isn't one of {SUITES}")
    if suite not in SUITES:
        raise SelectionError(f"{item.nodeid}: unknown suite {suite!r}; expected one of {SUITES}")
    name = test_name(item)
    return TestInfo(
        id=make_id(stage, suite, name),
        stage=stage,
        suite=suite,
        name=name,
        critical=item.get_closest_marker("critical") is not None,
        needs_empty=item.get_closest_marker("needs_empty") is not None,
        serial=item.get_closest_marker("serial") is not None,
    )


def result_suite(info: TestInfo, stage: int, retired: bool) -> str | None:
    """Which results suite ``info`` belongs to when grading ``stage`` (None = not run).

    feature     tests of stage N with suite feature
    security    tests of stage N with suite security
    retirement  tests of stage N with suite retirement
    persistence tests of stage N with suite persistence (plus generated ledger checks)
    regression  feature and security tests of stages < N not retired by any
                retires.yaml in stages <= N
    """
    if info.stage == stage:
        return info.suite
    if info.stage < stage and info.suite in ("feature", "security") and not retired:
        return "regression"
    return None
