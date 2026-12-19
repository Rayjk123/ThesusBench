"""``theseus grade``: run one stage's suites in the three batches and merge results (G4).

1. Collect once (no xdist) to learn which tests are selected and their batch.
2. needs_empty batch: one pytest process, no xdist; before each test the plugin calls
   the env adapter's ``restore(stack, "empty")`` then ``wait_healthy(stack)``.
3. parallel batch: pytest-xdist with ``workers`` workers.
4. serial batch: one pytest process, no xdist, after the parallel batch.
5. Merge the per-test records into ``<out>/NN.json`` (+ ``NN.tests.json`` with every
   test's outcome), keeping suites from an earlier run that weren't re-run.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from theseus.grader import results as res
from theseus.grader.endpoints import load_endpoints
from theseus.grader.envadapter import load_adapter
from theseus.grader.selection import CLEAN_SUITES, RESULT_SUITES
from theseus.packloader import load_pack


@dataclass
class GradeOutcome:
    results_path: Path
    doc: dict[str, Any]
    tests: list[dict[str, Any]]
    errors: list[str]
    selected: list[dict[str, Any]] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return {"pass": 0, "fail": 1}.get(self.doc["verdict"], 2)


def _collect_paths(pack, stage: int, suites: Sequence[str]) -> list[str]:
    paths = []
    for st in pack.stages_upto(stage):
        if st.tests_dir.is_dir():
            paths.append(str(st.tests_dir))
    if "persistence" in suites and pack.stage(stage).expect_path.exists():
        paths.append(str(pack.stage(stage).expect_path))
    return paths


def _pytest(args: list[str], env: dict[str, str], log: Path) -> int:
    with open(log, "ab") as f:
        f.write(("\n$ " + " ".join(args) + "\n").encode())
        f.flush()
        p = subprocess.run(args, check=False, env=env, stdout=f, stderr=subprocess.STDOUT)
    return p.returncode


def grade(
    pack_dir: str | Path,
    stage: int,
    endpoints: str | Path,
    out: str | Path,
    suites: Sequence[str] | None = None,
    workers: int = 4,
    commit: str = "unknown",
    deploy_clean: str = "healthy",
    env_adapter: str | None = None,
    timeout_s: float | None = 60,
    ledger: str | None = None,
    take_empty_snapshot: bool = False,
    extra_pytest_args: Sequence[str] = (),
    work_dir: str | Path | None = None,
) -> GradeOutcome:
    pack = load_pack(pack_dir)
    pack.stage(stage)
    suites = tuple(suites or CLEAN_SUITES)
    for s in suites:
        if s not in RESULT_SUITES:
            raise ValueError(f"unknown suite {s!r}")
    endpoints = Path(endpoints).resolve()
    eps = load_endpoints(endpoints)
    out = Path(out)
    errors: list[str] = []

    work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix=f"theseus-grade-{stage:02d}-"))
    work.mkdir(parents=True, exist_ok=True)
    ini = work / "pytest.ini"
    # timeout_func_only: the per-test timer covers the test function only. Otherwise a
    # SIGALRM can land while pytest formats a slow failure report, which kills the xdist
    # worker and loses every test still queued on it.
    ini.write_text("[pytest]\ntimeout_func_only = true\n")
    log = work / "pytest.log"

    env = dict(os.environ)
    env["THESEUS_ENDPOINTS"] = str(endpoints)
    if env_adapter:
        env["THESEUS_ENV_ADAPTER"] = env_adapter
    if ledger:
        env["THESEUS_LEDGER"] = str(Path(ledger).resolve())
    env.pop("PYTEST_ADDOPTS", None)

    base = [
        sys.executable, "-m", "pytest", *_collect_paths(pack, stage, suites),
        "-c", str(ini), "--rootdir", str(pack.root), "--confcutdir", str(pack.root), "--import-mode=importlib",
        "-p", "no:cacheprovider", "-q", "-rN",
        "--theseus-pack", str(pack.root), "--theseus-stage", str(stage),
        "--theseus-endpoints", str(endpoints),
    ]
    for s in suites:
        base += ["--theseus-suite", s]
    if timeout_s:
        base += ["--timeout", str(timeout_s)]
    base += list(extra_pytest_args)

    # 1. collect
    rc_path = work / "collect.json"
    rc_path.unlink(missing_ok=True)
    _pytest([*base, "--collect-only", "--theseus-records", str(rc_path), "-p", "no:xdist"], env, log)
    selected: list[dict[str, Any]] = []
    if rc_path.exists():
        c = json.loads(rc_path.read_text())
        selected = c["selected"]
        errors += c["errors"]
    else:
        errors.append(f"collection failed; see {log}")
    batches = {b: [t for t in selected if t["batch"] == b] for b in ("needs_empty", "parallel", "serial")}

    adapter = load_adapter(env_adapter)
    if take_empty_snapshot and batches["needs_empty"]:
        try:
            adapter.snapshot(eps["stack"], "empty")
        except Exception as e:  # noqa: BLE001
            errors.append(f"snapshot(empty) failed: {type(e).__name__}: {e}")

    records: list[dict[str, Any]] = []

    def run(batch: str, extra: list[str]) -> None:
        if not batches[batch]:
            return
        rp = work / f"{batch}.json"
        rp.unlink(missing_ok=True)
        proxy_report = log.parent / f"{batch}-proxy.json"
        proxy_report.unlink(missing_ok=True)
        started = int(time.time())
        rc = _pytest([*base, "--theseus-batch", batch, "--theseus-records", str(rp), *extra], env, log)
        if not rp.exists():
            errors.append(f"{batch} batch produced no records (pytest exit {rc}); see {log}")
            for t in batches[batch]:
                records.append({**_stub(t), "outcome": "failed", "kind": "error",
                                "message": f"{batch} batch crashed (pytest exit {rc})"})
            return
        d = json.loads(rp.read_text())
        for e in d["errors"]:
            if e not in errors:
                errors.append(e)
        got = {t["id"] for t in d["tests"]}
        records.extend(d["tests"])
        # Capture proxy context before stack teardown. Keep it out of scores and feedback.
        probe = getattr(adapter, "proxy_symptoms", None)
        if probe and any(t["outcome"] == "failed" for t in d["tests"]):
            symptoms = probe(eps["stack"], started)
            proxy_report.write_text(json.dumps(symptoms, indent=2) + "\n")
            with log.open("a") as f:
                f.write(f"\n{batch} batch proxy symptoms {json.dumps(symptoms)}\n")
        lost = [t for t in batches[batch] if t["id"] not in got]
        for t in lost:
            records.append({**_stub(t), "outcome": "failed", "kind": "error",
                            "message": f"selected but never reported in the {batch} batch"})
        if lost:
            # A harness problem (e.g. a crashed xdist worker), not the app's: verdict `error`.
            errors.append(f"{batch} batch: {len(lost)} selected test(s) never reported "
                          f"(pytest exit {rc}); see {log}")

    run("needs_empty", ["--theseus-restore", "-p", "no:xdist"])
    if batches["needs_empty"] and (batches["parallel"] or batches["serial"]):
        # A test may permanently retire a route. Do not leak that cutover into other batches.
        try:
            adapter.restore(eps["stack"], "empty")
            adapter.wait_healthy(eps["stack"])
        except Exception as e:  # noqa: BLE001
            errors.append(f"restore after needs_empty failed: {type(e).__name__}: {e}")
    par = ["-n", str(workers)] if workers > 1 and len(batches["parallel"]) > 1 else ["-p", "no:xdist"]
    run("parallel", par)
    run("serial", ["-p", "no:xdist"])

    tests = res.merge_records(records)
    doc = res.build(
        stage=stage, tests=tests, suites_run=suites, pack=pack.id, commit=commit,
        deploy={"clean": deploy_clean}, errors=errors, existing=res.load_existing(out, stage),
        selected=selected,
    )
    path = res.write(doc, out, tests, errors)
    return GradeOutcome(path, doc, tests, errors, selected)


def _stub(t: dict[str, Any]) -> dict[str, Any]:
    return {"id": t["id"], "suite": t["result_suite"], "test_suite": t["suite"], "stage": t["stage"],
            "critical": t["critical"], "batch": t["batch"], "missing": True}
