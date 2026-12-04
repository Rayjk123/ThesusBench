"""`theseus run --resume` with the orchestrator's fake steps (no Docker)."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.run.test_orchestrator import PACK, FakeSteps
from theseus.orchestrator.lifecycle import Orchestrator, RunConfig


class Killed(BaseException):
    """Stands in for SIGKILL: nothing after it should matter (run.json is reset below)."""


class KillableSteps(FakeSteps):
    def __init__(self, *a, kill_at=None, **kw):
        super().__init__(*a, **kw)
        self.kill_at = kill_at
        self.images: set[str] = set()

    def build(self, repo, tag, log_path):
        self.images.add(tag)
        return super().build(repo, tag, log_path)

    def image_exists(self, tag):
        return tag in self.images

    def grade(self, pack_dir, stage, endpoints, out, **kw):
        if self.kill_at == (stage, tuple(kw["suites"])):
            self.kill_at = None
            raise Killed()
        return super().grade(pack_dir, stage, endpoints, out, **kw)


def _killed_run(tmp, kill_at, *, pack=PACK, agent="fake", **kw):
    steps = KillableSteps(tmp / "stacks", kill_at=kill_at)
    cfg = RunConfig(pack=pack, stages=[1, 2, 3], agent=agent, run_id="rn-k", **kw)
    o = Orchestrator(cfg, steps, runs_root=tmp / "runs", log=lambda m: None)
    with pytest.raises(Killed):
        o.run()
    meta = json.loads((o.dir / "run.json").read_text())
    meta["finished"] = None                     # a SIGKILL never gets to write this
    (o.dir / "run.json").write_text(json.dumps(meta))
    return o, steps


def test_resume_after_kill_in_stage_2(tmp_path):
    o, steps = _killed_run(tmp_path, (2, ("persistence",)))
    ledger_before = (o.dir / "ledger.jsonl").read_text()
    assert (o.dir / "stages" / "02" / "steps.json").exists()
    steps.calls.clear()
    steps.images.clear()                        # forces the stage-1 image to be rebuilt
    meta = Orchestrator.resume(o.dir, steps, log=lambda m: None)
    assert meta["verdicts"] == {"01": "pass", "02": "pass", "03": "pass"} and meta["horizon"] == 3
    assert meta["resumed"][0]["from_stage"] == 2 and meta["finished"]
    names = [c[0] for c in steps.calls]
    # stray stacks first, then production back from checkpoint 01 on the rebuilt stage-1 image
    assert names[:3] == ["down", "down", "down"]
    assert ("build", "theseus-run-rn-k:01") in steps.calls
    assert ("restore", "rn-k-production", "resume") in steps.calls
    assert ("up", "rn-k-production", "theseus-run-rn-k:01", "production") in steps.calls
    # stage 1 was not re-run; stage 2 started over from its ticket
    assert not any(c[0] == "agent" and c[2] == 1 for c in steps.calls)
    assert ledger_before.count("\n") == 1 and len((o.dir / "ledger.jsonl").read_text().splitlines()) == 3
    log = subprocess.run(["git", "log", "--format=%s"], cwd=o.dir / "repo", capture_output=True, text=True).stdout
    assert log.count("theseus: stage 02 ticket") == 1 and "theseus: stage 03 submission" in log
    assert not steps.up_stacks and (o.dir / "report.html").exists()


def test_resume_before_any_stage_starts_over(tmp_path):
    o, steps = _killed_run(tmp_path, (1, ("feature", "regression", "retirement", "security")))
    meta = Orchestrator.resume(o.dir, steps, log=lambda m: None)
    assert meta["horizon"] == 3 and meta["resumed"][0]["from_stage"] == 1


def test_resume_rejects_changed_pack_before_touching_stacks(tmp_path):
    pack = shutil.copytree(PACK, tmp_path / "pack")
    o, steps = _killed_run(tmp_path, (2, ("persistence",)), pack=pack)
    (pack / "new-input.txt").write_text("untracked pack input\n")
    steps.calls.clear()

    with pytest.raises(RuntimeError, match="Run inputs changed"):
        Orchestrator.resume(o.dir, steps, log=lambda m: None)

    assert steps.calls == []


def test_legacy_reference_resume_keeps_its_checkpoints_unverified(tmp_path):
    o, steps = _killed_run(tmp_path, (2, ("persistence",)), agent="reference")
    path = o.dir / "run.json"
    meta = json.loads(path.read_text())
    del meta["inputs"]
    path.write_text(json.dumps(meta))

    resumed = Orchestrator.resume(o.dir, steps, log=lambda m: None)

    assert not resumed["official"] and resumed["horizon"] == 3
    checkpoint = json.loads((o.dir / "checkpoints/03/checkpoint.json").read_text())
    assert not checkpoint["evidence_validated"]


def test_finished_run_is_not_resumed(tmp_path):
    steps = KillableSteps(tmp_path / "stacks")
    o = Orchestrator(RunConfig(pack=PACK, stages=[1], agent="fake", run_id="rn-f"), steps,
                     runs_root=tmp_path / "runs", log=lambda m: None)
    o.run()
    with pytest.raises(RuntimeError, match="nothing to resume"):
        Orchestrator.resume(o.dir, steps, log=lambda m: None)


def test_interrupted_run_can_be_resumed(tmp_path):
    steps = KillableSteps(tmp_path / "stacks")
    steps.kill_at = (2, ("persistence",))
    o = Orchestrator(RunConfig(pack=PACK, stages=[1, 2], agent="fake", run_id="rn-i"), steps,
                     runs_root=tmp_path / "runs", log=lambda m: None)
    orig = steps.grade

    def grade(*a, **kw):
        try:
            return orig(*a, **kw)
        except Killed:
            raise KeyboardInterrupt("SIGTERM") from None
    steps.grade = grade
    with pytest.raises(KeyboardInterrupt):
        o.run()
    assert not steps.up_stacks                     # SIGTERM unwinds: stacks are down
    meta = Orchestrator.resume(o.dir, steps, log=lambda m: None)
    assert meta["verdicts"] == {"01": "pass", "02": "pass"}
