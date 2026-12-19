"""Preregister and audit a continuous Twitter Stages 1–5 comparison."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from statistics import median
from typing import Annotated

import typer

from theseus.agents import credentials, profiles, proxyctl
from theseus.agents.runner import UPSTREAM_ENV, UPSTREAM_NET_ENV
from theseus.env import dockercli
from theseus.env.stack import runs_dir
from theseus.grader.results import MIN_PASS_RATE, apply_verdict, evidence_problems, is_security_test
from theseus.orchestrator.lifecycle import horizon
from theseus.report import efficiency
from theseus.orchestrator.provenance import ROOT, inputs

app = typer.Typer(no_args_is_help=True, add_completion=False)
PACK = ROOT / "packs" / "twitter"
STAGES = list(range(1, 6))
OVERRIDES = (UPSTREAM_ENV, UPSTREAM_NET_ENV, "THESEUS_PROXY_OAUTH_BETA", "THESEUS_K6_IMAGE",
             "THESEUS_BUILD_MODE", "PYTEST_ADDOPTS")
COMPONENTS = ("functional_verdict", "performance_verdict")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def _checkout() -> str:
    if _git("status", "--porcelain"):
        raise typer.BadParameter("Commit or set aside checkout changes before using comparison inputs.")
    return _git("rev-parse", "HEAD")


def _system(spec: str) -> dict:
    name, sep, selection = spec.partition("=")
    fields = selection.split(":")
    if (not sep or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,11}", name)
            or len(fields) not in (2, 3) or fields[0] not in {"codex", "claude_code"}
            or not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", s) for s in fields[1:])):
        raise typer.BadParameter("Use ID=PROFILE:MODEL[:RESPONSE_MODEL] with a supported cloud profile.")
    profile, model, *response = fields
    config = profiles.load(profile)
    provider = config["model_api"]["provider"]
    snapshot = response[0] if response else model
    prices = proxyctl.load_prices(provider)
    if not all(any(value.startswith(p) for p in prices) for value in (model, snapshot)):
        raise typer.BadParameter("The requested and response model IDs must match the pinned pricing table.")
    return {"id": name, "profile": profile, "model": model, "response_model": snapshot,
            "provider": provider, "scaffold": config["install"]}


def _study(study: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,19}", study):
        raise typer.BadParameter("Use 1–20 lowercase letters, digits, or hyphens for the study name.")
    return runs_dir() / "comparisons" / study


def _schedule(study: str, systems: list[dict], seeds: list[int]) -> list[dict]:
    trials = []
    for index, seed in enumerate(seeds):
        offset = index % len(systems)
        for system in systems[offset:] + systems[:offset]:
            trials.append({"id": f"{study}-{system['id']}-{index + 1:03d}",
                           "system": system["id"], "seed": seed})
    return trials


def _read(path: Path) -> dict:
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict):
        raise TypeError(f"Expected an object in {path.name}")
    return doc


def _write(path: Path, doc: dict, *, new: bool = False) -> None:
    if new:
        with path.open("x") as out:
            json.dump(doc, out, indent=2, allow_nan=False)
            out.write("\n")
    else:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2, allow_nan=False) + "\n")
        tmp.replace(path)


def _load_plan(study: str) -> tuple[Path, dict, str]:
    root = _study(study)
    source = root / "plan.json"
    doc = _read(source)
    systems = doc["systems"]
    rebuilt = [_system(f"{s['id']}={s['profile']}:{s['model']}:{s['response_model']}") for s in systems]
    retries = doc.get("retries", 0)
    if (type(retries) is not int or retries not in range(3)
            or doc["version"] != 1 or doc["study"] != study or doc["stages"] != STAGES or rebuilt != systems
            or doc["trials"] != _schedule(study, systems, doc["seeds"])):
        raise typer.BadParameter("Invalid or mismatched comparison plan.")
    return root, doc, hashlib.sha256(source.read_bytes()).hexdigest()


@app.command()
def plan(
    study: str,
    system: Annotated[list[str], typer.Option(help="Repeat for each ID=PROFILE:MODEL[:RESPONSE_MODEL].")],
    seed: Annotated[list[int], typer.Option(help="Repeat for at least three distinct matched ledger seeds.")],
    runner_class: Annotated[str, typer.Option(help="Describe the dedicated runner class.")],
    minutes: Annotated[float, typer.Option(min=0.01)] = 30,
    usd: Annotated[float, typer.Option(min=0.01)] = 10,
    tokens: Annotated[int, typer.Option(min=1)] = 1_000_000,
    retries: Annotated[int, typer.Option(min=0, max=2, help="Repairs per stage for every system.")] = 2,
) -> None:
    """Freeze the checkout, model snapshots, matched seeds, and per-stage budgets."""
    systems = [_system(s) for s in system]
    if len(systems) < 2 or len({s["id"] for s in systems}) != len(systems):
        raise typer.BadParameter("Declare at least two systems with distinct IDs.")
    if len({(s["profile"], s["response_model"]) for s in systems}) != len(systems):
        raise typer.BadParameter("Each scaffold and response-model combination must be distinct.")
    if len(set(seed)) != len(seed) or not 3 <= len(seed) <= 999:
        raise typer.BadParameter("Declare between three and 999 distinct seeds.")
    if not runner_class.strip() or not math.isfinite(minutes * 60) or not math.isfinite(usd):
        raise typer.BadParameter("Provide a runner class and finite budgets.")
    root = _study(study)
    doc = {
        "version": 1, "study": study, "commit": _checkout(), "inputs": inputs(PACK),
        "pack": "twitter", "stages": STAGES, "track": "continuous", "pack_exposure": "public-practice",
        "history": "candidate Git history, including prior tickets, is available",
        "rollout": "required with live traffic after first deployment",
        "load": "pack-defined seeding, load and scheduled chaos",
        "runner_class": runner_class, "budget": {"wall_seconds": minutes * 60, "usd": usd, "tokens": tokens},
        "systems": systems, "seeds": seed, "trials": _schedule(study, systems, seed), "retries": retries,
    }
    root.mkdir(parents=True, exist_ok=True)
    _write(root / "plan.json", doc, new=True)
    typer.echo(f"Saved {len(doc['trials'])} trial slots to {root / 'plan.json'}")


def _argv(trial: dict, system: dict, budget: dict, retries: int = 0) -> list[str]:
    return ["run", str(PACK), "--stages", "1-5", "--agent", system["profile"], "--model", system["model"],
            "--seed", str(trial["seed"]), "--run-id", trial["id"], "--minutes", str(budget["wall_seconds"] / 60),
            "--usd", str(budget["usd"]), "--tokens", str(budget["tokens"]), "--retries", str(retries)]


@app.command()
def run(study: str, execute: Annotated[bool, typer.Option(help="Make live, potentially billable requests.")] = False) -> None:
    """Display the trial schedule, or run it sequentially with --execute."""
    root, doc, digest = _load_plan(study)
    systems = {s["id"]: s for s in doc["systems"]}
    if not execute:
        for trial in doc["trials"]:
            argv = _argv(trial, systems[trial["system"]], doc["budget"], doc.get("retries", 0))
            typer.echo(shlex.join(["theseus", *argv]))
        return
    if _checkout() != doc["commit"] or inputs(PACK) != doc["inputs"]:
        raise typer.BadParameter("Checkout inputs or Python runtime changed since the study was planned.")
    overrides = [name for name in OVERRIDES if os.environ.get(name)]
    if overrides:
        raise typer.BadParameter(f"Unset comparison overrides: {', '.join(overrides)}")
    kinds = {}
    for system in systems.values():
        profile = profiles.load(system["profile"])
        cred = credentials.resolve(profile)
        if cred is None:
            raise typer.BadParameter(credentials.missing_message(profile))
        if cred.kind != "api_key":
            raise typer.BadParameter("Official comparisons require provider API credentials for consistent access.")
        kinds[system["id"]] = cred.kind
    runner_format = "{{.ServerVersion}} {{.OSType}} {{.Architecture}} {{.NCPU}} {{.MemTotal}}"
    runner = dockercli.run(["info", "--format", runner_format], timeout=30).stdout.strip()
    lock = root / "active"
    lock.mkdir()
    try:
        attempts = root / "attempts"
        attempts.mkdir(exist_ok=True)
        for trial in doc["trials"]:
            rid = trial["id"]
            receipt = attempts / f"{rid}.json"
            if receipt.exists():
                continue
            if (runs_dir() / rid).exists():
                raise typer.BadParameter(f"Unassociated run directory already exists for {rid}.")
            record = {"plan_sha256": digest, "runner": runner, "credential_kind": kinds[trial["system"]],
                      "exit_code": None}
            _write(receipt, record, new=True)
            argv = _argv(trial, systems[trial["system"]], doc["budget"], doc.get("retries", 0))
            record["exit_code"] = subprocess.run(
                [sys.executable, "-c", "from theseus.cli import app; app()", *argv], cwd=ROOT,
                env={**os.environ, "THESEUS_RUNS_DIR": str(runs_dir())}, check=False,
            ).returncode
            _write(receipt, record)
            if record["exit_code"] not in (0, 1):
                raise typer.Exit(record["exit_code"])
            outcome = _attempt(root, trial, doc, digest, systems[trial["system"]])
            if outcome["status"] != "scored":
                typer.echo(f"Stopped after invalid trial {rid}. Use 'theseus compare report {study}' to review it.",
                           err=True)
                raise typer.Exit(1)
    finally:
        lock.rmdir()


def _image_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None


def _observed_candidate_failure(result: dict) -> bool:
    """Require decisive behavioral evidence before scoring a failed submission."""
    if (result.get("load") or {}).get("lost_writes", 0) > 0:
        return True
    for name, suite in result.get("suites", {}).items():
        assertions = sum(f.get("kind") in {"assertion", "contract"} for f in suite.get("failures", []))
        if not assertions:
            continue
        if name == "security" or any(
            is_security_test(f.get("id", "")) and f.get("kind") in {"assertion", "contract"}
            for f in suite.get("failures", [])
        ):
            return True
        if suite.get("critical_failed", 0) and assertions == suite["failed"]:
            return True
        if name in MIN_PASS_RATE and suite["passed"] / (suite["passed"] + assertions) < MIN_PASS_RATE[name]:
            return True
    return False


def _load_audit(result: dict, sidecar: dict, *, split: bool) -> tuple[bool | None, list[str]]:
    load = result.get("load") or {}
    thresholds_met = sidecar.get("thresholds_met")
    if type(thresholds_met) is not bool:
        return None, ["missing load threshold outcome"]
    problems = []
    if sidecar.get("load") != load or (split and load.get("thresholds_met") is not thresholds_met):
        problems.append("load result disagrees with its sidecar")
    if split:
        extra = sidecar.get("extra") or {}
        counts = extra.get("lost_writes")
        reruns = sidecar.get("reruns")
        if (type(reruns) is not int or reruns not in (0, 1) or not isinstance(counts, list)
                or len(counts) != reruns + 1 or any(not isinstance(c, dict) or
                    any(type(c.get(k)) is not int or c[k] < 0 for k in ("lost", "unverified"))
                    for c in counts)):
            problems.append("missing load write verification evidence")
        elif (sum(c["lost"] for c in counts) != load.get("lost_writes")
              or sum(c["unverified"] for c in counts) != load.get("unverified_writes")
              or any(c.get("verification_error") for c in counts) != load.get("verification_error", False)):
            problems.append("load write counts disagree with verification evidence")
        measurements = extra.get("attempts") or []
        chosen = extra.get("chosen_attempt")
        checks = extra.get("checks")
        if (not isinstance(measurements, list) or type(reruns) is not int or len(measurements) != reruns + 1
                or type(chosen) is not int or not 1 <= chosen <= len(measurements)
                or not isinstance(checks, list)
                or any(not isinstance(check, dict) or type(check.get("met")) is not bool for check in checks)
                or all(check["met"] for check in checks) != thresholds_met
                or measurements[chosen - 1] != {"checks": checks, "thresholds_met": thresholds_met}):
            problems.append("load threshold outcome disagrees with measurement evidence")
    return thresholds_met, problems


def _stage(rdir: Path, n: int, verdict: str, system: dict) -> tuple[dict, list[str]]:
    label = f"{n:02d}"
    directory = rdir / "stages" / label
    agent_dir = directory / "agent"
    agent = _read(agent_dir / "agent.json")
    steps = _read(directory / "steps.json")
    result = _read(rdir / "results" / f"{label}.json")
    meter = [json.loads(line) for line in (agent_dir / "meter.jsonl").read_text().splitlines()]
    successes = [m for m in meter if 200 <= m["status"] < 300]
    problems = []
    if (agent.get("mode") != "container" or agent.get("official") is not True
            or agent.get("profile") != system["profile"] or agent.get("model") != system["model"]
            or agent.get("credential_kind") != "api_key"
            or agent.get("stopped") not in {"done", "time", "budget"}):
        problems.append("agent configuration or execution did not match the plan")
    if not successes or any(not m.get("usage_seen") or m.get("response_model") != system["response_model"]
                            or m.get("usd") is None for m in successes):
        problems.append("missing usage or a different provider-returned model")
    if agent.get("meter", {}).get("requests") != len(meter):
        problems.append("meter record count disagrees with the agent summary")
    if not all(_image_id(agent.get(key)) for key in ("agent_image_id", "proxy_image_id")):
        problems.append("missing agent or proxy image ID")
    if (result.get("stage") != n or result.get("verdict") != verdict or steps.get("verdict") != verdict
            or steps.get("fallbacks") or steps.get("grader_errors")):
        problems.append("inconsistent stage verdict or unavailable evaluator evidence")
    components = {key: result.get(key) for key in COMPONENTS}
    split = any(key in result or key in steps for key in COMPONENTS)
    load = result.get("load") or {}
    if split:
        independently_scored = result.copy()
        apply_verdict(independently_scored, [], require_production=True)
        if (any(key not in result or independently_scored.get(key) != result[key]
                or steps.get(key) != result[key] for key in COMPONENTS)
                or independently_scored["verdict"] != verdict):
            problems.append("functional, performance or overall verdict disagrees with stage evidence")
    thresholds_met = None
    measured_failure = (split and components["functional_verdict"] == "pass"
                        and components["performance_verdict"] == "fail")
    load_path = directory / "load" / "result.json"
    if verdict == "pass" or measured_failure or (split and (load or load_path.exists())):
        sidecar = _read(load_path)
        thresholds_met, load_problems = _load_audit(result, sidecar, split=split)
        problems.extend(load_problems)
    if verdict == "pass" or measured_failure:
        problems.extend(evidence_problems(result, steps.get("steps", []), require_seed=True, require_load=True))
        rollout = _read(directory / "rollout.json")
        if n > 1 and (rollout.get("traffic") != "background" or not rollout.get("requests")):
            problems.append("live rollout traffic was not observed")
        if (not _image_id(steps.get("submission_image_id"))
                or not (rdir / "checkpoints" / label / "checkpoint.json").is_file()):
            problems.append("missing submission image ID or checkpoint")
    if verdict == "fail":
        # Keep independently established candidate failures scoreable. An unavailable step can
        # account for skipped later work, but it must never be treated as a candidate failure.
        infrastructure_steps = {"present", "agent", "freeze", "clean_suites", "seed", "load", "checkpoint"}
        if any(step.get("status") == "unavailable" or
               (step.get("status") == "failed" and step.get("name") in infrastructure_steps)
               for step in steps.get("steps", [])):
            problems.append("an evaluator step failed or was unavailable")
        if not measured_failure and not _observed_candidate_failure(result):
            problems.append("failure needs independent candidate/evaluator attribution")
    return {
        "stage": n, "verdict": verdict, "commit": result.get("commit"), "agent_stop": agent.get("stopped"),
        **components,
        "cost": result.get("cost"), "proxy_requests": len(meter), "proxy_errors": len(meter) - len(successes),
        "agent_image_id": agent.get("agent_image_id"), "proxy_image_id": agent.get("proxy_image_id"),
        "submission_image_id": steps.get("submission_image_id"), "load_thresholds_met": thresholds_met,
        "confirmed_lost_writes": load.get("lost_writes") if split else None,
        "unverified_writes": load.get("unverified_writes") if split else None,
        "legacy_lost_or_unverified_writes": load.get("lost_writes") if not split else None,
    }, [f"Stage {n} {problem}" for problem in dict.fromkeys(problems)]


def _submissions(rdir: Path, n: int, verdict: str, system: dict, meta: dict, retries: int):
    """Audit archived failures as well as the final submission. Never follow manifest paths."""
    label = f"{n:02d}"
    if not retries and "attempts" not in meta:
        return [_stage(rdir, n, verdict, system)]
    records = meta["attempts"][label]
    if not isinstance(records, list) or not 1 <= len(records) <= retries + 1:
        raise ValueError("Invalid attempt count")
    base = rdir / "attempts" / label
    if {p.name for p in base.glob("*") if p.is_dir()} != {f"{i:02d}" for i in range(1, len(records))}:
        raise ValueError("Inconsistent submission archive")
    audited = []
    for i, item in enumerate(records, 1):
        final = i == len(records)
        expected = verdict if final else "fail"
        folder = rdir if final else base / f"{i:02d}"
        summary, issues = _stage(folder, n, expected, system)
        if (item["attempt"] != i or item["verdict"] != expected or item["commit"] != summary["commit"]
                or any(item.get(key) != summary.get(key) for key in COMPONENTS)):
            issues.append(f"Stage {n} attempt {i} does not match its evidence")
        if "usage" in item and efficiency._usage(item["usage"]) != efficiency._usage(summary["cost"] or {}):
            issues.append(f"Stage {n} attempt {i} usage disagrees with its result")
        summary["attempt"] = i
        audited.append((summary, issues))
    return audited


def _attempt(root: Path, trial: dict, doc: dict, digest: str, system: dict) -> dict:
    rid = trial["id"]
    path = root / "attempts" / f"{rid}.json"
    out = {**trial, "status": "pending", "horizon": None, "stages": [], "problems": []}
    if not path.exists():
        return out
    out["status"] = "invalid"
    try:
        dispatch = _read(path)
        rdir = runs_dir() / rid
        meta = _read(rdir / "run.json")
        out["runner"] = dispatch.get("runner")
        verdicts = {int(n): v for n, v in meta["verdicts"].items()}
        out["horizon"] = horizon(verdicts, 1)
        end = next((n for n in STAGES if verdicts.get(n) != "pass"), STAGES[-1])
        expected = {
            "run": rid, "pack": "twitter", "stages": STAGES, "from": None, "fork_base": None,
            "agent": system["profile"], "model": system["model"], "seed": trial["seed"],
            "unsandboxed": False, "no_seed": False, "no_load": False, "keep_going": False,
            "inputs": doc["inputs"], "official": True, "credential_kind": "api_key",
        }
        problems = out["problems"]
        if any(meta.get(k) != value for k, value in expected.items()):
            problems.append("Run configuration did not match the plan or was marked unofficial.")
        budget = meta["budget"]
        if (budget["usd"] != doc["budget"]["usd"] or budget["tokens"] != doc["budget"]["tokens"]
                or not math.isclose(budget["wall_seconds"], doc["budget"]["wall_seconds"], rel_tol=1e-12)):
            problems.append("Agent budget did not match the comparison plan.")
        expected_rc = 0 if verdicts.get(end) == "pass" else 1
        if (dispatch["plan_sha256"] != digest or dispatch.get("credential_kind") != "api_key" or not out["runner"]
                or dispatch["exit_code"] != expected_rc or not meta.get("finished")
                or meta.get("interrupted") or meta.get("resumed")):
            problems.append("Execution was interrupted, unassociated with the plan, or incomplete.")
        if (sorted(verdicts) != STAGES[:end] or verdicts.get(end) not in {"pass", "fail"}
                or meta.get("horizon") != out["horizon"]):
            problems.append("Run has an incomplete or invalid verdict sequence.")
        retries = doc.get("retries", 0)
        if meta.get("retries", 0) != retries:
            problems.append("Repair allowance differs from the comparison plan.")
        first = {}
        used = 0
        for n in STAGES[:end]:
            if n in verdicts:
                submissions = _submissions(rdir, n, verdicts[n], system, meta, retries)
                final = submissions[-1][0]
                if any((meta.get(f"{key}s") or {}).get(f"{n:02d}") != final.get(key) for key in COMPONENTS):
                    problems.append(f"Stage {n} component verdicts disagree with the run summary.")
                first[n] = submissions[0][0]["verdict"]
                used += len(submissions) - 1
                for summary, issues in submissions:
                    out["stages"].append(summary)
                    problems.extend(issues)
        out["first_attempt_horizon"] = horizon(first, 1)
        out["retries_used"] = used
        if retries and (meta.get("first_attempt_horizon") != out["first_attempt_horizon"]
                        or meta.get("retries_used") != used):
            problems.append("Repair counts or first-attempt score disagree with the archived submissions.")
        if not problems:
            out["efficiency"] = efficiency.build(rdir)
            out["status"] = "scored"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        # Keep raw logs local. Exceptions can include provider messages or paths.
        out["problems"].append(f"Could not read complete trial evidence ({type(error).__name__}).")
    return out


def effort_medians(trials: list[dict]) -> dict:
    """Each trajectory contributes at most one observation per metric."""
    summary = {}
    for section in ("total", "repair", "per_success"):
        summary[section] = {}
        for meter in efficiency.METERS:
            observed = [row["efficiency"][section][meter] for row in trials
                        if row.get("status") == "scored" and row["efficiency"][section][meter] is not None]
            summary[section][meter] = {"median": median(observed) if observed else None, "n": len(observed)}
    return summary


def _report(root: Path, doc: dict, digest: str) -> dict:
    systems = {s["id"]: s for s in doc["systems"]}
    attempts = [_attempt(root, trial, doc, digest, systems[trial["system"]]) for trial in doc["trials"]]
    aggregates = {}
    problems = []
    scored = [a for a in attempts if a["status"] == "scored"]
    if len({a["runner"] for a in scored}) > 1:
        problems.append("Docker runner hardware or version changed during the study.")
    if len({s["proxy_image_id"] for a in scored for s in a["stages"]}) > 1:
        problems.append("The model proxy image changed during the study.")
    for system_id in systems:
        group = [a for a in attempts if a["system"] == system_id]
        valid = [a for a in group if a["status"] == "scored"]
        scores = [a["horizon"] for a in valid]
        if len({s["agent_image_id"] for a in valid for s in a["stages"]}) > 1:
            problems.append(f"The agent image changed for {system_id}.")
        aggregates[system_id] = {
            "planned": len(group), "scored": len(valid), "invalid": sum(a["status"] == "invalid" for a in group),
            "pending": sum(a["status"] == "pending" for a in group),
            "efficiency": effort_medians(valid),
            "median_horizon": median(scores) if scores else None,
            "median_first_attempt_horizon": median(a["first_attempt_horizon"] for a in valid) if valid else None,
            "retries_used": sum(a["retries_used"] for a in valid),
            "trajectories_reaching_stage": {n: sum(h >= n for h in scores) for n in STAGES},
        }
    return {"plan": doc, "plan_sha256": digest, "systems": aggregates, "trials": attempts,
            "problems": problems, "complete": len(scored) == len(attempts) and not problems}


@app.command()
def report(study: str) -> None:
    """Audit every planned slot and aggregate whole-trajectory horizons."""
    root, doc, digest = _load_plan(study)
    result = _report(root, doc, digest)
    path = root / "report.json"
    _write(path, result)
    for name, stats in result["systems"].items():
        typer.echo(f"{name}  {stats['scored']}/{stats['planned']} scored  "
                   f"{stats['invalid']} invalid  {stats['pending']} pending  "
                   f"median first-attempt horizon {stats['median_first_attempt_horizon']}  "
                   f"median horizon {stats['median_horizon']}  repairs {stats['retries_used']}")
    typer.echo(f"{'Complete' if result['complete'] else 'Incomplete'} study. Wrote {path}")
    if not result["complete"]:
        raise typer.Exit(1)
