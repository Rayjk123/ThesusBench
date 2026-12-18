"""Run a faulty Feed deployment, then repair it against the saved Messages checkpoint."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from theseus.agents.adapters import apply_reference
from theseus.agents.api import AgentResult
from theseus.orchestrator.lifecycle import Orchestrator, RunConfig
from theseus.orchestrator.steps import Steps


@pytest.mark.docker
@pytest.mark.skipif(os.environ.get("THESEUS_DOCKER_TESTS") != "1", reason="needs Docker")
def test_repair_after_live_rollout(record_verdicts):
    submitted = []

    class Candidate(Steps):
        def run_agent(self, agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed):
            submitted.append(stage)
            app = repo / "app.py"
            if submitted == [1, 2, 2]:
                assert "List messages (result ordering)" in (repo / "TICKET.md").read_text()
                assert "items = []  # broken feed" in app.read_text()
                app.write_text(app.read_text().replace("items = []  # broken feed",
                                                       "items = await run_in_threadpool(db_list, limit)"))
            else:
                apply_reference(repo, pack_dir / "reference" / f"{stage:02d}")
                if stage == 2:
                    app.write_text(app.read_text().replace("items = await run_in_threadpool(db_list, limit)",
                                                           "items = []  # broken feed"))
            return AgentResult("done", 1, 0, 0, 0, None, None, False)

    config = RunConfig(pack=Path(__file__).resolve().parents[2] / "packs/twitter",
                       stages=[1, 2], agent="external", run_id=f"rn-repair-{uuid4().hex[:8]}",
                       retries=2, no_load=True, no_seed=True)
    trial = Orchestrator(config, steps=Candidate())
    meta = trial.run()
    record_verdicts(trial.dir)
    assert submitted == [1, 2, 2]
    assert (meta["first_attempt_horizon"], meta["horizon"], meta["retries_used"]) == (1, 2, 1)
    assert [a["verdict"] for a in meta["attempts"]["02"]] == ["fail", "pass"]
    failed = trial.dir / "attempts/02/01"
    assert json.loads((failed / "results/02.json").read_text())["verdict"] == "fail"
    assert json.loads((failed / "stages/02/rollout.json").read_text())["ok"]
    assert (trial.dir / "checkpoints/01/checkpoint.json").is_file()
    result = json.loads((trial.dir / "results/02.json").read_text())
    assert result["suites"]["persistence"]["passed"] > 0
    assert (trial.dir / "report.html").is_file()
