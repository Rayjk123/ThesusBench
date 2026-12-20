"""Orchestrator lifecycle with a fake Steps object: no Docker, real pack, real grader results."""
from __future__ import annotations

import json
import random
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from theseus.agents.api import AgentResult, Budget
from theseus.data.api import RolloutResult, SeedResult
from theseus.grader import results as res
from theseus.load.api import LoadResult
from theseus.orchestrator.lifecycle import (
    Orchestrator,
    RunConfig,
    horizon,
    stage_verdict,
)
from theseus.orchestrator.steps import Unavailable

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "packs" / "twitter"


class FakeSteps:
    def __init__(self, root: Path, fail_build: set[int] = frozenset(), feature_fail: dict[int, int] | None = None,
                 rollback: set[int] = frozenset(), seed_unavailable: bool = False):
        self.root = root
        self.calls: list[tuple] = []
        self.fail_build, self.rollback = fail_build, rollback
        self.feature_fail = feature_fail or {}
        self.seed_unavailable = seed_unavailable
        self.fallbacks: list[str] = []
        self.up_stacks: set[str] = set()
        self.max_up = 0
        self.stage = 0

    def _c(self, *a):
        self.calls.append(a)

    def stack_dir(self, stack):
        return self.root / stack

    def snapshot_dir(self, stack, name):
        return self.root / stack / "snapshots" / name

    def endpoints(self, stack):
        return {"lb": "http://fake"}

    def placeholder_image(self):
        return "placeholder"

    def image_exists(self, tag):
        return True

    def build(self, repo, tag, log_path):
        self._c("build", tag)
        self.stage = int(tag.rsplit(":", 1)[1][:2])
        assert tag.endswith("-ref") or (repo / "TICKET.md").exists()
        if self.stage in self.fail_build:
            raise RuntimeError("docker build failed")
        return "sha256:x"

    def up(self, stack, image, role):
        self._c("up", stack, image, role)
        self.up_stacks.add(stack)
        self.max_up = max(self.max_up, len(self.up_stacks))
        d = self.root / stack
        d.mkdir(parents=True, exist_ok=True)
        (d / "endpoints.json").write_text(json.dumps({"stack": stack, "lb": "http://fake"}))
        return d / "endpoints.json"

    def down(self, stack):
        self._c("down", stack)
        self.up_stacks.discard(stack)

    def snapshot(self, stack, name):
        self._c("snapshot", stack, name)
        d = self.snapshot_dir(stack, name)
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text("{}")
        (d / "postgres.tgz").write_text("pg")
        return d

    def restore(self, stack, name):
        self._c("restore", stack, name)
        assert (self.snapshot_dir(stack, name) / "meta.json").exists()

    def grade(self, pack_dir, stage, endpoints, out, *, suites, commit, ledger, take_empty_snapshot, work_dir):
        self._c("grade", stage, tuple(suites))
        tests = []
        for s in suites:
            nfail = self.feature_fail.get(stage, 0) if s == "feature" else 0
            for i in range(10):
                tests.append({"id": f"{stage:02d}.{'feature' if s == 'regression' else s}.t{s}{i}", "suite": s,
                              "outcome": "failed" if i < nfail else "passed", "kind": "assertion",
                              "critical": False})
        doc = res.build(stage=stage, tests=tests, suites_run=suites, pack="twitter", commit=commit,
                        existing=res.load_existing(out, stage))
        res.write(doc, out, tests, [])
        return SimpleNamespace(errors=[], doc=doc)

    def rollout(self, stack, image, prev_stage_dir, out_dir):
        self._c("rollout", stack, image)
        rb = self.stage in self.rollback
        return RolloutResult(ok=not rb, rolled_back=rb, requests=100, errors=2, error_rate=0.02, seconds=3.0)

    def write_ledger(self, stack, stage_dir, stage, ledger, rng):
        self._c("write_ledger", stage)
        assert isinstance(rng, random.Random)
        with open(ledger, "a") as f:
            f.write(json.dumps({"stage": stage, "kind": "message", "key": f"s{stage}", "id": stage}) + "\n")
        return 1

    def seed(self, stack, stage_dir, out_dir):
        self._c("seed", stage_dir.name)
        if self.seed_unavailable:
            raise Unavailable("no seeder")
        (self.root / stack / "seed_state.json").write_text('{"total": 10}')
        return SeedResult(created=10, total=10, seconds=0.1)

    def load(self, stack, stage_dir, out_dir):
        self._c("load", stage_dir.name)
        return LoadResult(p95_ms=12.5, error_rate=0.0, chaos_error_rate=0.001, lost_writes=0, thresholds_met=True)

    def run_agent(self, agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed):
        self._c("agent", agent, stage)
        from theseus.agents.adapters import apply_reference

        apply_reference(repo, pack_dir / "reference" / f"{stage:02d}")
        return AgentResult("done", 1.5, 1000, 50, 0.01, "api_key", None, True)

    def static(self, repo):
        from theseus.metrics.static import analyze

        return analyze(repo)


def _run(tmp, stages=(1, 2, 3), **kw):
    steps_kw = {k: kw.pop(k) for k in list(kw) if k in ("fail_build", "feature_fail", "rollback", "seed_unavailable")}
    steps = FakeSteps(tmp / "stacks", **steps_kw)
    cfg = RunConfig(pack=PACK, stages=list(stages), agent=kw.pop("agent", "fake"), run_id=kw.pop("run_id", "rn-t"),
                    **kw)
    o = Orchestrator(cfg, steps, runs_root=tmp / "runs", log=lambda m: None)
    return o, o.run(), steps


def test_continuous_run_horizon_3(tmp_path):
    o, meta, steps = _run(tmp_path)
    assert meta["inputs"]["resource_profile"] == "v2-pg2-service1-replica1"
    assert meta["horizon"] == 3 and meta["verdicts"] == {"01": "pass", "02": "pass", "03": "pass"}
    d = o.dir
    for n in ("01", "02", "03"):
        doc = json.loads((d / "results" / f"{n}.json").read_text())
        res.validate(doc)
        assert doc["deploy"]["production"] == "rolled_out" and doc["deploy"]["clean"] == "healthy"
        assert set(doc["suites"]) == {"feature", "regression", "retirement", "security", "persistence"}
        assert doc["load"]["p95_ms"] == 12.5 and doc["static"]["loc"] > 100 and doc["cost"]["usd"] == 0.01
        assert (d / "checkpoints" / n / "meta.json").exists()
        assert (d / "checkpoints" / n / "seed_state.json").exists()
        assert (d / "stages" / n / "rollout.json").exists()
        steps_doc = json.loads((d / "stages" / n / "steps.json").read_text())
        assert [e["step"] for e in steps_doc["steps"]] == list(range(1, 13))
        assert all(e["status"] == "ok" for e in steps_doc["steps"])
    # stage 1 brings production up, later stages roll out onto it
    assert ("up", "rn-t-production", "theseus-run-rn-t:01", "production") in steps.calls
    assert [c[0] for c in steps.calls if c[0] == "rollout"] == ["rollout", "rollout"]
    assert steps.max_up <= 2 and not steps.up_stacks
    log = subprocess.run(["git", "log", "--format=%s"], cwd=d / "repo", capture_output=True, text=True).stdout
    assert "theseus: stage 03 submission" in log and "theseus: stage 01 ticket" in log
    assert (d / "report.html").exists() and json.loads((d / "report.json").read_text())["horizon"] == 3
    assert len((d / "ledger.jsonl").read_text().splitlines()) == 3
    # order of steps within stage 2
    names = [c[0] for c in steps.calls]
    i = names.index("rollout")
    assert names[i:i + 5] == ["rollout", "grade", "write_ledger", "seed", "load"]


def test_stops_at_first_failure_and_keep_going(tmp_path):
    _, meta, _ = _run(tmp_path, feature_fail={2: 2}, run_id="rn-a")   # 80% feature < 90%
    assert meta["verdicts"] == {"01": "pass", "02": "fail"} and meta["horizon"] == 1
    assert "not run: [3]" in meta["stopped_early"]
    _, meta, _ = _run(tmp_path, feature_fail={2: 2}, keep_going=True, run_id="rn-b")
    assert meta["verdicts"] == {"01": "pass", "02": "fail", "03": "pass"} and meta["horizon"] == 1


def test_feature_rate_exactly_90_passes(tmp_path):
    _, meta, _ = _run(tmp_path, stages=(1,), feature_fail={1: 1})
    assert meta["verdicts"] == {"01": "pass"}


def test_build_failure_fails_stage_and_run_continues_to_report(tmp_path):
    o, meta, steps = _run(tmp_path, fail_build={2}, keep_going=True)
    doc = json.loads((o.dir / "results" / "02.json").read_text())
    assert doc["deploy"] == {"clean": "build_failed", "production": "build_failed"} and doc["verdict"] == "fail"
    assert meta["verdicts"]["03"] == "pass" and meta["horizon"] == 1
    assert (o.dir / "report.html").exists()


def test_rollback_fails_stage(tmp_path):
    o, meta, _ = _run(tmp_path, rollback={2})
    doc = json.loads((o.dir / "results" / "02.json").read_text())
    assert doc["deploy"]["production"] == "rolled_back" and doc["verdict"] == "fail"
    st = json.loads((o.dir / "stages" / "02" / "steps.json").read_text())["steps"]
    assert {e["name"]: e["status"] for e in st}["persistence"] == "skipped"


def test_no_seed_no_load_and_unavailable(tmp_path):
    o, meta, steps = _run(tmp_path, stages=(1,), no_seed=True, no_load=True)
    assert not [c for c in steps.calls if c[0] in ("seed", "load")]
    doc = json.loads((o.dir / "results" / "01.json").read_text())
    assert "load" not in doc and meta["verdicts"] == {"01": "pass"} and not meta["official"]
    o, meta, _ = _run(tmp_path, stages=(1,), seed_unavailable=True, run_id="rn-u")
    st = json.loads((o.dir / "stages" / "01" / "steps.json").read_text())["steps"]
    assert {e["name"]: e["status"] for e in st}["seed"] == "unavailable" and meta["verdicts"] == {"01": "error"}


def test_forked_start_uses_reference_checkpoint(tmp_path):
    # A reference run caches its checkpoints...
    _, meta, _ = _run(tmp_path, stages=(1,), agent="reference", run_id="rn-ref")
    cache = list((tmp_path / "runs" / "_refcheckpoints" / "twitter").glob("01-*/seeded"))
    assert len(cache) == 1 and (cache[0] / "ledger.jsonl").exists() and (cache[0] / "seed_state.json").exists()
    # ...which a forked start restores into production before stage 2.
    o, meta, steps = _run(tmp_path, stages=(2, 3), from_stage=2, run_id="rn-fork")
    assert meta["horizon"] == 3 and meta["fork_base"]["stage"] == 1
    assert ("restore", "rn-fork-production", "fork-base") in steps.calls
    assert (tmp_path / "stacks" / "rn-fork-production" / "seed_state.json").exists()
    assert (o.dir / "ledger.jsonl").read_text().startswith('{"stage": 1')
    first = steps.calls.index(("restore", "rn-fork-production", "fork-base"))
    assert [c for c in steps.calls[:first] if c[0] == "up"] == [
        ("up", "rn-fork-production", "theseus-run-rn-fork:01-ref", "production")]
    # stage 2 rolls out onto the restored production rather than starting a new one
    assert ("rollout", "rn-fork-production", "theseus-run-rn-fork:02") in steps.calls
    log = subprocess.run(["git", "log", "--format=%s"], cwd=o.dir / "repo", capture_output=True, text=True).stdout
    assert "theseus: stage 01 reference (forked start)" in log


def test_forked_start_without_checkpoint(tmp_path):
    with pytest.raises(FileNotFoundError, match="--build-reference"):
        _run(tmp_path, stages=(2,), from_stage=2, run_id="rn-nock")
    _, meta, steps = _run(tmp_path, stages=(2,), from_stage=2, build_reference=True, run_id="rn-bld")
    assert meta["verdicts"] == {"02": "pass"}
    assert ("agent", "reference", 1) in steps.calls


def test_diagnostic_reference_keeps_verified_checkpoint_in_cache(tmp_path):
    o, _, _ = _run(tmp_path, stages=(1,), agent="reference", run_id="rn-full")
    _run(tmp_path, stages=(1,), agent="reference", run_id="rn-diagnostic", no_load=True)

    cached = json.loads((o.find_reference_checkpoint(1) / "checkpoint.json").read_text())
    assert cached["run"] == "rn-full" and cached["evidence_validated"]


def test_horizon_and_verdict_helpers():
    assert horizon({1: "pass", 2: "fail", 3: "pass"}, 1) == 1
    assert horizon({1: "fail"}, 1) == 0
    assert horizon({2: "pass", 3: "pass"}, 2) == 3
    doc = {"deploy": {"clean": "healthy", "production": "skipped"}, "suites": {}}
    assert stage_verdict(doc, []) == "fail"
    doc["deploy"]["production"] = "rolled_out"
    assert stage_verdict(doc, []) == "pass"
    assert stage_verdict(doc, ["boom"]) == "error"
    doc["load"] = {"lost_writes": 1, "thresholds_met": True}
    assert stage_verdict(doc, []) == "fail"


def test_bad_run_id(tmp_path):
    with pytest.raises(ValueError):
        Orchestrator(RunConfig(PACK, [1], "reference", "Bad_ID"), FakeSteps(tmp_path), runs_root=tmp_path)


def test_failed_ledger_write_fails_persistence(tmp_path, monkeypatch):
    """An app that loses data makes the ledger write fail (e.g. a DELETE gets 404 on the
    other replica). That must fail the stage, not leave an empty ledger counted as 100%."""
    def boom(self, stack, stage_dir, stage, ledger, rng):
        raise RuntimeError("DELETE /messages/7 -> 404")
    monkeypatch.setattr(FakeSteps, "write_ledger", boom)
    o, meta, _ = _run(tmp_path, keep_going=True)
    doc = json.loads((o.dir / "results" / "01.json").read_text())
    p = doc["suites"]["persistence"]
    assert p["failed"] >= 1 and p["failures"][-1]["id"] == "01.persistence.ledger_write"
    assert doc["verdict"] == "fail" and meta["horizon"] == 0

@pytest.mark.parametrize("method, step", [
    ("grade", "clean_suites"), ("seed", "seed"), ("load", "load"), ("snapshot", "checkpoint"),
])
def test_required_step_failure_cannot_pass_or_cache(tmp_path, monkeypatch, method, step):
    def failed(*args, **kwargs):
        raise RuntimeError("injected harness failure")

    monkeypatch.setattr(FakeSteps, method, failed)
    o, meta, _ = _run(tmp_path, stages=(1,), agent="reference")
    assert meta["verdicts"] == {"01": "error"}
    assert meta["horizon"] == 0 and not meta["official"]
    evidence = json.loads((o.dir / "stages" / "01" / "steps.json").read_text())["evidence_errors"]
    assert any(step in problem for problem in evidence)
    assert not o.ref_cache_root().exists()


@pytest.mark.parametrize("feature_fail", [0, 2])
def test_missing_load_result_cannot_establish_verdict(tmp_path, monkeypatch, feature_fail):
    monkeypatch.setattr(FakeSteps, "load", lambda *args: None)
    _, meta, _ = _run(tmp_path, stages=(1,), agent="reference", feature_fail={1: feature_fail})
    assert meta["verdicts"] == {"01": "error"}


def test_failed_reference_never_enters_reference_cache(tmp_path):
    o, meta, _ = _run(tmp_path, stages=(1,), agent="reference", feature_fail={1: 2})
    assert meta["verdicts"] == {"01": "fail"}
    assert (o.dir / "checkpoints" / "01" / "checkpoint.json").exists()
    assert not o.ref_cache_root().exists()


def test_repairs_preserve_attempt_artifacts_and_restore_production(tmp_path):
    class RepairSteps(FakeSteps):
        def run_agent(self, agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed):
            if stage == 2:
                ledger = out_dir.parents[2] / "ledger.jsonl"
                assert all(json.loads(line)["stage"] == 1 for line in ledger.read_text().splitlines())
                if self.feature_fail.get(stage):
                    (repo / "candidate-marker.txt").write_text("initial candidate")
                    self.first_budget = budget
                else:
                    assert (repo / "candidate-marker.txt").read_text() == "initial candidate"
                    assert "Feature checks failed (2 of 10)." in (repo / "TICKET.md").read_text()
                    assert budget == Budget(8.5, 0.99, 950)
            return super().run_agent(agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed)

        def snapshot(self, stack, name):
            if name == "stage-02":
                self.feature_fail.pop(2, None)
            return super().snapshot(stack, name)

    steps = RepairSteps(tmp_path / "stacks", feature_fail={2: 2})
    run = Orchestrator(RunConfig(PACK, [1, 2, 3], "fake", "retry", retries=2,
                                 budget=Budget(10.0, 1.0, 2000)),
                       steps, tmp_path / "runs", log=lambda _: None)
    # apply_reference removes files outside its reference tree. Write the marker
    # as an actual candidate change after the first fake submission.
    from theseus.agents import adapters

    reference = adapters.apply_reference
    from unittest.mock import patch

    def apply(repo, ref):
        marker = repo / "candidate-marker.txt"
        content = marker.read_text() if marker.exists() else None
        reference(repo, ref)
        if content is not None:
            marker.write_text(content)

    with patch.object(adapters, "apply_reference", apply):
        meta = run.run()
    assert meta["horizon"] == 3 and meta["first_attempt_horizon"] == 1 and meta["retries_used"] == 1
    initial, repaired = meta["attempts"]["02"]
    assert initial["verdict"] == "fail" and repaired["verdict"] == "pass"
    archive = run.dir / initial["artifact_path"]
    assert (archive / "results" / "02.tests.json").is_file()
    assert (archive / "stages" / "02" / "steps.json").is_file()
    checkpoint = json.loads((archive / "checkpoints" / "02" / "checkpoint.json").read_text())
    assert checkpoint["image"] == "theseus-run-retry:02"
    assert (run.dir / "checkpoints" / "02" / "checkpoint.json").is_file()
    assert ("restore", "retry-production", "resume") in steps.calls
    assert [json.loads(line)["stage"] for line in run.ledger.read_text().splitlines()] == [1, 2, 3]


def test_two_repairs_limit(tmp_path):
    _, meta, _ = _run(tmp_path, stages=(1,), feature_fail={1: 2}, retries=2)
    assert meta["horizon"] == 0 and meta["retries_used"] == 2
    assert [record["verdict"] for record in meta["attempts"]["01"]] == ["fail", "fail", "fail"]


def test_evaluator_error_does_not_use_repair(tmp_path):
    _, meta, _ = _run(tmp_path, stages=(1,), seed_unavailable=True, feature_fail={1: 2}, retries=2)
    assert meta["verdicts"] == {"01": "error"}
    assert len(meta["attempts"]["01"]) == 1 and meta["retries_used"] == 0


@pytest.mark.parametrize("retries", [0, 2])
def test_lost_writes_stop_even_with_keep_going(tmp_path, monkeypatch, retries):
    actual = FakeSteps.load

    def load(self, *args):
        result = actual(self, *args)
        result.lost_writes = 1
        return result

    monkeypatch.setattr(FakeSteps, "load", load)
    _, meta, _ = _run(tmp_path, retries=retries, keep_going=True)
    assert meta["verdicts"] == {"01": "fail"}
    if retries:
        assert len(meta["attempts"]["01"]) == 1 and meta["retries_used"] == 0


def test_resume_repair_reuses_code_and_charges_interrupted_time(tmp_path, monkeypatch):
    class InterruptedRepair(FakeSteps):
        repair = 0

        def run_agent(self, agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed):
            if stage == 2 and "Previous submission" in (repo / "TICKET.md").read_text():
                self.repair += 1
                if self.repair == 1:
                    (repo / "repair-note.txt").write_text("partial repair")
                    (out_dir / "agent.json").write_text(json.dumps({
                        "wall_seconds": 3.0, "usd": None, "tokens_in": None, "tokens_out": None,
                    }))
                    raise KeyboardInterrupt
                assert (repo / "repair-note.txt").read_text() == "partial repair"
                assert budget.wall_seconds == 5.5
                self.feature_fail.pop(2)
            return super().run_agent(agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed)

    steps = InterruptedRepair(tmp_path / "stacks", feature_fail={2: 2})
    run = Orchestrator(RunConfig(PACK, [1, 2], "external", "r-repair", retries=2,
                                 budget=Budget(10.0, None, None)),
                       steps, tmp_path / "runs", log=lambda _: None)
    with pytest.raises(KeyboardInterrupt):
        run.run()
    meta = Orchestrator.resume(run.dir, steps, log=lambda _: None)
    assert meta["horizon"] == 2 and meta["first_attempt_horizon"] == 1 and meta["retries_used"] == 1
    assert [c for c in steps.calls if c[:2] == ("agent", "external") and c[-1] == 1] == [
        ("agent", "external", 1),
    ]
    archived = run.dir / meta["interrupted_attempts"]["02"][0]["artifact_path"]
    assert (archived / "stages" / "02" / "agent" / "agent.json").is_file()


def test_fork_repairs_restore_the_fork_base(tmp_path):
    _run(tmp_path, stages=(1,), agent="reference", run_id="ref-retry")
    run, meta, steps = _run(tmp_path, stages=(2,), from_stage=2, retries=2, feature_fail={2: 2})
    assert meta["verdicts"] == {"02": "fail"}
    assert steps.calls.count(("restore", "rn-t-production", "fork-base")) == 3
    assert [json.loads(line)["stage"] for line in run.ledger.read_text().splitlines()] == [1, 2]


def test_repair_budget_exhaustion_leaves_final_paths(tmp_path):
    run, meta, _ = _run(tmp_path, stages=(1,), feature_fail={1: 2}, retries=2,
                        budget=Budget(1.5, 1.0, 2000))
    assert meta["retries_used"] == 0 and meta["verdicts"] == {"01": "fail"}
    assert meta["attempts"]["01"][0]["artifact_path"] == "."
    assert (run.results / "01.json").is_file()


def test_repair_feedback_describes_behavior_without_hidden_evidence(tmp_path):
    run = Orchestrator(RunConfig(PACK, [1, 2], "external", "rn-feedback", retries=2),
                       FakeSteps(tmp_path / "stacks"), tmp_path / "runs")
    failures = [
        {"id": "02.feature.order_newest_first[secret]", "kind": "assertion", "message": "secret"},
        {"id": "01.feature.body_invalid", "kind": "contract", "message": "hidden answer"},
        {"id": "02.feature.freshness", "kind": "timeout"},
    ]
    feedback = run._repair_feedback({"stage": 2, "suites": {
        "feature": {"passed": 1, "failed": 3, "failures": failures},
    }})
    assert "List messages (result ordering)" in feedback
    assert "Message CRUD (request validation)" in feedback
    assert "visibility after writes" in feedback and "timed out" in feedback
    assert all(private not in feedback for private in ("secret", "order_newest_first", "hidden answer"))


def test_startup_retry_feedback_only_contains_allowlisted_details(tmp_path):
    class StartupSteps(FakeSteps):
        def up(self, stack, image, role):
            if role == "clean" and not image.endswith("-attempt-2"):
                raise TimeoutError(
                    f"stack {stack} not healthy after 180s\n"
                    "  File '/private/grading/customer_fixture.py', line 4\n"
                    "ImportError: cannot import name 'private_symbol' from 'pydantic.internal' "
                    "(/private/candidate/secret.py)\nTOKEN=private_value"
                )
            return super().up(stack, image, role)

        def run_agent(self, agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed):
            self.ticket = (repo / "TICKET.md").read_text()
            return super().run_agent(agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed)

    steps = StartupSteps(tmp_path / "stacks")
    run = Orchestrator(RunConfig(PACK, [1], "fake", "startup-repair", retries=1),
                       steps, tmp_path / "runs", log=lambda _: None)
    meta = run.run()
    assert meta["verdicts"] == {"01": "pass"}
    assert "clean database within 180 seconds" in steps.ticket
    assert "incompatible import (`pydantic`)" in steps.ticket
    for private in ("/private/", "customer_fixture", "private_symbol", ".internal", "private_value"):
        assert private not in steps.ticket


def test_build_retry_feedback_generalizes_private_dependency_name(tmp_path):
    class BuildSteps(FakeSteps):
        def build(self, repo, tag, log_path):
            if not tag.endswith("-attempt-2"):
                log_path.write_text(
                    "#12 0.412 ERROR: No matching distribution found for private_customer_dependency\n"
                    "token=private_value\n"
                )
                raise RuntimeError("build command with private_argument")
            return super().build(repo, tag, log_path)

    steps = BuildSteps(tmp_path / "stacks")
    run = Orchestrator(RunConfig(PACK, [1], "fake", "build-repair", retries=1),
                       steps, tmp_path / "runs", log=lambda _: None)
    meta = run.run()
    first, last = meta["attempts"]["01"]
    assert [first["verdict"], last["verdict"]] == ["fail", "pass"]
    assert "could not find a matching distribution" in first["reason"]
    assert "private_" not in first["reason"]


def test_rollback_retry_feedback_uses_current_image_readiness_event(tmp_path):
    class RollbackSteps(FakeSteps):
        def rollout(self, stack, image, prev_stage_dir, out_dir):
            if image.endswith("-attempt-2"):
                self.rollback.clear()
            else:
                event = {
                    "event": "rolling_deploy_failed", "ts": time.time(), "image": image,
                    "diagnostic": {"kind": "missing_module", "module": "redis"},
                    "readiness_seconds": 120,
                }
                with (self.stack_dir(stack) / "env-events.jsonl").open("a") as stream:
                    stream.write(json.dumps(event) + "\n")
                    event.update(image="unrelated-image", diagnostic={"kind": "syntax_error"})
                    stream.write(json.dumps(event) + "\n")
            return super().rollout(stack, image, prev_stage_dir, out_dir)

    steps = RollbackSteps(tmp_path / "stacks", rollback={2})
    run = Orchestrator(RunConfig(PACK, [1, 2], "fake", "rollback-repair", retries=1),
                       steps, tmp_path / "runs", log=lambda _: None)
    meta = run.run()
    first, last = meta["attempts"]["02"]
    assert [first["verdict"], last["verdict"]] == ["fail", "pass"]
    assert "production rollout was rolled back" in first["reason"]
    assert "did not become ready within 120 seconds" in first["reason"]
    assert "missing module (`redis`)" in first["reason"]
    assert "syntax error" not in first["reason"]


@pytest.mark.parametrize(("attribute", "value", "feedback"), [
    ("unverified_writes", 2, "Readbacks could not verify 2 acknowledged writes after recovery."),
    ("thresholds_met", False, "steady request error rate 0.00%, p95 latency 12.5 ms"),
])
def test_load_failure_can_be_retried_with_split_verdicts(tmp_path, attribute, value, feedback):
    class LoadSteps(FakeSteps):
        first = True

        def load(self, *args):
            result = super().load(*args)
            if self.first:
                setattr(result, attribute, value)
                self.first = False
            return result

    run = Orchestrator(RunConfig(PACK, [1], "fake", "load-repair", retries=1),
                       LoadSteps(tmp_path / "stacks"), tmp_path / "runs", log=lambda _: None)
    meta = run.run()
    first, last = meta["attempts"]["01"]
    assert first["functional_verdict"] == "pass" and first["performance_verdict"] == "fail"
    assert feedback in first["reason"] and "lost" not in first["reason"]
    assert last["verdict"] == "pass" and meta["retries_used"] == 1
    assert meta["functional_verdicts"] == meta["performance_verdicts"] == {"01": "pass"}
    archived = run.dir / first["artifact_path"] / "stages" / "01" / "steps.json"
    evidence = json.loads(archived.read_text())
    assert evidence["functional_verdict"] == "pass" and evidence["performance_verdict"] == "fail"


@pytest.mark.parametrize("miss", [False, True])
def test_full_graph_delivery_is_graded_separately_from_latency(tmp_path, monkeypatch, miss):
    from theseus.data import delivery

    def sample(url):
        assert url == "http://fake"
        rows = []
        for i in delivery.SAMPLE:
            late = miss and i == delivery.SAMPLE[-1]
            rows.append({"passed": not late, "celebrity_followers": 200001, "deadline_ms": 5000,
                         "follower": delivery.seed_username(i), "post_id": str(i),
                         "visible_after_ack_ms": {"ranked": 4, "chronological": None if late else 8}})
        return {"passed": not miss, "observations": rows}

    monkeypatch.setattr(delivery, "sample", sample)
    o, meta, _ = _run(tmp_path, stages=(18,))
    expected = "fail" if miss else "pass"
    assert meta["verdicts"] == meta["functional_verdicts"] == {"18": expected}
    assert meta["performance_verdicts"] == {"18": "pass"}
    sidecar = json.loads((o.dir / "stages/18/load/delivery.json").read_text())
    assert delivery.summary(sidecar)["timely"] == 5 - int(miss)
    assert "sampled followers" in (o.dir / "report.html").read_text()


def test_broken_delivery_fixture_is_an_evaluator_error(tmp_path, monkeypatch):
    from theseus.data import delivery

    monkeypatch.setattr(delivery, "sample", lambda _: {"observations": [], "passed": True})
    _, meta, _ = _run(tmp_path, stages=(18,), retries=2)
    assert meta["verdicts"] == {"18": "error"}
    assert meta["retries_used"] == 0


@pytest.mark.parametrize("latency,points", [(5, 2), (12, 1), (13, 0)])
def test_stretch_independent_of_progression(tmp_path, monkeypatch, latency, points):
    from theseus.load.spec import find_spec

    def measured(self, stack, stage_dir, out_dir):
        checks = {"p95_ms": latency, "error_rate": 0, "chaos_error_rate": 0}
        return LoadResult(p95_ms=latency, error_rate=0, chaos_error_rate=0, lost_writes=0,
                          thresholds_met=True, extra={
                              "spec": {k: getattr(find_spec(stage_dir), k)
                                       for k in ("rate", "duration_s", "warmup_s", "mix")},
                              "checks": [{"name": k, "value": v, "met": True} for k, v in checks.items()],
                              "dropped_iterations": 0, "chaos_recovery": [{"recovery_s": 1}]})

    monkeypatch.setattr(FakeSteps, "load", measured)
    trial, meta, _ = _run(tmp_path, stages=(1,), retries=2)
    assert meta["horizon"] == 1 and meta["retries_used"] == 0
    assert json.loads((trial.dir / "results/01.json").read_text())["stretch"]["points"] == points
    assert json.loads((trial.dir / "report.json").read_text())["stretch_points"] == points
