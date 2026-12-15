"""The retry policy is set at launch and kept when a run resumes."""

import pytest
from rich.text import Text
from typer.testing import CliRunner

from theseus.cli import app
from theseus.orchestrator import lifecycle


@pytest.mark.parametrize(("agent", "options", "expected"), [
    ("external", [], 2),
    ("external", ["--retries", "0"], 0),
    ("external", ["--retries", "1"], 1),
    ("reference", [], 0),
])
def test_run_sets_retry_budget(monkeypatch, tmp_path, agent, options, expected):
    configs = []

    class StubOrchestrator:
        def __init__(self, cfg, **_):
            configs.append(cfg)
            self.dir = tmp_path

        def run(self):
            return {"horizon": 1, "verdicts": {"01": "pass"}, "retries": configs[0].retries}

    monkeypatch.setattr(lifecycle, "Orchestrator", StubOrchestrator)
    result = CliRunner().invoke(app, ["run", "twitter", "--agent", agent, "--stages", "1", *options])
    assert result.exit_code == 0, result.output or result.exception
    assert configs[0].retries == expected


@pytest.mark.parametrize(("options", "message"), [
    (["--agent", "external", "--stages", "1", "--retries", "3"], "less than or equal to 2"),
    (["--agent", "reference", "--stages", "1", "--retries", "1"], "requires --retries 0"),
    (["--resume", "--run-id", "example", "--retries", "0"], "uses the original --retries setting"),
])
def test_run_rejects_invalid_retry_settings(options, message):
    result = CliRunner().invoke(app, ["run", "twitter", *options])
    assert result.exit_code == 2
    assert message in Text.from_ansi(result.output).plain
