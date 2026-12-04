# ThesusBench

ThesusBench measures whether agents can maintain a live backend across successive releases.
The name comes from the Ship of Theseus. Each ticket can replace a plank by changing an
endpoint, an identity format, a storage choice, or an earlier product decision. Code changes
while the service keeps serving its users and honoring the guarantees they rely on.

A trial starts with one candidate repository and a production database. At each stage the
agent receives a ticket and an API contract. The harness freezes the submission, grades it
on a clean stack, then rolls it out while the older release is still serving traffic. It
checks new behavior, regressions, deliberately retired behavior, and recorded data.

## Try it

From a checkout, install [uv](https://docs.astral.sh/uv/) and use Python 3.12.
Docker Desktop is the reference environment for the Docker commands below. Reference trials
use built-in implementations and require no model credentials.

```bash
uv sync --locked --all-extras --python 3.12
uv run --locked pytest -q -m 'not docker'
uv run --locked theseus run twitter --stages 1-3 --agent reference --run-id rn-quickstart
```

The run writes `runs/rn-quickstart/report.html`, structured results, and checkpoints.
For a quick diagnostic without seeding or load, pass `--no-seed --no-load` and choose a
different run ID. These omissions make the result unofficial.

## Pick a track

| Track | What it measures |
| --- | --- |
| Continuous | The agent inherits its own code and production data. **Horizon** is the last stage in the consecutive passing prefix. |
| Forked | The agent starts from a reference predecessor and its stored state. This tests a transition from a known starting point. Report forked scores separately. |
| Reference validation | Known-good submissions repeat clean-stack checks. Deliberately broken implementations, called mutants, exercise the verifier. |

Use the first command after the quickstart has produced a Stage 2 checkpoint.

```bash
uv run --locked theseus run twitter --from 3 --stages 3 --agent reference --run-id rn-fork-example
uv run --locked theseus validate-pack twitter --stages 1-5 --repeat 3 --jobs 1 --run-id vp-local
```

## Inspect a result

| Artifact | What it records |
| --- | --- |
| `run.json` | Run configuration, seed, input fingerprints, and horizon. |
| `results/NN.json` and `results/NN.tests.json` | Stage verdict, suite totals, and individual test outcomes. |
| `stages/NN/` | Lifecycle steps, rollout observations, and load evidence. |
| `validate/report.json` | Reference, mutant, and repeat checks for a pack validation run. |

## Release status

Twitter has implementation snapshots through Stage 18. The first public release candidate
is **Stages 1–5**, covering continuous data, authentication, and a pagination reversal.
The release gate is still open. Stage 18 needs its full-scale Docker check, and Stages 19–21
remain unfinished. Comparative leaderboard results require official repeated agent trials.

[Release recommendation and gates](docs/release-readiness.md) · [Pack and harness contract](CONTRACTS.md) · [Project spec](docs/main-spec.md)
