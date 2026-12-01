"""Agent runner (CONTRACTS.md section 12). Signatures are frozen.

The `run` session fills in the bodies. The orchestrator calls only these.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass
class Budget:
    wall_seconds: float = 1800
    usd: float | None = 10.0
    tokens: int | None = None   # input + output


@dataclass
class AgentResult:
    stopped: Literal["done", "budget", "time", "error"]
    wall_seconds: float
    tokens_in: int | None
    tokens_out: int | None
    usd: float | None
    credential_kind: str | None     # "api_key" | "subscription_token" | None; never the value
    transcript: Path | None
    official: bool                  # False for --unsandboxed and external
    message: str = ""


def run_agent(agent: str, repo: Path, stage: int, run: str, budget: Budget, out_dir: Path,
              pack_dir: Path, unsandboxed: bool = False) -> AgentResult:
    """Lifecycle step 2 for one stage. The working stack `<run>-working` is already up."""
    from theseus.agents import adapters, runner
    from theseus.agents.profiles import load

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if agent == "reference":
        return runner._write_result(out_dir, adapters.reference(Path(repo), stage, Path(pack_dir), out_dir),
                                    {"profile": "reference"})
    if agent == "external":
        return runner._write_result(out_dir, adapters.external(Path(repo), stage, run, budget, out_dir),
                                    {"profile": "external"})
    profile = load(agent)
    working = f"{run}-working"
    if unsandboxed:
        from theseus.env import stack as st

        try:
            control = f"http://127.0.0.1:{st.load_spec(working).control_api_port}"
            lb = st.endpoints(working)["lb"]
        except Exception:  # noqa: BLE001
            control = lb = "(working stack not available)"
        prompt = runner.render_prompt(str(Path(repo).resolve()), control, lb)
        return runner.run_host(profile, Path(repo), stage, budget, out_dir, prompt)
    prompt = runner.render_prompt("/work", "http://control-api:7100", "http://lb:8080")
    return runner.run_container(profile, Path(repo), f"{working}_default", run, stage, budget, out_dir, prompt)


def check(agent: str) -> tuple[bool, str]:
    """`theseus agent check`: one small request through the model proxy. Never prints the credential."""
    from theseus.agents import runner

    return runner.check(agent)
