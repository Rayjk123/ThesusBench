"""The run loop (R1): the 12-step stage lifecycle from the build spec, continuous and
forked starts, Horizon and the pass rule. See notes/run.md for the design decisions.

Run directory (CONTRACTS.md section 13):

    runs/<run>/run.json, repo/, ledger.jsonl, results/NN.json, stages/NN/{agent,grade,load}/,
    stages/NN/rollout.json, stages/NN/steps.json, checkpoints/NN/, report.html, report.json
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import shutil
import subprocess
import tempfile
import time
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from theseus.agents.api import AgentResult, Budget
from theseus.orchestrator.infra import infra_md
from theseus.orchestrator.provenance import inputs
from theseus.orchestrator.steps import Steps, Unavailable
from theseus.packloader import load_pack

RUN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
GIT_ID = ["-c", "user.name=theseus", "-c", "user.email=theseus@theseus.invalid", "-c", "commit.gpgsign=false"]


@dataclass
class RunConfig:
    pack: Path
    stages: list[int]
    agent: str
    run_id: str
    keep_going: bool = False
    unsandboxed: bool = False
    seed: int = 0
    no_seed: bool = False
    no_load: bool = False
    budget: Budget = field(default_factory=Budget)
    from_stage: int | None = None            # forked start: begin at this stage from reference/N-1
    build_reference: bool = False            # forked start: produce the reference checkpoint if missing
    keep_production: bool = False
    model: str | None = None

    @property
    def start(self) -> int:
        return self.from_stage or self.stages[0]


def nn(n: int) -> str:
    return f"{n:02d}"


def horizon(verdicts: dict[int, str], start: int) -> int:
    """Last stage of the unbroken run of passes that begins at `start` (start-1 if it fails).
    For a continuous run from stage 1 this is the number of consecutive passes."""
    h = start - 1
    n = start
    while verdicts.get(n) == "pass":
        h = n
        n += 1
    return h


def production_ok(doc: dict[str, Any]) -> bool:
    return (doc.get("deploy") or {}).get("production") == "rolled_out"


def stage_verdict(doc: dict[str, Any], errors: list[str]) -> str:
    """The spec's pass rule: both deploys healthy, no critical failure, feature >= 90%,
    regression >= 95%, retirement and persistence 100%, no lost writes. The suite and
    clean-deploy parts are the grader's own verdict function; the production deploy is
    added here."""
    from theseus.grader.results import verdict

    v = verdict(doc, errors)
    if v == "pass" and not production_ok(doc):
        return "fail"
    return v


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *GIT_ID, *args], cwd=repo, capture_output=True, text=True, check=check)


def commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "--short=12", "HEAD").stdout.strip()


def tree_digest(*dirs: Path) -> str:
    h = hashlib.sha256()
    for d in dirs:
        for p in sorted(Path(d).rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                h.update(str(p.relative_to(d)).encode())
                h.update(p.read_bytes())
    return h.hexdigest()[:12]


class StepLog:
    def __init__(self, path: Path):
        self.path = path
        self.entries: list[dict[str, Any]] = []

    def run(self, num: int, name: str, fn: Callable[[], Any]) -> tuple[str, Any]:
        t0 = time.monotonic()
        e: dict[str, Any] = {"step": num, "name": name}
        try:
            val = fn()
            e["status"] = "ok"
            return "ok", val
        except Unavailable as ex:
            e["status"], e["message"] = "unavailable", str(ex)
            return "unavailable", None
        except Exception as ex:  # noqa: BLE001 - a failed step is recorded, the stage goes on
            e["status"], e["message"] = "failed", f"{type(ex).__name__}: {str(ex)[-1500:]}"
            e["traceback"] = traceback.format_exc()[-4000:]
            return "failed", ex
        finally:
            e["seconds"] = round(time.monotonic() - t0, 1)
            self.entries.append(e)
            self.save()

    def skip(self, num: int, name: str, why: str) -> None:
        self.entries.append({"step": num, "name": name, "status": "skipped", "message": why})
        self.save()

    def save(self, extra: dict[str, Any] | None = None) -> None:
        doc = {"steps": self.entries, **(extra or {})}
        self.path.write_text(json.dumps(doc, indent=2) + "\n")


class Orchestrator:
    def __init__(self, cfg: RunConfig, steps: Steps | None = None, runs_root: Path | None = None,
                 log: Callable[[str], None] = print):
        if not RUN_ID.match(cfg.run_id):
            raise ValueError(f"run id {cfg.run_id!r}: use lowercase letters, digits and '-' (max 41 chars)")
        self.cfg = cfg
        self.steps = steps or Steps()
        if runs_root is None:
            from theseus.env.stack import runs_dir

            runs_root = runs_dir()
        self.runs_root = Path(runs_root)
        self.dir = self.runs_root / cfg.run_id
        self.repo = self.dir / "repo"
        self.ledger = self.dir / "ledger.jsonl"
        self.results = self.dir / "results"
        self.pack = load_pack(cfg.pack)
        self.log = log
        self.prod = f"{cfg.run_id}-production"
        self.working = f"{cfg.run_id}-working"
        self.clean = f"{cfg.run_id}-clean"
        self.prod_up = False
        self.prod_image: str | None = None
        self.verdicts: dict[int, str] = {}
        self.meta: dict[str, Any] = {}

    # ------------------------------------------------------------------ run
    def run(self) -> dict[str, Any]:
        cfg = self.cfg
        if self.dir.exists() and any(self.dir.iterdir()):
            raise FileExistsError(f"{self.dir} exists; pick another --run-id (or --resume it)")
        for d in (self.repo, self.results, self.dir / "stages", self.dir / "checkpoints"):
            d.mkdir(parents=True, exist_ok=True)
        self.ledger.touch()
        self.meta = {
            "run": cfg.run_id, "pack": self.pack.id, "pack_dir": str(Path(cfg.pack).resolve()),
            "stages": cfg.stages, "from": cfg.from_stage, "agent": cfg.agent, "profile": None,
            "model": cfg.model, "credential_kind": None, "seed": cfg.seed, "unsandboxed": cfg.unsandboxed,
            "official": cfg.agent != "external" and not (cfg.unsandboxed or cfg.no_seed or cfg.no_load),
            "keep_going": cfg.keep_going, "no_seed": cfg.no_seed, "no_load": cfg.no_load,
            "budget": asdict(cfg.budget), "started": time.time(), "finished": None, "horizon": None,
            "verdicts": {}, "stopped_early": None, "fork_base": None,
            "inputs": inputs(self.pack.root),
        }
        if cfg.agent not in ("reference", "external"):
            self.meta["profile"] = cfg.agent
        self._save_meta()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "INFRA.md").write_text(infra_md(self.pack.root))
        try:
            if cfg.from_stage:
                self._fork_base(cfg.from_stage)
            else:
                commit_all(self.repo, "theseus: initial INFRA.md")
            self._stages(cfg.stages)
        except KeyboardInterrupt:
            self.meta["interrupted"] = time.time()   # stacks still come down; --resume continues
            raise
        finally:
            self._finish()
        return self._report()

    def _stages(self, todo: list[int]) -> None:
        cfg = self.cfg
        for n in todo:
            self.log(f"=== stage {n}")
            doc = self.stage(n)
            self.verdicts[n] = doc["verdict"]
            if doc["verdict"] == "error":
                self.meta["official"] = False
            self.meta["verdicts"] = {nn(k): v for k, v in self.verdicts.items()}
            self.meta["horizon"] = horizon(self.verdicts, cfg.start)
            self._save_meta()
            self.log(f"=== stage {n}: verdict {doc['verdict']}, horizon {self.meta['horizon']}")
            if doc["verdict"] != "pass" and not cfg.keep_going:
                rest = [s for s in cfg.stages if s > n]
                if rest:
                    self.meta["stopped_early"] = f"stage {n} failed; not run: {rest}"
                break

    def _finish(self) -> None:
        cfg = self.cfg
        for s in (self.working, self.clean):
            self._down_quiet(s)
        if self.prod_up and not cfg.keep_production:
            self._down_quiet(self.prod)
            self.prod_up = False
        self.meta["finished"] = time.time()
        self.meta["horizon"] = horizon(self.verdicts, cfg.start)
        self._save_meta()

    def _report(self) -> dict[str, Any]:
        try:
            from theseus.report.render import write_report

            write_report(self.dir)
        except Exception as e:  # noqa: BLE001
            self.log(f"report failed: {type(e).__name__}: {e}")
        return self.meta

    # ------------------------------------------------------------------ resume
    @classmethod
    def resume(cls, run_dir: Path, steps: Steps | None = None, log: Callable[[str], None] = print,
               runs_root: Path | None = None) -> dict[str, Any]:
        """Continue a run whose harness died (`theseus run --resume`, build spec layer 6).

        The resume point is the stage after the last one fully recorded (steps.json has its
        step 12). Stray stacks of the run are taken down; the repo is reset to that stage's
        submission commit; the ledger and production come back from the newest checkpoint at
        or before it (as a rollback would have left them); anything a later, unfinished
        stage wrote is removed. With nothing recorded yet, the run starts over."""
        run_dir = Path(run_dir).resolve()
        meta = json.loads((run_dir / "run.json").read_text())
        if meta.get("finished") and not meta.get("interrupted"):
            raise RuntimeError(f"{run_dir} finished at {meta['finished']}; nothing to resume")
        meta.pop("interrupted", None)
        from theseus.agents.api import Budget

        cfg = RunConfig(pack=Path(meta["pack_dir"]), stages=list(meta["stages"]), agent=meta["agent"],
                        run_id=meta["run"], keep_going=meta.get("keep_going", False),
                        unsandboxed=meta.get("unsandboxed", False), seed=meta.get("seed", 0),
                        no_seed=meta.get("no_seed", False), no_load=meta.get("no_load", False),
                        budget=Budget(**meta.get("budget", {})), from_stage=meta.get("from"),
                        model=meta.get("model"))
        o = cls(cfg, steps, runs_root or run_dir.parent, log)
        if meta.get("inputs") is not None and meta["inputs"] != inputs(o.pack.root):
            raise RuntimeError("Run inputs changed. Restore the original checkout and runtime before resuming.")
        if meta.get("inputs") is None:
            # Legacy runs remain debuggable and lack an original manifest to compare.
            meta["official"] = False
        o._cleanup_strays()
        done = [n for n in cfg.stages if o._stage_recorded(n)]
        last = done[-1] if done else None
        if last is None:
            log(f"resume {cfg.run_id}: no stage recorded; starting over")
            o._wipe(keep=("run.json",))
            prev = dict(meta)
            (o.dir / "run.json").unlink(missing_ok=True)
            res = o.run()
            o.meta["resumed"] = prev.get("resumed", []) + [{"ts": time.time(), "from_stage": cfg.start}]
            o._save_meta()
            return res
        todo = [n for n in cfg.stages if n > last]
        log(f"resume {cfg.run_id}: stages {done} recorded; continuing with {todo}")
        o.meta = meta
        o.meta.setdefault("resumed", []).append({"ts": time.time(), "from_stage": todo[0] if todo else None})
        o.verdicts = {n: json.loads((o.results / f"{nn(n)}.json").read_text())["verdict"] for n in done}
        if "error" in o.verdicts.values():
            o.meta["official"] = False
        # Forget whatever an unfinished stage left behind.
        for n in cfg.stages:
            if n > last:
                shutil.rmtree(o.dir / "stages" / nn(n), ignore_errors=True)
                shutil.rmtree(o.dir / "checkpoints" / nn(n), ignore_errors=True)
                for f in (f"{nn(n)}.json", f"{nn(n)}.tests.json"):
                    (o.results / f).unlink(missing_ok=True)
        commit = json.loads((o.results / f"{nn(last)}.json").read_text()).get("commit")
        if commit and commit != "unknown":
            _git(o.repo, "reset", "-q", "--hard", commit)
            _git(o.repo, "clean", "-qfdx")
        try:
            stop = next((n for n in done if o.verdicts[n] != "pass"), None)
            if todo and (cfg.keep_going or stop is None):
                ck = max((n for n in done if (o.dir / "checkpoints" / nn(n) / "checkpoint.json").exists()),
                         default=None)
                if ck is not None:
                    o._restore_production(ck)
                elif cfg.from_stage:
                    raise RuntimeError("forked run with no checkpoint after the fork base; start a new run")
                o._stages(todo)
        except KeyboardInterrupt:
            o.meta["interrupted"] = time.time()
            raise
        finally:
            o._finish()
        return o._report()

    def _stage_recorded(self, n: int) -> bool:
        p = self.dir / "stages" / nn(n) / "steps.json"
        if not p.exists() or not (self.results / f"{nn(n)}.json").exists():
            return False
        try:
            return any(e.get("step") == 12 for e in json.loads(p.read_text()).get("steps", []))
        except ValueError:
            return False

    def _cleanup_strays(self) -> None:
        """Take down every stack of this run and any k6 container a killed harness left."""
        for s in (self.working, self.clean, self.prod):
            self._down_quiet(s)

    def _wipe(self, keep: tuple[str, ...] = ()) -> None:
        for p in self.dir.iterdir():
            if p.name in keep:
                continue
            shutil.rmtree(p) if p.is_dir() else p.unlink()

    def _restore_production(self, n: int) -> None:
        """Production as checkpoint n left it: its image, volumes, ledger and seed count."""
        ck = self.dir / "checkpoints" / nn(n)
        image = json.loads((ck / "checkpoint.json").read_text()).get("image") or f"theseus-run-{self.cfg.run_id}:{nn(n)}"
        if not self.steps.image_exists(image):
            # Rebuild it from stage n's submission (the repo is at or after it).
            c = json.loads((self.results / f"{nn(n)}.json").read_text()).get("commit")
            with tempfile.TemporaryDirectory(prefix="theseus-resume-") as tmp:
                _git(self.repo, "worktree", "add", "-q", "--detach", tmp, c)
                try:
                    self.steps.build(Path(tmp), image, self.dir / "stages" / nn(n) / "resume-build.log")
                finally:
                    _git(self.repo, "worktree", "remove", "--force", tmp, check=False)
        self.steps.up(self.prod, image, "production")
        self.prod_up = True
        self.prod_image = image
        snap = self.steps.snapshot_dir(self.prod, "resume")
        if snap.exists():
            shutil.rmtree(snap)
        snap.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ck, snap, ignore=shutil.ignore_patterns("ledger.jsonl", "checkpoint.json", "seed_state.json"))
        self.steps.restore(self.prod, "resume")
        shutil.copy2(ck / "ledger.jsonl", self.ledger)
        ss = self.steps.stack_dir(self.prod) / "seed_state.json"
        if (ck / "seed_state.json").exists():
            shutil.copy2(ck / "seed_state.json", ss)
        else:
            ss.unlink(missing_ok=True)
        self.log(f"production restored from checkpoint {nn(n)} ({image})")

    def _save_meta(self) -> None:
        (self.dir / "run.json").write_text(json.dumps(self.meta, indent=2) + "\n")

    def _down_quiet(self, stack: str) -> None:
        try:
            self.steps.down(stack)
        except Exception as e:  # noqa: BLE001
            self.log(f"down {stack}: {type(e).__name__}: {e}")

    # ------------------------------------------------------------------ one stage
    def stage(self, n: int) -> dict[str, Any]:
        cfg, steps = self.cfg, self.steps
        sdir = self.dir / "stages" / nn(n)
        for d in ("agent", "grade", "load"):
            (sdir / d).mkdir(parents=True, exist_ok=True)
        log = StepLog(sdir / "steps.json")
        steps.fallbacks = [] if hasattr(steps, "fallbacks") else None
        st = self.pack.stage(n)
        prev_dir = self.pack.stage(n - 1).dir if any(s.number == n - 1 for s in self.pack.stages) else None
        errors: list[str] = []
        deploy: dict[str, Any] = {"clean": "skipped", "production": "skipped"}
        extra: dict[str, Any] = {}

        # 1. Present
        def present():
            (self.repo / "TICKET.md").write_text(self.pack.render_ticket(n))
            (self.repo / "openapi.yaml").write_text(self.pack.openapi_yaml(n))
            (self.repo / "INFRA.md").write_text(infra_md(self.pack.root))
            return commit_all(self.repo, f"theseus: stage {nn(n)} ticket")
        log.run(1, "present", present)

        # 2. Agent works (working stack only for agents that use it)
        agent_res: AgentResult | None = None
        uses_working = cfg.agent != "reference"

        def agent_works():
            nonlocal agent_res
            if uses_working:
                wd = steps.stack_dir(self.working)
                wd.mkdir(parents=True, exist_ok=True)
                (wd / "agent_repo.txt").write_text(str(self.repo.resolve()))
                steps.up(self.working, self.prod_image or steps.placeholder_image(), "working")
            try:
                agent_res = steps.run_agent(cfg.agent, self.repo, n, cfg.run_id, cfg.budget, sdir / "agent",
                                            self.pack.root, cfg.unsandboxed)
            finally:
                # 3 (first half): the agent has stopped; stop its working stack.
                if uses_working:
                    steps.down(self.working)
            if agent_res.stopped == "error":
                raise RuntimeError(f"agent error: {agent_res.message}")
            return agent_res
        log.run(2, "agent", agent_works)
        if agent_res is not None:
            if agent_res.credential_kind and not self.meta.get("credential_kind"):
                self.meta["credential_kind"] = agent_res.credential_kind
            if not agent_res.official:
                self.meta["official"] = False
            extra["agent"] = {"stopped": agent_res.stopped, "message": agent_res.message}

        # 3. Freeze
        commit = "unknown"
        status, val = log.run(3, "freeze", lambda: commit_all(self.repo, f"theseus: stage {nn(n)} submission"))
        if status == "ok":
            commit = val
        extra["commit"] = commit

        # 4. Build
        image_tag = f"theseus-run-{cfg.run_id}:{nn(n)}"
        status, image_id = log.run(4, "build", lambda: steps.build(self.repo, image_tag, sdir / "build.log"))
        built = status == "ok"
        if not built:
            deploy = {"clean": "build_failed", "production": "build_failed"}
            for i, name in ((5, "clean_stack"), (6, "clean_suites"), (7, "rollout"), (8, "persistence"),
                            (9, "seed"), (10, "load")):
                log.skip(i, name, "build failed")
        else:
            # 5. Clean stack
            status, val = log.run(5, "clean_stack", lambda: steps.up(self.clean, image_tag, "clean"))
            clean_ep = val if status == "ok" else None
            deploy["clean"] = "healthy" if clean_ep else "unhealthy"
            # 6. Clean suites
            if clean_ep:
                def clean_suites():
                    o = steps.grade(self.pack.root, n, clean_ep, self.results,
                                    suites=["feature", "regression", "retirement", "security"], commit=commit,
                                    ledger=None, take_empty_snapshot=True, work_dir=sdir / "grade" / "clean")
                    errors.extend(o.errors)
                    return o
                log.run(6, "clean_suites", clean_suites)
            else:
                log.skip(6, "clean_suites", "clean stack not healthy")
            self._down_quiet(self.clean)

            # 7. Production rollout
            rolled_out = False

            def rollout():
                nonlocal rolled_out
                if not self.prod_up:
                    t0 = time.monotonic()
                    try:
                        steps.up(self.prod, image_tag, "production")
                    except Exception:
                        self._down_quiet(self.prod)
                        raise
                    self.prod_up = True
                    rr = {"ok": True, "rolled_back": False, "requests": 0, "errors": 0, "error_rate": 0.0,
                          "seconds": round(time.monotonic() - t0, 1), "first_deploy": True, "traffic": "none"}
                else:
                    rp = sdir / "rollout.json"
                    rp.unlink(missing_ok=True)
                    r = steps.rollout(self.prod, image_tag, prev_dir, sdir)
                    # theseus.data's rollout may write its own rollout.json (with `traffic`:
                    # background | none | unavailable); keep its fields, add the result's.
                    rr = {}
                    if rp.exists():
                        try:
                            rr = json.loads(rp.read_text())
                        except ValueError:
                            rr = {}
                    rr.update(asdict(r))
                    rr.setdefault("traffic", getattr(r, "traffic", None) or
                                  ("none" if getattr(steps, "fallbacks", None) and
                                   any(f.startswith("rollout:") for f in steps.fallbacks) else "unknown"))
                (sdir / "rollout.json").write_text(json.dumps(rr, indent=2) + "\n")
                rolled_out = bool(rr["ok"])
                deploy["production"] = "rolled_out" if rolled_out else "rolled_back"
                deploy["rollout_error_rate"] = float(rr["error_rate"])
                deploy["migrate_seconds"] = float(rr["seconds"])
                if rolled_out:
                    self.prod_image = image_tag
                return rr
            status, _ = log.run(7, "rollout", rollout)
            if status != "ok":
                deploy["production"] = "rolled_back"

            # 8. Persistence: check every ledger record, then write this stage's records
            if rolled_out:
                def persistence():
                    ep = self.steps.stack_dir(self.prod) / "endpoints.json"
                    # Messages the old replicas accepted during the rollout into the pack's
                    # auth_from stage (theseus.data.rollout) join the ledger before the check.
                    rrec = (_read_json(sdir / "rollout.json") or {}).get("ledger_records") or []
                    if rrec:
                        from theseus.data import ledger as data_ledger

                        data_ledger.append(self.ledger, data_ledger.validate(rrec, n, self.ledger))
                        extra["rollout_ledger_records"] = len(rrec)
                    o = steps.grade(self.pack.root, n, ep, self.results, suites=["persistence"], commit=commit,
                                    ledger=self.ledger, take_empty_snapshot=False,
                                    work_dir=sdir / "grade" / "persistence")
                    errors.extend(o.errors)
                    counts = o.doc.get("suites", {}).get("persistence", {})
                    if self.ledger.stat().st_size and not (counts.get("passed", 0) + counts.get("failed", 0)):
                        raise Unavailable("no persistence observations for a nonempty ledger")
                    rng = random.Random(f"{cfg.seed}-{n}")
                    try:
                        written = steps.write_ledger(self.prod, st.dir, n, self.ledger, rng)
                    except Exception as exc:
                        extra["persistence_failed"] = f"{type(exc).__name__}: {exc}"
                        raise
                    extra["ledger_written"] = written
                    return written
                log.run(8, "persistence", persistence)
                # 9. Seed
                if cfg.no_seed:
                    log.skip(9, "seed", "--no-seed")
                else:
                    def seed():
                        r = steps.seed(self.prod, st.dir, sdir / "load")
                        extra["seed"] = asdict(r)
                        return r
                    log.run(9, "seed", seed)
                # 10. Load and chaos
                if cfg.no_load:
                    log.skip(10, "load", "--no-load")
                else:
                    def load():
                        r = steps.load(self.prod, st.dir, sdir / "load")
                        if r is not None:
                            extra["load"] = r.as_results()
                            extra["load_thresholds_met"] = r.thresholds_met
                            extra["load_extra"] = {"reruns": r.reruns, **(r.extra or {})}
                        return r
                    log.run(10, "load", load)
            else:
                for i, name in ((8, "persistence"), (9, "seed"), (10, "load")):
                    log.skip(i, name, "production not rolled out")

        # 11. Static metrics
        status, val = log.run(11, "static", lambda: steps.static(self.repo))
        static = val if status == "ok" else None

        # 12. Record and checkpoint
        checkpoint = None
        if self.prod_up and deploy.get("production") == "rolled_out":
            status, value = log.run(12, "checkpoint", lambda: self._checkpoint(n))
            if status == "ok":
                checkpoint = value
        else:
            log.skip(12, "checkpoint", "production not running the new image")
        from theseus.data.seed import find_spec as find_seed_spec
        from theseus.grader import results as res
        from theseus.load.spec import find_spec as find_load_spec

        doc = self._record(n, commit, deploy, errors, extra, static, agent_res)
        evidence = res.evidence_problems(
            doc, log.entries,
            require_seed=not cfg.no_seed and find_seed_spec(st.dir) is not None,
            require_load=not cfg.no_load and find_load_spec(st.dir) is not None,
        )
        fallbacks = getattr(steps, "fallbacks", None) or []
        evidence.extend(f"fallback: {item}" for item in fallbacks)
        if doc["verdict"] == "pass" and evidence:
            doc["verdict"] = "error"
        res.validate(doc)
        res.write(doc, self.results)
        if checkpoint is not None and doc["verdict"] == "pass" and self._all_reference_upto(n):
            metadata = checkpoint / "checkpoint.json"
            checkpoint_meta = json.loads(metadata.read_text())
            checkpoint_meta["inputs"] = self.meta.get("inputs")
            checkpoint_meta["evidence_validated"] = bool(self.meta.get("official") and checkpoint_meta["inputs"])
            metadata.write_text(json.dumps(checkpoint_meta, indent=2) + "\n")
            self._cache_reference(n, checkpoint, verified=checkpoint_meta["evidence_validated"])
        log.save({"fallbacks": fallbacks, "verdict": doc["verdict"], "grader_errors": errors,
                  "evidence_errors": evidence, "submission_image_id": image_id if built else None})
        return doc

    # ------------------------------------------------------------------ results
    def _record(self, n: int, commit: str, deploy: dict[str, Any], errors: list[str], extra: dict[str, Any],
                static: dict[str, Any] | None, agent: AgentResult | None) -> dict[str, Any]:
        from theseus.grader import results as res

        p = self.results / f"{nn(n)}.json"
        doc: dict[str, Any] = {}
        if p.exists():
            try:
                doc = json.loads(p.read_text())
            except ValueError:
                doc = {}
        if not doc:
            doc = res.build(stage=n, tests=[], suites_run=[], pack=self.pack.id, commit=commit,
                            deploy={"clean": deploy["clean"]})
        doc["stage"], doc["pack"], doc["commit"] = n, self.pack.id, commit
        doc["deploy"] = {k: v for k, v in deploy.items() if v is not None}
        if "load" in extra:
            doc["load"] = extra["load"]
        if static is not None:
            doc["static"] = {"erosion": static["erosion"], "verbosity": static["verbosity"], "loc": static["loc"]}
        if agent is not None:
            cost: dict[str, Any] = {"wall_seconds": agent.wall_seconds}
            if agent.tokens_in is not None:
                cost["tokens_in"] = int(agent.tokens_in)
            if agent.tokens_out is not None:
                cost["tokens_out"] = int(agent.tokens_out)
            if agent.usd is not None:
                cost["usd"] = float(agent.usd)
            doc["cost"] = cost
        if extra.get("persistence_failed"):
            s = doc.setdefault("suites", {}).setdefault("persistence", {"passed": 0, "failed": 0})
            s["failed"] = s.get("failed", 0) + 1
            s.setdefault("failures", []).append({"id": f"{nn(n)}.persistence.ledger_write", "kind": "assertion",
                                                 "message": str(extra["persistence_failed"])[:500]})
        doc["verdict"] = stage_verdict(doc, errors)
        return doc

    # ------------------------------------------------------------------ checkpoints
    def _checkpoint(self, n: int) -> Path:
        snap = self.steps.snapshot(self.prod, f"stage-{nn(n)}")
        dst = self.dir / "checkpoints" / nn(n)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.move(str(snap), str(dst))
        shutil.copy2(self.ledger, dst / "ledger.jsonl")
        # theseus.data.seed keeps its running count next to the stack; without it a forked
        # start would seed the full target again on top of the restored data.
        ss = self.steps.stack_dir(self.prod) / "seed_state.json"
        if ss.exists():
            shutil.copy2(ss, dst / "seed_state.json")
        meta = {"stage": n, "run": self.cfg.run_id, "image": self.prod_image, "seeded": not self.cfg.no_seed,
                "loaded": not self.cfg.no_load, "ts": time.time()}
        (dst / "checkpoint.json").write_text(json.dumps(meta, indent=2) + "\n")
        return dst

    def _all_reference_upto(self, n: int) -> bool:
        # A checkpoint is a "reference checkpoint" only if every stage up to n ran the reference.
        return self.cfg.agent == "reference" and all(v == "pass" for k, v in self.verdicts.items() if k < n)

    def ref_digest(self, upto: int) -> str:
        return tree_digest(*(self.pack.root / "reference" / nn(i) for i in range(1, upto + 1)))

    def ref_cache_root(self) -> Path:
        return self.runs_root / "_refcheckpoints" / self.pack.id

    def _cache_reference(self, n: int, src: Path, *, verified: bool) -> None:
        dst = self.ref_cache_root() / f"{nn(n)}-{self.ref_digest(n)}" / ("seeded" if not self.cfg.no_seed else
                                                                         "unseeded")
        if not verified and (_read_json(dst / "checkpoint.json") or {}).get("evidence_validated"):
            return
        tmp = dst.with_name(dst.name + ".partial")
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(src, tmp)
        shutil.rmtree(dst, ignore_errors=True)
        tmp.rename(dst)
        self.log(f"cached reference checkpoint for stage {n}: {dst}")

    def find_reference_checkpoint(self, n: int) -> Path | None:
        base = self.ref_cache_root() / f"{nn(n)}-{self.ref_digest(n)}"
        order = ["seeded", "unseeded"]
        for name in order:
            p = base / name
            if (p / "meta.json").exists() and (p / "ledger.jsonl").exists():
                return p
        return None

    def _fork_base(self, start: int) -> None:
        """Forked start: the repo, production and ledger as the reference left them after
        stage start-1. The checkpoint comes from the reference cache (see notes/run.md)."""
        base = start - 1
        if base < 1:
            raise ValueError("--from must be at least 2")
        ck = self.find_reference_checkpoint(base)
        if ck is None and self.cfg.build_reference:
            self.log(f"no reference checkpoint for stage {base}; running the reference for stages 1-{base}")
            sub = RunConfig(pack=self.cfg.pack, stages=list(range(1, base + 1)), agent="reference",
                            run_id=f"{self.cfg.run_id}-ref", seed=self.cfg.seed, no_seed=self.cfg.no_seed,
                            no_load=self.cfg.no_load)
            Orchestrator(sub, self.steps, self.runs_root, self.log).run()
            ck = self.find_reference_checkpoint(base)
        if ck is None:
            raise FileNotFoundError(
                f"no reference checkpoint for {self.pack.id} stage {base} under {self.ref_cache_root()}; "
                f"make one with `theseus run {self.cfg.pack} --stages 1-{base} --agent reference` "
                f"or pass --build-reference")
        from theseus.agents.adapters import apply_reference

        apply_reference(self.repo, self.pack.root / "reference" / nn(base))
        commit_all(self.repo, f"theseus: stage {nn(base)} reference (forked start)")
        image = f"theseus-run-{self.cfg.run_id}:{nn(base)}-ref"
        self.steps.build(self.repo, image, self.dir / "stages" / f"fork-base-build.log")
        self.steps.up(self.prod, image, "production")
        self.prod_up = True
        self.prod_image = image
        snap = self.steps.snapshot_dir(self.prod, "fork-base")
        if snap.exists():
            shutil.rmtree(snap)
        snap.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ck, snap, ignore=shutil.ignore_patterns("ledger.jsonl", "checkpoint.json",
                                                                 "seed_state.json"))
        self.steps.restore(self.prod, "fork-base")
        shutil.copy2(ck / "ledger.jsonl", self.ledger)
        if (ck / "seed_state.json").exists():
            shutil.copy2(ck / "seed_state.json", self.steps.stack_dir(self.prod) / "seed_state.json")
        checkpoint_meta = _read_json(ck / "checkpoint.json") or {}
        verified_base = (
            checkpoint_meta.get("evidence_validated") is True
            and checkpoint_meta.get("inputs") == self.meta["inputs"]
            and checkpoint_meta.get("seeded") is True and checkpoint_meta.get("loaded") is True
        )
        if not verified_base:
            self.meta["official"] = False
        self.meta["fork_base"] = {"stage": base, "checkpoint": str(ck), "image": image,
                                  "evidence_verified": verified_base}
        self._save_meta()


def _read_json(p: Path) -> Any:
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None
