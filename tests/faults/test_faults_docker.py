"""Build spec layer 6, harness faults (V5), on real Docker through `theseus run`.

* broken Dockerfile: the stage fails cleanly (build_failed) and the run continues to the report;
* app never healthy: the clean stack is unhealthy, production rolls back to the previous image,
  the stage fails;
* harness killed mid-stage (SIGKILL of its whole process group, and SIGTERM): `theseus run
  --resume` continues from the last checkpoint and finishes the run.

Each leaves no container, network or volume of its run behind. Stacks are named
`vp-ft-<id>-*`. Run with `THESEUS_DOCKER_TESTS=1 uv run pytest tests/faults -m docker -s`.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from theseus.env import dockercli as d
from theseus.env.stack import runs_dir

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "packs" / "twitter"
pytestmark = pytest.mark.docker
THESEUS = str(Path(sys.executable).parent / "theseus")


def _rid(tag: str) -> str:
    return f"vp-ft-{tag}-{uuid.uuid4().hex[:4]}"


def _theseus(*args: str, timeout: float = 1800, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([THESEUS, *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=timeout, **kw)


def _containers(rid: str) -> list[str]:
    p = d.run(["ps", "-a", "--format", "{{.Names}}"], timeout=30)
    return [n for n in p.stdout.split() if n.startswith(rid + "-")]


def _leftovers(rid: str) -> dict[str, list[str]]:
    nets = d.run(["network", "ls", "--format", "{{.Name}}"], timeout=30).stdout.split()
    vols = d.run(["volume", "ls", "--format", "{{.Name}}"], timeout=30).stdout.split()
    return {"containers": _containers(rid), "networks": [n for n in nets if n.startswith(rid + "-")],
            "volumes": [v for v in vols if v.startswith(rid + "-")]}


def _assert_clean(rid: str) -> None:
    left = _leftovers(rid)
    assert left == {"containers": [], "networks": [], "volumes": []}, left


def _cleanup(rid: str) -> None:
    from theseus.orchestrator.steps import Steps

    for s in ("production", "working", "clean", "ref-production", "ref-clean"):
        try:
            Steps().down(f"{rid}-{s}")
        except Exception:  # noqa: BLE001
            pass
    d.run(["rmi", "-f", *[f"theseus-run-{rid}:{n:02d}" for n in (1, 2, 3)], f"theseus-run-{rid}:01-ref"],
          check=False, timeout=120)


def _pack_copy(tmp: Path, stage: str, dockerfile: str | None = None, cmd: str | None = None) -> Path:
    pack = tmp / "twitter"
    shutil.copytree(PACK, pack, ignore=shutil.ignore_patterns("__pycache__"))
    df = pack / "reference" / stage / "Dockerfile"
    if dockerfile is not None:
        df.write_text(dockerfile)
    if cmd is not None:
        lines = [ln for ln in df.read_text().splitlines() if not ln.startswith("CMD")]
        df.write_text("\n".join(lines + [cmd]) + "\n")
    return pack


def _json(p: Path):
    return json.loads(p.read_text())


def _steps(run: Path, n: int) -> dict[str, str]:
    return {e["name"]: e["status"] for e in _json(run / "stages" / f"{n:02d}" / "steps.json")["steps"]}


@pytest.fixture
def rid(request):
    r = _rid(request.node.name.split("_")[1][:6])
    yield r
    _cleanup(r)


def test_broken_dockerfile(tmp_path, rid):
    pack = _pack_copy(tmp_path, "01", dockerfile="FROM python:3.12-slim\nRUN echo broken && exit 3\n")
    p = _theseus("run", str(pack), "--stages", "1-2", "--agent", "reference", "--no-seed", "--no-load",
                 "--keep-going", "--run-id", rid)
    assert p.returncode == 1, p.stderr[-3000:]
    assert "Traceback" not in p.stderr, p.stderr[-3000:]
    run = runs_dir() / rid
    r1 = _json(run / "results" / "01.json")
    assert r1["deploy"] == {"clean": "build_failed", "production": "build_failed"} and r1["verdict"] == "fail"
    st = _steps(run, 1)
    assert st["build"] == "failed"
    assert all(st[s] == "skipped" for s in ("clean_stack", "clean_suites", "rollout", "persistence", "seed",
                                            "load", "checkpoint"))
    assert "exit 3" in (run / "stages" / "01" / "build.log").read_text() or "returned a non-zero" in \
        (run / "stages" / "01" / "build.log").read_text()
    # the run went on: stage 2 deployed production for the first time and passed
    assert _json(run / "results" / "02.json")["verdict"] == "pass"
    meta = _json(run / "run.json")
    assert meta["verdicts"] == {"01": "fail", "02": "pass"} and meta["horizon"] == 0 and meta["finished"]
    assert (run / "report.html").exists() and (run / "report.json").exists()
    _assert_clean(rid)


def test_app_never_healthy(tmp_path, rid):
    """Forked start from the stage-1 reference checkpoint (made with --build-reference if the
    cache doesn't have it); stage 2's app starts but never answers /healthz."""
    pack = _pack_copy(tmp_path, "02", cmd='CMD ["sleep", "infinity"]')
    t0 = time.monotonic()
    p = _theseus("run", str(pack), "--from", "2", "--stages", "2", "--agent", "reference", "--no-seed",
                 "--no-load", "--build-reference", "--run-id", rid)
    assert p.returncode == 1, p.stderr[-3000:]
    assert "Traceback" not in p.stderr, p.stderr[-3000:]
    run = runs_dir() / rid
    r2 = _json(run / "results" / "02.json")
    assert r2["deploy"]["clean"] == "unhealthy" and r2["deploy"]["production"] == "rolled_back"
    assert r2["verdict"] == "fail"
    st = _steps(run, 2)
    assert st["clean_stack"] == "failed" and st["clean_suites"] == "skipped"
    assert st["persistence"] == "skipped" and st["checkpoint"] == "skipped"
    ro = _json(run / "stages" / "02" / "rollout.json")
    assert ro["ok"] is False and ro["rolled_back"] is True
    # production went back to the previous (stage-1 reference) image
    ev = [json.loads(ln) for ln in (runs_dir() / f"{rid}-production" / "env-events.jsonl").read_text().splitlines()]
    names = [e["event"] for e in ev]
    assert "rolling_deploy_failed" in names and "rolled_back" in names
    start = next(e for e in ev if e["event"] == "rolling_deploy_start")
    assert set(start["old"].values()) == {f"theseus-run-{rid}:01-ref"}
    meta = _json(run / "run.json")
    assert meta["horizon"] == 1 and meta["verdicts"] == {"02": "fail"} and meta["finished"]
    assert (run / "report.html").exists()
    print(f"app_never_healthy took {time.monotonic() - t0:.0f} s")
    _assert_clean(rid)


def _start_run(rid: str, *extra: str) -> subprocess.Popen:
    return subprocess.Popen([THESEUS, "run", "twitter", "--stages", "1-2",
                             "--agent", "reference", "--no-seed", "--no-load", "--run-id", rid, *extra],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _wait_for(pred, timeout: float, proc: subprocess.Popen) -> None:
    t0 = time.monotonic()
    while not pred():
        assert proc.poll() is None, f"run exited early with {proc.returncode}"
        assert time.monotonic() - t0 < timeout, "timed out"
        time.sleep(2)


def _in_stage_2_with_two_stacks(run: Path, rid: str) -> bool:
    p = run / "stages" / "02" / "steps.json"
    if not p.exists():
        return False
    try:
        st = {e["name"]: e["status"] for e in _json(p)["steps"]}
    except ValueError:
        return False
    return st.get("clean_stack") == "ok" and any(c.startswith(f"{rid}-clean-") for c in _containers(rid))


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM], ids=["sigkill", "sigterm"])
def test_killed_mid_stage_then_resume(rid, sig, record_verdicts):
    run = runs_dir() / rid
    proc = _start_run(rid)
    try:
        try:
            _wait_for(lambda: _in_stage_2_with_two_stacks(run, rid), 900, proc)
        except AssertionError:
            record_verdicts(run)
            raise
        os.killpg(proc.pid, sig)
        proc.wait(timeout=300)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    meta = _json(run / "run.json")
    if sig == signal.SIGKILL:
        # Nothing ran after the kill: the run looks unfinished and its stacks are still up.
        assert meta["finished"] is None
        assert any(c.startswith(f"{rid}-production-") for c in _containers(rid))
    else:
        # SIGTERM unwinds like Ctrl-C: stacks come down and run.json says it was interrupted.
        assert meta.get("interrupted") and proc.returncode != 0
        _assert_clean(rid)
    assert (run / "checkpoints" / "01" / "checkpoint.json").exists()

    p = _theseus("run", "twitter", "--resume", "--run-id", rid)
    if p.returncode:
        record_verdicts(run)
    assert p.returncode == 0, p.stderr[-3000:]
    assert "continuing with [2]" in p.stderr and "production restored from checkpoint 01" in p.stderr
    meta = _json(run / "run.json")
    assert meta["verdicts"] == {"01": "pass", "02": "pass"} and meta["horizon"] == 2 and meta["finished"]
    assert meta["resumed"][0]["from_stage"] == 2 and not meta.get("interrupted")
    # stage 2 was re-run from its start; the ledger is checkpoint 01's plus stage 2's records
    assert _steps(run, 2)["present"] == "ok" and _json(run / "results" / "02.json")["verdict"] == "pass"
    keys = [json.loads(ln)["key"] for ln in (run / "ledger.jsonl").read_text().splitlines()]
    assert len(keys) == len(set(keys))
    assert {k[:3] for k in keys} == {"s01", "s02"}
    log = subprocess.run(["git", "log", "--format=%s"], cwd=run / "repo", capture_output=True, text=True).stdout
    assert log.count("theseus: stage 02 ticket") == 1
    _assert_clean(rid)
