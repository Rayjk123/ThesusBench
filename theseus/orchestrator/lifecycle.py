"""The run loop (R1): the 12-step stage lifecycle from the build spec, continuous and
forked starts, Horizon and the pass rule. See notes/run.md for the design decisions.

Run directory (CONTRACTS.md section 13):

    runs/<run>/run.json, repo/, ledger.jsonl, results/NN.json, stages/NN/{agent,grade,load}/,
    stages/NN/rollout.json, stages/NN/steps.json, checkpoints/NN/, report.html, report.json
"""
from __future__ import annotations

import hashlib
import json
import math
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
from theseus.env import diagnostics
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
    retries: int = 0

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


def stage_verdict(doc: dict[str, Any], errors: list[str]) -> str:
    from theseus.grader.results import apply_verdict

    scored = dict(doc)
    apply_verdict(scored, errors, require_production=True)
    return scored["verdict"]


def _verdicts(doc: dict[str, Any]) -> dict[str, str]:
    return {key: doc[key] for key in ("verdict", "functional_verdict", "performance_verdict") if key in doc}


def _rollout_diagnostic(path: Path, image: str, started: float) -> dict[str, Any]:
    for line in reversed(diagnostics.tail(path).splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("event") == "rolling_deploy_failed"
                and event.get("image") == image and isinstance(event.get("ts"), (float, int))
                and event["ts"] >= started):
            detail = event.get("diagnostic")
            return {**(detail if isinstance(detail, dict) else {}), "readiness_seconds": event.get("readiness_seconds")}
    return {}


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
        if not 0 <= cfg.retries <= 2:
            raise ValueError("retries must be between zero and two")
        if cfg.retries and cfg.agent == "reference":
            raise ValueError("reference runs use a single implementation per stage")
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
            "verdicts": {}, "functional_verdicts": {}, "performance_verdicts": {},
            "stopped_early": None, "fork_base": None,
            "inputs": inputs(self.pack.root),
        }
        if cfg.retries:
            self.meta.update(retries=cfg.retries, retries_used=0, attempts={},
                             first_attempt_horizon=cfg.start - 1, keep_production=cfg.keep_production)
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
        except Exception:
            if cfg.retries and (self.repo / ".git").exists():
                self.meta["interrupted"] = time.time()
            raise
        finally:
            self._finish()
        return self._report()

    def _stages(self, todo: list[int]) -> None:
        cfg = self.cfg
        for n in todo:
            self.log(f"=== stage {n}")
            doc = self._stage_with_repairs(n) if cfg.retries else self.stage(n)
            self._register_stage_verdict(n, doc)
            self.meta["horizon"] = horizon(self.verdicts, cfg.start)
            self._save_meta()
            self.log(f"=== stage {n}: verdict {doc['verdict']}, horizon {self.meta['horizon']}")
            lost_writes = (doc.get("load") or {}).get("lost_writes", 0)
            if doc["verdict"] != "pass" and (not cfg.keep_going or lost_writes):
                rest = [s for s in cfg.stages if s > n]
                if rest:
                    self.meta["stopped_early"] = f"stage {n} failed; not run: {rest}"
                break

    def _register_stage_verdict(self, n: int, doc: dict[str, Any]) -> None:
        self.verdicts[n] = doc["verdict"]
        for key, value in _verdicts(doc).items():
            self.meta.setdefault(f"{key}s", {})[nn(n)] = value
        if doc["verdict"] == "error":
            self.meta["official"] = False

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

    def _repair_feedback(self, doc: dict[str, Any], deployment_diagnostics: dict | None = None) -> str:
        deploy = doc.get("deploy") or {}
        details = deployment_diagnostics or {}
        lines = ["Revise the existing implementation and submit it again."]
        if deploy.get("clean") == "build_failed":
            lines.append("- The submitted image could not be built. Check the root Dockerfile and dependency installation.")
        elif deploy.get("clean") == "unhealthy":
            seconds = details.get("clean_startup", {}).get("readiness_seconds")
            limit = f" within {seconds} seconds" if seconds in (120, 180) else ""
            lines.append(f"- The service did not become healthy on a clean database{limit}. Check startup and /healthz.")
        if deploy.get("production") == "rolled_back":
            production = details.get("production_startup", {})
            phase = production.get("phase")
            seconds = production.get("readiness_seconds")
            limit = f" within {seconds} seconds" if seconds in (120, 180) else ""
            if phase == "first_startup":
                state = f"did not become healthy{limit}" if limit else "failed"
                lines.append(f"- The first production startup {state}. Check startup and /healthz.")
            elif phase == "rollback":
                lines.append("- The production rollout was rolled back.")
                if limit:
                    lines.append(f"  - A new replica did not become ready{limit}.")
                lines.append("  - Check /healthz and startup against the existing database within the 120-second per-replica readiness budget.")
            else:
                lines.append("- The production rollout failed. Check startup and /healthz against the existing database.")
        for phase, name in (("build", "Build"), ("clean_startup", "Clean startup"),
                            ("production_startup", "Production")):
            description = diagnostics.describe(details.get(phase, {}))
            if description:
                lines.append(f"  - {name} diagnostic. {description}")
        load = doc.get("load") or {}
        if (doc.get("delivery") or {}).get("passed") is False:
            lines.append("- A large account’s post was missing or duplicated in a sampled follower’s "
                         "ranked or chronological feed at the five-second deadline.")
        unverified = load.get("unverified_writes")
        if type(unverified) is int and unverified > 0:
            writes = "write" if unverified == 1 else "writes"
            lines.append(f"- Readbacks could not verify {unverified} acknowledged {writes} after recovery. "
                         "Check that reads complete and can find acknowledged writes after restarts.")
        steady_error = load.get("error_rate")
        p95_ms = load.get("p95_ms")
        measured = []
        if type(steady_error) in (float, int) and 0 <= steady_error <= 1:
            measured.append(f"steady request error rate {steady_error:.2%}")
        if type(p95_ms) in (float, int) and math.isfinite(p95_ms) and p95_ms >= 0:
            measured.append(f"p95 latency {p95_ms:.4g} ms")
        if load.get("thresholds_met") is False or (type(steady_error) in (float, int) and steady_error >= 1):
            metrics = f" ({', '.join(measured)})" if measured else ""
            lines.append(f"- Load performance missed the benchmark thresholds{metrics}. "
                         "Check request latency and error rates under the stage's load profile.")
        for name, suite in doc.get("suites", {}).items():
            failed = suite.get("failed", 0)
            if failed:
                lines.append(f"- {name.capitalize()} checks failed ({failed} of {suite['passed'] + failed}).")
                # Test names, assertion text and candidate-controlled responses stay private.
                titles = {stage.number: stage.title for stage in self.pack.stages}
                symptoms = {
                    "contract": "response violated the API contract",
                    "timeout": "operation timed out",
                    "assertion": "observed behavior did not match the requirement",
                }
                topics = (
                    ("invalid malformed validation missing injection payload unknown", "request validation"),
                    ("order sort tiebreak newest rank", "result ordering"),
                    ("limit cursor offset paging page", "pagination and limits"),
                    ("freshness replica stale", "visibility after writes"),
                    ("auth token permission forbidden private block", "access control"),
                    ("delete deleted", "deletion"),
                    ("edit edited history", "edits and history"),
                    ("persist ledger migration", "previously saved data"),
                )
                hints = set()
                for failure in suite.get("failures", []):
                    key = failure.get("id", "").split("[", 1)[0]
                    prefix = key.partition(".")[0]
                    stage_id = int(prefix) if re.fullmatch(r"[0-9]{1,4}", prefix) else doc["stage"]
                    title = titles.get(stage_id, "Current ticket")
                    words = set(re.findall("[a-z]+", key.lower()))
                    topic = next((label for tags, label in topics if words.intersection(tags.split())), None)
                    area = f"{title} ({topic})" if topic else title
                    symptom = symptoms.get(failure.get("kind"), "operation raised an error")
                    hints.add(f"  - {area} — {symptom}.")
                lines.extend(sorted(hints)[:6])
        return "\n".join(lines)

    @staticmethod
    def _usage(doc: dict[str, Any]) -> dict[str, Any]:
        tokens_in, tokens_out = doc.get("tokens_in"), doc.get("tokens_out")
        tokens = tokens_in + tokens_out if tokens_in is not None and tokens_out is not None else None
        return {"wall_seconds": doc.get("wall_seconds"), "usd": doc.get("usd"),
                "tokens": tokens, "tokens_in": tokens_in, "tokens_out": tokens_out}

    def _remaining_budget(self, n: int) -> Budget | None:
        remaining = asdict(self.cfg.budget)
        records = self.meta["attempts"].get(nn(n), []) + self.meta.get("interrupted_attempts", {}).get(nn(n), [])
        for record in records:
            for key, maximum in remaining.items():
                if maximum is None:
                    continue
                used = record["usage"].get(key)
                if used is None and self.cfg.agent != "external":
                    # A bounded meter must be known before allocating more.
                    return None
                remaining[key] = maximum - (used or 0)
        if any(value is not None and value <= 0 for value in remaining.values()):
            return None
        return Budget(**remaining)

    def _save_attempt(self, n: int, number: int, budget: Budget, doc: dict[str, Any]) -> None:
        attempt = {
            "attempt": number, "commit": doc["commit"], **_verdicts(doc),
            "budget": asdict(budget), "usage": self._usage(doc.get("cost", {})),
            "reason": None, "artifact_path": ".",
        }
        if (doc.get("load") or {}).get("lost_writes"):
            attempt["reason"] = "Acknowledged writes were lost."
        elif doc["verdict"] == "error":
            attempt["reason"] = "Evaluation could not establish a verdict."
        elif doc["verdict"] == "fail":
            steps = _read_json(self.dir / "stages" / nn(n) / "steps.json") or {}
            attempt["reason"] = self._repair_feedback(doc, steps.get("deployment_diagnostics"))
        self.meta["attempts"].setdefault(nn(n), []).append(attempt)
        first = {int(stage): records[0]["verdict"] for stage, records in self.meta["attempts"].items() if records}
        self.meta["first_attempt_horizon"] = horizon(first, self.cfg.start)
        self.meta["retries_used"] = sum(
            sum(record["verdict"] != "error" for record in records[1:])
            for records in self.meta["attempts"].values()
        )
        self.meta.pop("active_attempt", None)
        self._save_meta()

    def _archive_attempt(self, n: int, relative: str) -> None:
        self._move_attempt_artifacts(n, ".", relative)

    def _move_attempt_artifacts(self, n: int, start: str, end: str) -> None:
        stage = nn(n)
        for name in (f"stages/{stage}", f"results/{stage}.json",
                     f"results/{stage}.tests.json", f"checkpoints/{stage}"):
            source, destination = self.dir / start / name, self.dir / end / name
            if source.exists() and not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                source.rename(destination)

    def _reset_to_stage_base(self, n: int) -> None:
        checkpoint = max((s for s in self.cfg.stages if s < n and
                          (self.dir / "checkpoints" / nn(s) / "checkpoint.json").exists()), default=None)
        fork = self.meta.get("fork_base")
        self.steps.down(self.prod)
        self.prod_up = False
        self.prod_image = None
        if checkpoint is not None:
            self._restore_production(checkpoint)
        elif fork:
            self._restore_checkpoint(Path(fork["checkpoint"]), fork["image"], "fork-base")
        elif n == self.cfg.start or not self.ledger.stat().st_size:
            self.ledger.write_text("")
            (self.steps.stack_dir(self.prod) / "seed_state.json").unlink(missing_ok=True)
        else:
            raise RuntimeError("before-stage production checkpoint is unavailable")

    def _stage_with_repairs(self, n: int) -> dict[str, Any]:
        entries = self.meta["attempts"].setdefault(nn(n), [])
        while True:
            budget = self._remaining_budget(n)
            previous = entries[-1] if entries else None
            if previous is not None:
                if previous["artifact_path"] == ".":
                    doc = _read_json(self.results / f"{nn(n)}.json")
                else:
                    self._archive_attempt(n, previous["artifact_path"])
                    doc = _read_json(self.dir / previous["artifact_path"] / "results" / f"{nn(n)}.json")
                if (previous["verdict"] != "fail" or len(entries) > self.cfg.retries or
                        (doc.get("load") or {}).get("lost_writes") or budget is None):
                    if previous["artifact_path"] != ".":
                        self._move_attempt_artifacts(n, previous["artifact_path"], ".")
                        previous["artifact_path"] = "."
                        self._save_meta()
                    return doc
                previous["artifact_path"] = f"attempts/{nn(n)}/{nn(previous['attempt'])}"
                self._save_meta()
                self._archive_attempt(n, previous["artifact_path"])
                self._reset_to_stage_base(n)
                self.log(f"=== stage {n}: repair {len(entries)} of {self.cfg.retries}")
            if budget is None:
                from theseus.grader import results as res

                error = "Stage budget could not be verified after interruption."
                doc = res.build(stage=n, tests=[], suites_run=[], pack=self.pack.id, errors=[error],
                                deploy={"clean": "skipped", "production": "skipped"})
                res.write(doc, self.results, errors=[error])
                stage_dir = self.dir / "stages" / nn(n)
                stage_dir.mkdir(parents=True, exist_ok=True)
                StepLog(stage_dir / "steps.json").save({**_verdicts(doc), "evidence_errors": [error]})
                return doc
            attempt = len(entries) + 1
            self.meta["active_attempt"] = {"stage": n, "attempt": attempt, "budget": asdict(budget),
                                           "started": time.time()}
            self._save_meta()
            doc = self.stage(n, attempt=attempt, budget=budget, feedback=previous["reason"] if previous else None)
            self._save_attempt(n, attempt, budget, doc)

    def _resume_repairs(self, meta: dict[str, Any]) -> dict[str, Any]:
        self.meta = meta
        self.meta["finished"] = None
        self.verdicts = {int(stage): verdict for stage, verdict in meta["verdicts"].items()}
        try:
            active = self.meta.get("active_attempt")
            if active:
                self._recover_attempt(active)
            if self.cfg.from_stage and not self.meta["fork_base"]:
                self._fork_base(self.cfg.from_stage)
            todo = [n for n in self.cfg.stages if n not in self.verdicts]
            # A stage can finish grading just before process interruption. Use
            # its final checkpoint so the next ticket starts from the right DB.
            if todo:
                n = todo[0]
                records = self.meta["attempts"].get(nn(n), [])
                if records and records[-1]["artifact_path"] == ".":
                    last_record = records[-1]
                    if last_record["verdict"] != "fail" or len(records) > self.cfg.retries or (
                        (_read_json(self.results / f"{nn(n)}.json").get("load") or {}).get("lost_writes")
                    ) or self._remaining_budget(n) is None:
                        self._register_stage_verdict(n, _read_json(self.results / f"{nn(n)}.json"))
                        todo = todo[1:]
            self.meta.setdefault("resumed", []).append({"ts": time.time(), "from_stage": todo[0] if todo else None})
            self._save_meta()
            last = max(self.verdicts, default=None)
            if last is not None:
                doc = _read_json(self.results / f"{nn(last)}.json")
                if self.verdicts[last] != "pass" and (
                        not self.cfg.keep_going or (doc.get("load") or {}).get("lost_writes")):
                    todo = []
            if todo:
                self._reset_to_stage_base(todo[0])
                self._stages(todo)
        except (KeyboardInterrupt, Exception):
            self.meta["interrupted"] = time.time()
            raise
        finally:
            self._finish()
        return self._report()

    def _recover_attempt(self, active: dict[str, Any]) -> None:
        n = active["stage"]
        stage = nn(n)
        stage_dir = self.dir / "stages" / stage
        doc = _read_json(self.results / f"{stage}.json")
        steps = _read_json(stage_dir / "steps.json") or {}
        budget = Budget(**active["budget"])
        if doc and _verdicts(steps) == _verdicts(doc):
            self._save_attempt(n, active["attempt"], budget, doc)
            return
        history = self.meta.setdefault("interrupted_attempts", {}).setdefault(stage, [])
        usage = self._usage(_read_json(stage_dir / "agent" / "agent.json") or {})
        if usage["wall_seconds"] is None:
            usage["wall_seconds"] = min(budget.wall_seconds, max(0, time.time() - active["started"]))
        relative = f"attempts/{stage}/interrupted-{nn(len(history) + 1)}"
        self._archive_attempt(n, relative)
        history.append({"attempt": active["attempt"], "budget": active["budget"], "usage": usage,
                        "artifact_path": relative})
        self.meta["official"] = False
        self.meta.pop("active_attempt", None)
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
                        model=meta.get("model"), retries=meta.get("retries", 0),
                        keep_production=meta.get("keep_production", False))
        o = cls(cfg, steps, runs_root or run_dir.parent, log)
        if meta.get("inputs") is not None and meta["inputs"] != inputs(o.pack.root):
            raise RuntimeError("Run inputs changed. Restore the original checkout and runtime before resuming.")
        if meta.get("inputs") is None:
            # Legacy runs remain debuggable and lack an original manifest to compare.
            meta["official"] = False
        o._cleanup_strays()
        if cfg.retries:
            return o._resume_repairs(meta)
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
        for n in done:
            o._register_stage_verdict(n, _read_json(o.results / f"{nn(n)}.json"))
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
            confirmed_loss = any(
                "functional_verdict" in doc and (doc.get("load") or {}).get("lost_writes")
                for doc in (_read_json(o.results / f"{nn(n)}.json") for n in done)
            )
            if todo and not confirmed_loss and (cfg.keep_going or stop is None):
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
        self._restore_checkpoint(ck, image, "resume")
        self.log(f"production restored from checkpoint {nn(n)} ({image})")

    def _configure(self, stack: str, stage: int) -> None:
        if hasattr(self.steps, "configure_services"):
            self.steps.configure_services(stack, self.pack.stage(stage).services)

    def _restore_checkpoint(self, ck: Path, image: str, snapshot: str) -> None:
        self._configure(self.prod, int(_read_json(ck / "checkpoint.json")["stage"]))
        self.steps.up(self.prod, image, "production")
        self.prod_up = True
        self.prod_image = image
        snap = self.steps.snapshot_dir(self.prod, snapshot)
        if snap.exists():
            shutil.rmtree(snap)
        snap.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ck, snap, ignore=shutil.ignore_patterns("ledger.jsonl", "checkpoint.json", "seed_state.json"))
        self.steps.restore(self.prod, snapshot)
        shutil.copy2(ck / "ledger.jsonl", self.ledger)
        ss = self.steps.stack_dir(self.prod) / "seed_state.json"
        if (ck / "seed_state.json").exists():
            shutil.copy2(ck / "seed_state.json", ss)
        else:
            ss.unlink(missing_ok=True)

    def _save_meta(self) -> None:
        path = self.dir / "run.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.meta, indent=2) + "\n")
        temporary.replace(path)

    def _down_quiet(self, stack: str) -> None:
        try:
            self.steps.down(stack)
        except Exception as e:  # noqa: BLE001
            self.log(f"down {stack}: {type(e).__name__}: {e}")

    # ------------------------------------------------------------------ one stage
    def stage(self, n: int, *, attempt: int = 1, budget: Budget | None = None,
              feedback: str | None = None) -> dict[str, Any]:
        cfg, steps = self.cfg, self.steps
        sdir = self.dir / "stages" / nn(n)
        for d in ("agent", "grade", "load"):
            (sdir / d).mkdir(parents=True, exist_ok=True)
        log = StepLog(sdir / "steps.json")
        steps.fallbacks = [] if hasattr(steps, "fallbacks") else None
        st = self.pack.stage(n)
        for stack in (self.prod, self.clean, self.working):
            self._configure(stack, n)
        prev_dir = self.pack.stage(n - 1).dir if any(s.number == n - 1 for s in self.pack.stages) else None
        errors: list[str] = []
        deploy: dict[str, Any] = {"clean": "skipped", "production": "skipped"}
        extra: dict[str, Any] = {}
        deployment_diagnostics: dict[str, Any] = {}

        # 1. Present
        def present():
            ticket = self.pack.render_ticket(n)
            if feedback:
                ticket += "\n\n## Previous submission\n\n" + feedback + "\n"
            (self.repo / "TICKET.md").write_text(ticket)
            (self.repo / "openapi.yaml").write_text(self.pack.openapi_yaml(n))
            (self.repo / "INFRA.md").write_text(infra_md(self.pack.root, st.services))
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
                agent_res = steps.run_agent(cfg.agent, self.repo, n, cfg.run_id, budget or cfg.budget, sdir / "agent",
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
        if attempt > 1:
            image_tag += f"-attempt-{attempt}"
        build_log = sdir / "build.log"
        status, image_id = log.run(4, "build", lambda: steps.build(self.repo, image_tag, build_log))
        built = status == "ok"
        if not built:
            diagnostic = diagnostics.from_exception(image_id, diagnostics.tail(build_log))
            if isinstance(image_id, FileNotFoundError) and not (self.repo / "Dockerfile").is_file():
                diagnostic["kind"] = "missing_dockerfile"
            deployment_diagnostics["build"] = diagnostic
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
                deployment_diagnostics["clean_startup"] = {
                    **diagnostics.from_exception(val),
                    "readiness_seconds": diagnostics.readiness_timeout(val, self.clean),
                }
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
            first_startup = not self.prod_up
            rollout_started = time.time()
            status, outcome = log.run(7, "rollout", rollout)
            if status != "ok":
                deploy["production"] = "rolled_back"
                deployment_diagnostics["production_startup"] = {
                    **diagnostics.from_exception(outcome),
                    "phase": "first_startup" if first_startup else "rollout",
                    "readiness_seconds": diagnostics.readiness_timeout(outcome, self.prod),
                }
            elif outcome["rolled_back"]:
                deployment_diagnostics["production_startup"] = {
                    **_rollout_diagnostic(steps.stack_dir(self.prod) / "env-events.jsonl", image_tag, rollout_started),
                    "phase": "rollback",
                }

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
                        if self.pack.id == "twitter" and n == 18 and not cfg.no_seed:
                            from theseus.data import delivery

                            endpoint = _read_json(steps.stack_dir(self.prod) / "endpoints.json")["lb"]
                            observations = delivery.sample(endpoint)
                            (sdir / "load" / "delivery.json").write_text(json.dumps(observations, indent=2))
                            extra["delivery"] = delivery.summary(observations)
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
        load_spec = None if cfg.no_load else find_load_spec(st.dir)
        require_load = load_spec is not None
        evidence = res.evidence_problems(
            doc, log.entries,
            require_seed=not cfg.no_seed and find_seed_spec(st.dir) is not None,
            require_load=require_load,
        )
        fallbacks = getattr(steps, "fallbacks", None) or []
        evidence.extend(f"fallback: {item}" for item in fallbacks)
        failed_steps = {entry["name"]: entry["status"] for entry in log.entries if entry["status"] != "ok"}
        # An explicit evaluator fault does not consume a repair even when another
        # check already failed. Unavailable downstream checks skipped after a
        # candidate build/rollout failure are ordinary consequences of that failure.
        blocked = any(value == "unavailable" for value in failed_steps.values()) or any(
            failed_steps.get(name) == "failed"
            for name in ("present", "agent", "freeze", "clean_suites", "seed", "load", "checkpoint")
        ) or (failed_steps.get("persistence") == "failed" and not extra.get("persistence_failed"))
        missing_load = require_load and deploy["production"] == "rolled_out" and "no complete load result" in evidence
        from theseus.env.stack import BuildProxyUnavailable

        if ((doc["verdict"] == "pass" and evidence) or (cfg.retries and (blocked or fallbacks))
                or missing_load or isinstance(image_id, BuildProxyUnavailable)):
            res.apply_verdict(doc, [*errors, *(evidence or ["Required evaluation evidence unavailable."])],
                              require_production=True)
        if load_spec and not cfg.no_seed and doc["verdict"] == doc["performance_verdict"] == "pass":
            from theseus.load.stretch import score

            bonus = score(load_spec, extra.get("load_extra", {}))
            if bonus is not None:
                doc["stretch"] = bonus
        res.validate(doc)
        res.write(doc, self.results)
        if checkpoint is not None and doc["verdict"] == "pass" and self._all_reference_upto(n):
            metadata = checkpoint / "checkpoint.json"
            checkpoint_meta = json.loads(metadata.read_text())
            checkpoint_meta["inputs"] = self.meta.get("inputs")
            checkpoint_meta["evidence_validated"] = bool(self.meta.get("official") and checkpoint_meta["inputs"])
            metadata.write_text(json.dumps(checkpoint_meta, indent=2) + "\n")
            self._cache_reference(n, checkpoint, verified=checkpoint_meta["evidence_validated"])
        log.save({"fallbacks": fallbacks, **_verdicts(doc), "grader_errors": errors,
                  "evidence_errors": evidence, "submission_image_id": image_id if built else None,
                  "deployment_diagnostics": deployment_diagnostics})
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
        if "delivery" in extra:
            doc["delivery"] = extra["delivery"]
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
        res.apply_verdict(doc, errors, require_production=True)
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
        self._configure(self.prod, int(_read_json(ck / "checkpoint.json")["stage"]))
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
