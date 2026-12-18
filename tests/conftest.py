"""Diagnostics for end-to-end runs whose subprocesses leave verdicts on disk."""
import json

import pytest


@pytest.fixture
def record_verdicts():
    def report(run):
        for path in sorted(run.glob("**/results/[0-9][0-9].json")):
            result = json.loads(path.read_text())
            if result.get("verdict") == "pass":
                continue
            print(path.relative_to(run), result.get("verdict"), result.get("deploy"))
            for suite, counts in result.get("suites", {}).items():
                if counts.get("failed") or counts.get("skipped"):
                    print(suite, counts.get("failed"), counts.get("skipped"),
                          str(counts.get("failures", [])[:2])[:800])
    return report
