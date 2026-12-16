"""validate-pack on real Docker (V2).

Phases (at most `jobs` of our stacks up at once; the reference run uses up to two):

1. **Reference run.** `theseus.orchestrator.lifecycle.Orchestrator` with `--agent reference`
   over the stages, `--keep-going`, seeding and load on: so each reference goes through
   the clean suites (feature, regression, retirement, security), its production rollout,
   persistence, the stage's seed and its load with chaos, exactly as a real run does.
   Its checkpoints are the "previous stage's reference data" for rollout mutants.
2. **Flake repeats.** The reference images on fresh clean stacks, graded again
   (`repeat - 1` more times; run 1 is the reference run's own clean grade).
3. **Mutants.** `reference/<base>` + patch, built and graded on a clean stack (plus the
   persistence check when the mutant names persistence tests: ledger write,
   `restart_all`, persistence grade). `caught_by: load` mutants also get a seeded
   production stack and the stage's load; `caught_by: rollout` mutants are rolled onto
   a production stack restored from the reference run's checkpoint of stage base-1.

Every Docker side effect goes through the orchestrator's `Steps` (build, up, down, grade,
seed, load, rollout, write_ledger, snapshot/restore) so this module adds no new paths
to the environment.
"""
from __future__ import annotations

import json
import random
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from theseus.orchestrator.lifecycle import Orchestrator, RunConfig, nn
from theseus.orchestrator.steps import Steps
from theseus.packloader import Mutant, load_pack
from theseus.validate import judge

CLEAN_SUITES = ["feature", "regression", "retirement", "security"]


@dataclass
class ValidateConfig:
    pack: Path
    stages: list[int]
    repeat: int = 3
    jobs: int = 2
    run_id: str | None = None              # default vp-<mmdd-HHMMSS>
    out: Path | None = None                # default runs/<run_id>/validate
    reference_run: Path | None = None      # reuse a finished `--agent reference` run dir
    mutants: list[str] | None = None       # only these (default: all with base in stages)
    skip_reference: bool = False           # mutants only (rollout mutants then need reference_run)
    skip_mutants: bool = False
    keep_images: bool = False
    seed: int = 0
    headroom: float = judge.HEADROOM
    extra_log: Callable[[str], None] | None = None


@dataclass
class Ctx:
    cfg: ValidateConfig
    steps: Steps
    out: Path
    log: Callable[[str], None]
    live_stacks: set[str] = field(default_factory=set)
    images: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)
    build_locks: dict[str, threading.Lock] = field(default_factory=dict)
    ran_reference: bool = False


# ----------------------------------------------------------------------------- helpers
def _read(p: Path) -> Any:
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def _stack_name(rid: str, tag: str) -> str:
    return f"{rid}-{tag}".replace("_", "-")[:60]


def _up(ctx: Ctx, stack: str, image: str, role: str, stage: int) -> Path:
    ctx.steps.configure_services(stack, load_pack(ctx.cfg.pack).stage(stage).services)
    with ctx.lock:
        ctx.live_stacks.add(stack)
    try:
        return ctx.steps.up(stack, image, role)
    except BaseException:
        _down(ctx, stack)
        raise


def _down(ctx: Ctx, stack: str) -> None:
    try:
        ctx.steps.down(stack)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"down {stack}: {type(e).__name__}: {e}")
    with ctx.lock:
        ctx.live_stacks.discard(stack)


def running_projects() -> list[str]:
    """Compose projects with running containers on this Docker host (contention record:
    load numbers measured while other stacks run share the same CPUs)."""
    from theseus.env import dockercli as d

    p = d.run(["ps", "--format", '{{.Label "com.docker.compose.project"}}'], check=False, timeout=30)
    return sorted({x for x in p.stdout.split() if x})


def _build(ctx: Ctx, src: Path, tag: str, log_path: Path) -> str:
    with ctx.lock:
        ctx.images.add(tag)
    return ctx.steps.build(src, tag, log_path)


def _image_exists(tag: str) -> bool:
    from theseus.env import dockercli as d

    return d.image_exists(tag)


def mutant_source(m: Mutant, dst: Path) -> Path:
    """reference/<base> + the mutant's patch, in a fresh directory."""
    app = dst / "app"
    if app.exists():
        shutil.rmtree(app)
    shutil.copytree(m.base_dir, app, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    p = subprocess.run(["git", "apply", "--whitespace=nowarn", str(m.patch)], cwd=app, capture_output=True,
                       text=True)
    if p.returncode != 0:
        raise RuntimeError(f"patch {m.patch.name} does not apply to reference/{m.base}: {p.stderr.strip()}")
    return app


def _grade(ctx: Ctx, stage: int, ep: Path, out: Path, suites: list[str], commit: str, work: Path,
           ledger: Path | None = None, empty: bool = True):
    return ctx.steps.grade(load_pack(ctx.cfg.pack).root, stage, ep, out, suites=suites, commit=commit,
                           ledger=ledger, take_empty_snapshot=empty, work_dir=work)


def _tests(out: Path, stage: int) -> list[dict[str, Any]]:
    d = _read(out / f"{nn(stage)}.tests.json") or {}
    return d.get("tests", [])


# ----------------------------------------------------------------------------- phase 1
def reference_run(ctx: Ctx, rid: str) -> Path:
    cfg = ctx.cfg
    rc = RunConfig(pack=cfg.pack, stages=cfg.stages, agent="reference", run_id=rid, keep_going=True,
                   seed=cfg.seed)
    o = Orchestrator(rc, steps=ctx.steps, log=lambda m: ctx.log(f"[reference] {m}"))
    with ctx.lock:
        ctx.live_stacks.update({o.prod, o.clean})
    try:
        o.run()
    finally:
        with ctx.lock:
            ctx.live_stacks.difference_update({o.prod, o.clean})
    return o.dir


def judge_reference(ctx: Ctx, run_dir: Path) -> list[dict[str, Any]]:
    from theseus.data.seed import find_spec as find_seed_spec
    from theseus.load.spec import find_spec as find_load_spec

    pack = load_pack(ctx.cfg.pack)
    metadata = _read(run_dir / "run.json") or {}
    prior_stages = set(metadata.get("stages") or ()) | {metadata.get("from") - 1 if metadata.get("from") else 0}
    out = []
    for n in ctx.cfg.stages:
        st = pack.stage(n)
        sdir = run_dir / "stages" / nn(n)
        spec = find_load_spec(st.dir)
        doc = _read(run_dir / "results" / f"{nn(n)}.json")
        steps = _read(sdir / "steps.json")
        r = judge.reference_checks(
            doc, steps, spec is not None, _read(sdir / "load" / "result.json"), _read(sdir / "rollout.json"),
            ctx.cfg.headroom, has_seed=find_seed_spec(st.dir) is not None, load_spec=spec,
            expect_background=n > 1 and n - 1 in prior_stages and
            (pack.stage(n - 1).dir / "load" / "load.yaml").is_file(),
        )
        checkpoint = _read(run_dir / "checkpoints" / nn(n) / "checkpoint.json") or {}
        if (checkpoint.get("stage") != n or checkpoint.get("run") != metadata.get("run")
                or not checkpoint.get("image")):
            r["problems"].append("missing or mismatched checkpoint metadata")
        if not (doc or {}).get("commit") or not (steps or {}).get("submission_image_id"):
            r["problems"].append("missing submission commit or image digest")
        r["ok"] = not r["problems"]
        r["stage"] = n
        out.append(r)
    return out


def reference_image(ctx: Ctx, run_dir: Path | None, n: int, work: Path) -> str:
    """The reference run's image for stage n, rebuilt from reference/NN if it's gone."""
    if run_dir is not None:
        rid = (_read(run_dir / "run.json") or {}).get("run") or run_dir.name
        tag = f"theseus-run-{rid}:{nn(n)}"
        if _image_exists(tag):
            return tag
    tag = f"theseus-{ctx.cfg.run_id}-ref:{nn(n)}"
    if not _image_exists(tag):
        _build(ctx, load_pack(ctx.cfg.pack).root / "reference" / nn(n), tag, work / f"build-ref-{nn(n)}.log")
    return tag


# ----------------------------------------------------------------------------- phase 2
def flake_job(ctx: Ctx, run_dir: Path | None, n: int, i: int) -> dict[str, Any]:
    d = ctx.out / "flake" / f"{nn(n)}-run{i}"
    d.mkdir(parents=True, exist_ok=True)
    image = reference_image(ctx, run_dir, n, d)
    stack = _stack_name(ctx.cfg.run_id, f"f{nn(n)}r{i}")
    try:
        ep = _up(ctx, stack, image, "clean", n)
        o = _grade(ctx, n, ep, d / "results", CLEAN_SUITES, f"reference-{nn(n)}-run{i}", d / "grade")
    finally:
        _down(ctx, stack)
    return {"stage": n, "run": i, "errors": o.errors, "verdict": o.doc["verdict"],
            "outcomes": judge.outcomes(_tests(d / "results", n))}


# ----------------------------------------------------------------------------- phase 3
def mutant_job(ctx: Ctx, m: Mutant) -> dict[str, Any]:
    """Clean suites (and persistence when named) on the mutant."""
    n = int(m.base)
    d = ctx.out / "mutants" / m.name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    rec: dict[str, Any] = {"name": m.name, "base": m.base, "expect_failing": list(m.expect_failing),
                           "expected_catcher": m.caught_by or "tests", "problems": []}
    tag = mutant_image(ctx, m, d)
    stack = _stack_name(ctx.cfg.run_id, f"m-{m.name}")
    t0 = time.monotonic()
    try:
        ep = _up(ctx, stack, tag, "clean", n)
        o = _grade(ctx, n, ep, d / "results", CLEAN_SUITES, f"mutant-{m.name}", d / "grade")
        rec["grader_errors"] = o.errors
        if any(".persistence." in g for g in m.expect_failing):
            rec["persistence"] = _mutant_persistence(ctx, m, stack, ep, d)
    finally:
        _down(ctx, stack)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    rec["tests"] = _tests(d / "results", n)
    return rec


def _mutant_persistence(ctx: Ctx, m: Mutant, stack: str, ep: Path, d: Path) -> dict[str, Any]:
    """Lifecycle step 8 on the mutant: write the ledger (stages 1..base), restart_all, then
    grade the persistence suite. A writer that fails on the mutant is recorded (the
    orchestrator would record step 8 as failed), and the generated checks are then absent."""
    n = int(m.base)
    ledger = d / "ledger.jsonl"
    ledger.touch()
    pack = load_pack(ctx.cfg.pack)
    info: dict[str, Any] = {"ledger_records": 0}
    try:
        for s in range(1, n + 1):
            info["ledger_records"] += ctx.steps.write_ledger(stack, pack.stage(s).dir, s, ledger,
                                                             random.Random(f"{ctx.cfg.seed}-{s}"))
    except Exception as e:  # noqa: BLE001
        info["write_error"] = f"{type(e).__name__}: {e}"[:500]
        info["ledger_records"] = sum(1 for _ in ledger.open())
    from theseus.env import api as env

    env.restart_all(stack)
    info["restart_all"] = True
    po = _grade(ctx, n, ep, d / "results", ["persistence"], f"mutant-{m.name}", d / "grade-persistence",
                ledger=ledger, empty=False)
    info["grader_errors"] = po.errors
    return info


def mutant_image(ctx: Ctx, m: Mutant, d: Path) -> str:
    tag = f"theseus-{ctx.cfg.run_id}-mut:{m.name}"
    with ctx.lock:
        blk = ctx.build_locks.setdefault(tag, threading.Lock())
    with blk:   # a mutant with caught_by has two jobs; build its image once
        if not (tag in ctx.images and _image_exists(tag)):
            src = mutant_source(m, Path(tempfile.mkdtemp(prefix=f"vp-{m.name}-")))
            _build(ctx, src, tag, d / "build.log")
    return tag


def load_mutant_job(ctx: Ctx, m: Mutant) -> dict[str, Any]:
    """`caught_by: load`: seed a production stack to the stage's target and run its load."""
    from theseus.load.spec import find_spec

    n = int(m.base)
    pack = load_pack(ctx.cfg.pack)
    stage = pack.stage(n).dir
    spec = find_spec(stage)
    if spec is None:
        return {"caught": False, "error": "stage has no load.yaml"}
    d = ctx.out / "mutants" / f"{m.name}.load"
    d.mkdir(parents=True, exist_ok=True)
    tag = mutant_image(ctx, m, d)
    stack = _stack_name(ctx.cfg.run_id, f"l-{m.name}")
    try:
        _up(ctx, stack, tag, "production", n)
        # This stack starts on the mutant's own API version. Earlier seed writers
        # may use endpoints or authentication rules that have since been retired.
        seeded = ctx.steps.seed(stack, stage, d / "seed")
        busy = running_projects()
        r = ctx.steps.load(stack, stage, d / "load")
        busy = sorted(set(busy) | set(running_projects()))
    finally:
        _down(ctx, stack)
    if r is None:
        return {"caught": False, "error": "stage has no load result"}
    problems = judge.load_evidence_problems({"extra": r.extra}, spec)
    if problems:
        return {"caught": False, "error": "; ".join(problems)}
    if r.verification_error:
        return {"caught": False, "error": "write verification unavailable"}
    caught = (not r.thresholds_met) or r.lost_writes > 0 or r.unverified_writes > 0
    return {"caught": caught, "thresholds_met": r.thresholds_met, "load": r.as_results(),
            "checks": (r.extra or {}).get("checks"), "seed_total": seeded.total if seeded else None,
            "concurrent_projects": [b for b in busy if b != stack],
            "result": str(d / "load" / "result.json")}


def rollout_mutant_job(ctx: Ctx, m: Mutant, run_dir: Path | None) -> dict[str, Any]:
    """`caught_by: rollout`: production restored from the reference run's checkpoint of
    stage base-1 (seeded, loaded, with its ledger), then the mutant rolled onto it under
    background traffic. Caught if the rollout has errors or rolls back."""
    n = int(m.base)
    if n < 2:
        return {"caught": False, "error": "rollout mutant needs base >= 02"}
    prev = n - 1
    if run_dir is None or not (run_dir / "checkpoints" / nn(prev) / "checkpoint.json").exists():
        return {"caught": False, "error": f"no reference checkpoint for stage {prev} "
                                          f"(run the reference for stages 1-{prev} first)"}
    ck = run_dir / "checkpoints" / nn(prev)
    pack = load_pack(ctx.cfg.pack)
    d = ctx.out / "mutants" / f"{m.name}.rollout"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    tag = mutant_image(ctx, m, d)
    base_image = (_read(ck / "checkpoint.json") or {}).get("image")
    if not base_image or not _image_exists(base_image):
        base_image = reference_image(ctx, run_dir, prev, d)
    stack = _stack_name(ctx.cfg.run_id, f"r-{m.name}")
    try:
        _up(ctx, stack, base_image, "production", prev)
        snap = ctx.steps.snapshot_dir(stack, "reference-base")
        if snap.exists():
            shutil.rmtree(snap)
        snap.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ck, snap, ignore=shutil.ignore_patterns("ledger.jsonl", "checkpoint.json",
                                                                 "seed_state.json"))
        ctx.steps.restore(stack, "reference-base")
        ctx.steps.configure_services(stack, pack.stage(n).services)
        r = ctx.steps.rollout(stack, tag, pack.stage(prev).dir, d)
        info = _read(d / "rollout.json") or {}
        persistence = None
        if r.ok and info.get("ledger_records"):
            # Rollout into the pack's auth_from stage: the messages old replicas accepted during
            # the rollout join the checkpoint's ledger, then lifecycle step 8's check runs.
            persistence = _rollout_persistence(ctx, n, stack, ck, info["ledger_records"], d)
    finally:
        _down(ctx, stack)
    if info.get("traffic") != "background" or not r.requests or (persistence or {}).get("grader_errors"):
        return {"caught": False, "error": "rollout or persistence evidence incomplete",
                "traffic": info.get("traffic"), "requests": r.requests, "persistence": persistence}
    p_failed = (persistence or {}).get("failed", 0)
    caught = r.errors > 0 or r.rolled_back or not r.ok or p_failed > 0
    return {"caught": caught, "ok": r.ok, "rolled_back": r.rolled_back, "requests": r.requests,
            "errors": r.errors, "error_rate": r.error_rate, "traffic": info.get("traffic"),
            "error_samples": (info.get("error_samples") or [])[:3], "base_checkpoint": str(ck),
            "persistence": persistence}


def _rollout_persistence(ctx: Ctx, n: int, stack: str, ck: Path, records: list[dict], d: Path) -> dict[str, Any]:
    from theseus.data import ledger as data_ledger

    ledger = d / "ledger.jsonl"
    shutil.copy2(ck / "ledger.jsonl", ledger)
    data_ledger.append(ledger, data_ledger.validate(records, n, ledger))
    ep = ctx.steps.stack_dir(stack) / "endpoints.json"
    o = _grade(ctx, n, ep, d / "results", ["persistence"], "rollout-mutant", d / "grade-persistence",
               ledger=ledger, empty=False)
    tests = _tests(d / "results", n)
    failed = [t["id"] for t in tests if t["outcome"] == "failed" and t.get("kind") in ("assertion", "contract")]
    return {"rollout_records": len(records), "checked": len(tests), "failed": len(failed),
            "failed_sample": failed[:10], "grader_errors": o.errors}


# ----------------------------------------------------------------------------- driver
def validate_pack(cfg: ValidateConfig, steps: Steps | None = None) -> dict[str, Any]:
    from theseus.env.stack import runs_dir
    from theseus.validate.report import write_reports

    pack = load_pack(cfg.pack)
    if cfg.repeat < 1 or cfg.jobs < 1:
        raise ValueError("repeat and jobs must be positive")
    muts = [m for m in pack.mutants() if int(m.base) in cfg.stages and (not cfg.mutants or m.name in cfg.mutants)]
    if cfg.mutants:
        missing = set(cfg.mutants) - {m.name for m in muts}
        if missing:
            raise ValueError(f"mutants unavailable for selected stages: {', '.join(sorted(missing))}")
    if cfg.skip_mutants:
        muts = []
    if cfg.reference_run is None and cfg.skip_reference and cfg.repeat == 1 and not muts:
        raise ValueError("no validation checks selected")
    cfg.run_id = cfg.run_id or f"vp-{time.strftime('%m%d-%H%M%S')}"
    out = Path(cfg.out or runs_dir() / cfg.run_id / "validate").resolve()
    out.mkdir(parents=True, exist_ok=False)
    logf = open(out / "validate.log", "a", buffering=1)

    def log(msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        logf.write(line + "\n")
        (cfg.extra_log or print)(line)

    ctx = Ctx(cfg, steps or Steps(), out, log)
    report: dict[str, Any] = {"pack": pack.id, "stages": cfg.stages, "repeat": cfg.repeat, "run_id": cfg.run_id,
                              "started": time.time(), "headroom_required": cfg.headroom, "reference": [],
                              "flake": None, "mutants": [], "errors": []}
    # Contention timeline: other compose projects running on the host, every 30 s, so load
    # numbers can be read against what else was running.
    report["host_projects"] = []
    stop_sampler = threading.Event()

    def sample() -> None:
        last = None
        while not stop_sampler.is_set():
            try:
                cur = running_projects()
                if cur != last:
                    report["host_projects"].append({"ts": time.time(), "t": time.strftime("%H:%M:%S"),
                                                    "projects": cur})
                    last = cur
            except Exception:  # noqa: BLE001
                pass
            stop_sampler.wait(30)
    threading.Thread(target=sample, daemon=True).start()
    old_term = signal.getsignal(signal.SIGTERM)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        # --- 1. reference
        run_dir = cfg.reference_run.resolve() if cfg.reference_run else None
        if run_dir is None and not cfg.skip_reference:
            log(f"reference run {cfg.run_id}-ref, stages {cfg.stages}")
            report["reference_concurrent_projects"] = running_projects()
            ctx.ran_reference = True
            run_dir = reference_run(ctx, f"{cfg.run_id}-ref")
        report["reference_run"] = str(run_dir) if run_dir else None
        if run_dir is not None:
            from theseus.orchestrator.provenance import inputs

            metadata = _read(run_dir / "run.json") or {}
            report["reference_inputs"] = metadata.get("inputs")
            if (metadata.get("agent") != "reference" or metadata.get("pack") != pack.id
                    or not set(cfg.stages).issubset(metadata.get("stages") or [])
                    or not metadata.get("finished") or metadata.get("interrupted")
                    or metadata.get("inputs") != inputs(pack.root) or metadata.get("seed") != cfg.seed):
                report["errors"].append({
                    "job": "reference provenance",
                    "error": "Expected a completed reference run with matching inputs and seed.",
                })
            report["reference"] = judge_reference(ctx, run_dir)
            for r in report["reference"]:
                log(f"reference stage {r['stage']}: {'ok' if r['ok'] else 'FAIL'} {r['problems']}")
        write_reports(report, out)

        # --- 2 + 3 in one pool of `jobs` stacks
        futures = {}
        flake_runs: dict[int, list[dict[str, Any]]] = {n: [] for n in cfg.stages}
        if run_dir is not None and cfg.repeat > 1:
            for n in cfg.stages:
                first = _tests(run_dir / "results", n)
                flake_runs[n].append({"stage": n, "run": 1, "outcomes": judge.outcomes(first), "errors": []})
        with ThreadPoolExecutor(max_workers=max(1, cfg.jobs)) as ex:
            # Slow rollout/load jobs first, so they overlap with the many short ones.
            for m in muts:
                if m.caught_by == "rollout":
                    futures[ex.submit(rollout_mutant_job, ctx, m, run_dir)] = ("rollout", m)
                elif m.caught_by == "load":
                    futures[ex.submit(load_mutant_job, ctx, m)] = ("load", m)
            if cfg.repeat > 1:
                start = 2 if run_dir is not None else 1
                for n in cfg.stages:
                    for i in range(start, cfg.repeat + 1):
                        futures[ex.submit(flake_job, ctx, run_dir, n, i)] = ("flake", n)
            for m in muts:
                futures[ex.submit(mutant_job, ctx, m)] = ("mutant", m)
            mres: dict[str, dict[str, Any]] = {}
            extra: dict[str, dict[str, Any]] = {}
            for f in as_completed(futures):
                kind, what = futures[f]
                label = f"{kind} {getattr(what, 'name', what)}"
                try:
                    v = f.result()
                except Exception as e:  # noqa: BLE001
                    tb = traceback.format_exc()[-3000:]
                    log(f"{label}: ERROR {type(e).__name__}: {e}")
                    report["errors"].append({"job": label, "error": f"{type(e).__name__}: {e}"[:2000],
                                             "traceback": tb})
                    if kind in ("mutant",):
                        mres[what.name] = {"name": what.name, "base": what.base,
                                           "expect_failing": list(what.expect_failing),
                                           "expected_catcher": what.caught_by or "tests",
                                           "error": f"{type(e).__name__}: {e}"[:2000], "tests": []}
                    elif kind in ("load", "rollout"):
                        extra[what.name] = {"caught": False, "error": f"{type(e).__name__}: {e}"[:2000]}
                    continue
                if kind == "flake":
                    flake_runs[what].append(v)
                    log(f"{label} run {v['run']}: {v['verdict']}")
                elif kind == "mutant":
                    mres[what.name] = v
                    log(f"{label}: graded ({len(v['tests'])} tests, {v['seconds']} s)")
                else:
                    extra[what.name] = v
                    log(f"{label}: caught={v.get('caught')} {v.get('error', '')}")
        report["mutants"] = [_judge_mutant(m, mres.get(m.name), extra.get(m.name)) for m in muts]
        for r in report["mutants"]:
            log(f"mutant {r['name']}: {r['verdict']} caught_by={r.get('caught_by_tests') or r.get('caught_by_step')}")
        if cfg.repeat > 1:
            report["flake"] = _flake_report(flake_runs, cfg.repeat)
    except KeyboardInterrupt as e:
        report["errors"].append({"job": "validate", "error": f"interrupted: {e}"})
        log(f"interrupted: {e}")
    finally:
        for s in list(ctx.live_stacks):
            log(f"cleanup: down {s}")
            _down(ctx, s)
        if not cfg.keep_images:
            _remove_images(ctx)
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, old_term)
        stop_sampler.set()
        report["finished"] = time.time()
        summarize(report)
        write_reports(report, out)
        log(f"report: {out / 'report.json'} ok={report['ok']}")
        logf.close()
    return report


def _on_sigterm(*_: Any) -> None:
    raise KeyboardInterrupt("SIGTERM")


def _remove_images(ctx: Ctx) -> None:
    from theseus.env import dockercli as d

    tags = [t for t in ctx.images if t.startswith(f"theseus-{ctx.cfg.run_id}-")]
    if ctx.ran_reference:
        p = d.run(["images", "--format", "{{.Repository}}:{{.Tag}}", f"theseus-run-{ctx.cfg.run_id}-ref"],
                  check=False, timeout=60)
        tags += p.stdout.split()
    if tags:
        d.run(["rmi", "-f", *tags], check=False, timeout=300)


def _judge_mutant(m: Mutant, res: dict[str, Any] | None, extra: dict[str, Any] | None) -> dict[str, Any]:
    res = res or {"name": m.name, "base": m.base, "expect_failing": list(m.expect_failing),
                  "expected_catcher": m.caught_by or "tests", "tests": [], "error": "not run"}
    out = {k: v for k, v in res.items() if k != "tests"}
    if res.get("error") and not m.caught_by:
        out.update(verdict="error", warnings=[], caught_by_tests=[])
        return out
    c = judge.classify_mutant(m.expect_failing, res.get("tests", []), m.caught_by,
                              (extra or {}).get("caught") if m.caught_by else None)
    out.update(c)
    if m.caught_by:
        out[m.caught_by] = extra
        if extra is None or extra.get("error"):
            out["verdict"] = "error"
    grader_errors = (res.get("grader_errors") or []) + ((res.get("persistence") or {}).get("grader_errors") or [])
    if grader_errors:
        out["verdict"] = "error"
        out["warnings"] = out["warnings"] + [f"grader errors: {grader_errors[:3]}"]
    return out


def _flake_report(runs: dict[int, list[dict[str, Any]]], repeat: int) -> dict[str, Any]:
    per_stage = {}
    flaky_all = []
    for n, rs in runs.items():
        rs = sorted(rs, key=lambda r: r["run"])
        fl = judge.flakes([r["outcomes"] for r in rs])
        always_failed = sorted(i for i in set().union(*[r["outcomes"] for r in rs]) if rs and
                               all(r["outcomes"].get(i) == "failed" for r in rs))
        per_stage[nn(n)] = {"runs": len(rs), "tests": len(rs[0]["outcomes"]) if rs else 0, "flaky": fl,
                            "always_failed": always_failed, "errors": [e for r in rs for e in r.get("errors", [])]}
        flaky_all += [{"stage": n, **f} for f in fl]
    return {"repeat": repeat, "per_stage": per_stage, "flaky": flaky_all}


def summarize(report: dict[str, Any]) -> None:
    fails: list[str] = []
    warns: list[str] = []
    for r in report.get("reference") or []:
        fails += [f"reference {nn(r['stage'])}: {p}" for p in r["problems"]]
        warns += [f"reference {nn(r['stage'])}: {w}" for w in r.get("warnings", [])]
    for m in report.get("mutants") or []:
        if m["verdict"] != "pass":
            why = m.get("error") or (m.get(m.get("expected_catcher")) or {}).get("error") or "not caught"
            fails.append(f"mutant {m['name']}: {m['verdict']} ({why})")
        if m.get("expected_but_passed") and m["verdict"] == "pass":
            warns.append(f"mutant {m['name']}: expected but passed: {m['expected_but_passed']}")
        warns += [f"mutant {m['name']}: {w}" for w in m.get("warnings", [])]
    fl = report.get("flake")
    if fl:
        for f in fl["flaky"]:
            fails.append(f"flaky {f['id']}: {f['outcomes']}")
        for n, s in fl["per_stage"].items():
            if s["runs"] < fl["repeat"]:
                fails.append(f"flake check stage {n}: only {s['runs']} of {fl['repeat']} runs completed")
            if not s["tests"] or s["always_failed"] or s["errors"]:
                fails.append(f"flake check stage {n}: empty, failing, or incomplete evidence")
    for e in report.get("errors") or []:
        fails.append(f"{e['job']}: {e['error'][:300]}")
    report["failures"], report["warnings"] = fails, warns
    report["ok"] = not fails
