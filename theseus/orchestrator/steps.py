"""Everything the lifecycle does to the outside world, behind one object so tests can fake it.

`Steps` is the real implementation (Docker stacks, grader, data/load APIs, agents).
Methods raise `Unavailable` when a step's implementation isn't there yet (e.g. a data or
load API body still raising NotImplementedError and no stand-in); the lifecycle records
that step as `unavailable` instead of failing the stage.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from theseus.agents.api import AgentResult, Budget
from theseus.data.api import RolloutResult, SeedResult
from theseus.load.api import LoadResult


class Unavailable(Exception):
    """The step has no implementation in this checkout."""


class Steps:
    """Real steps. `fallbacks` lists the stand-ins used, for the stage's steps.json."""

    def __init__(self) -> None:
        self.fallbacks: list[str] = []
        self._extras: dict[str, tuple[str, ...]] = {}

    def configure_services(self, stack: str, services: list[str]) -> None:
        from theseus.env.endpoints import EXTRA_APP_ENV

        self._extras[stack] = tuple(service for service in EXTRA_APP_ENV if service in services)

    # --- stacks ---------------------------------------------------------------
    def build(self, repo: Path, tag: str, log_path: Path) -> str:
        from theseus.env import stack

        return stack.build_image(repo, tag, log_path=log_path)

    def placeholder_image(self) -> str:
        from theseus.env import images

        tag = "theseus-hello:placeholder"
        images.build_hello(tag)
        return tag

    def up(self, stack: str, image: str, role: str) -> Path:
        from theseus.env import api as env

        return env.up(stack, image, role, extras=self._extras.get(stack, ()))

    def down(self, stack: str) -> None:
        from theseus.env import api as env
        from theseus.env import dockercli as d

        # k6 containers (load, background traffic) sit on the stack's network but outside its
        # compose project, so `compose down` neither removes them nor can remove the network
        # while they're attached. A harness killed mid-load or mid-rollout leaves them behind
        # (background traffic runs for up to 6 h).
        p = d.run(["ps", "-aq", "--filter", f"label=theseus.stack={stack}"], check=False, timeout=30)
        if p.stdout.split():
            d.run(["rm", "-f", *p.stdout.split()], check=False, timeout=60)
        env.down(stack, remove_volumes=True)

    def image_exists(self, tag: str) -> bool:
        from theseus.env import dockercli as d

        return d.image_exists(tag)

    def snapshot(self, stack: str, name: str) -> Path:
        from theseus.env import api as env

        return env.snapshot(stack, name)

    def restore(self, stack: str, name: str) -> None:
        from theseus.env import api as env

        env.restore(stack, name)

    def snapshot_dir(self, stack: str, name: str) -> Path:
        from theseus.env import stack as st

        return st.snapshot_dir(stack, name)

    def stack_dir(self, stack: str) -> Path:
        from theseus.env import stack as st

        return st.stack_dir(stack)

    def endpoints(self, stack: str) -> dict[str, Any]:
        from theseus.env import api as env

        return env.endpoints(stack)

    # --- grading --------------------------------------------------------------
    def grade(self, pack_dir: Path, stage: int, endpoints: Path, out: Path, *, suites: list[str], commit: str,
              ledger: Path | None, take_empty_snapshot: bool, work_dir: Path) -> Any:
        from theseus.grader.runner import grade

        return grade(pack_dir, stage, endpoints, out, suites=suites, commit=commit,
                     ledger=str(ledger) if ledger else None, take_empty_snapshot=take_empty_snapshot,
                     work_dir=work_dir)

    # --- data and load ----------------------------------------------------------
    def rollout(self, stack: str, image: str, prev_stage_dir: Path | None, out_dir: Path) -> RolloutResult:
        from theseus.data import api as data
        from theseus.env import api as env

        env.ensure_extras(stack, self._extras.get(stack, ()))
        try:
            return data.rollout(stack, image, prev_stage_dir, out_dir)
        except NotImplementedError:
            from theseus.orchestrator import standins

            self.fallbacks.append("rollout: theseus.data.api.rollout not implemented; rolling deploy "
                                  "without background traffic")
            return standins.rollout(stack, image)

    def write_ledger(self, stack: str, stage_dir: Path, stage: int, ledger: Path, rng: random.Random) -> int:
        from theseus.data import api as data

        try:
            return data.write_ledger(stack, stage_dir, stage, ledger, rng)
        except NotImplementedError:
            from theseus.orchestrator import standins

            self.fallbacks.append("write_ledger: theseus.data.api.write_ledger not implemented; "
                                  "orchestrator stand-in writer (Twitter messages)")
            return standins.write_ledger(self.endpoints(stack)["lb"], stage, ledger, rng)

    def seed(self, stack: str, stage_dir: Path, out_dir: Path) -> SeedResult:
        from theseus.data import api as data

        try:
            return data.seed(stack, stage_dir, out_dir)
        except NotImplementedError:
            raise Unavailable("theseus.data.api.seed not implemented") from None

    def load(self, stack: str, stage_dir: Path, out_dir: Path) -> LoadResult | None:
        from theseus.load import api as load

        try:
            return load.run(stack, stage_dir, out_dir)
        except NotImplementedError:
            raise Unavailable("theseus.load.api.run not implemented") from None

    # --- agent and metrics --------------------------------------------------------
    def run_agent(self, agent: str, repo: Path, stage: int, run: str, budget: Budget, out_dir: Path,
                  pack_dir: Path, unsandboxed: bool) -> AgentResult:
        from theseus.agents import api

        return api.run_agent(agent, repo, stage, run, budget, out_dir, pack_dir, unsandboxed)

    def static(self, repo: Path) -> dict[str, Any]:
        from theseus.metrics.static import analyze

        return analyze(repo)
