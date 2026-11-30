from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from theseus.grader import results as res

ROOT = Path(__file__).resolve().parents[2]
SAMPLEPACK = Path(__file__).parent / "fixtures" / "samplepack"
GOLDEN = Path(__file__).parent / "golden"
FAKE_ADAPTER = "tests.grader.fakeapp.adapter:FakeEnvAdapter"


@pytest.fixture(scope="session")
def fake_stack(tmp_path_factory):
    from tests.grader.fakeapp.server import FakeStack

    with FakeStack() as fs:
        fs.endpoints_path = fs.write_endpoints(tmp_path_factory.mktemp("run") / "endpoints.json")
        yield fs


@pytest.fixture
def fake(fake_stack, monkeypatch):
    fake_stack.state.reset_all()
    monkeypatch.setenv("THESEUS_FAKE_ADMIN", fake_stack.app.url)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")])))
    monkeypatch.delenv("THESEUS_ENDPOINTS", raising=False)
    monkeypatch.delenv("THESEUS_LEDGER", raising=False)
    yield fake_stack
    fake_stack.state.reset_all()


@pytest.fixture
def grade_fake(fake, tmp_path):
    """grade_fake(stage, bugs=(), **grade_kwargs) -> GradeOutcome, against the fake stack."""
    from theseus.grader.runner import grade

    def run(stage: int, bugs=(), app_stage=None, out=None, **kw):
        fake.state.bugs = set(bugs)
        fake.state.stage = app_stage if app_stage is not None else min(stage, 4)
        kw.setdefault("env_adapter", FAKE_ADAPTER)
        kw.setdefault("workers", 4)
        out = out or tmp_path / "results"
        o = grade(SAMPLEPACK, stage, fake.endpoints_path, out, work_dir=tmp_path / f"work-{stage}-{len(os.listdir(tmp_path))}", **kw)
        res.validate(json.loads(o.results_path.read_text()))
        return o

    return run


def by_id(outcome):
    return {t["id"]: t for t in outcome.tests}
