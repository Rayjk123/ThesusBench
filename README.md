<p align="center">
  <img src="docs/assets/thesusbench.svg" width="128" height="128" alt="ThesusBench sailing ship with a mint-green replacement plank">
</p>

<h1 align="center">ThesusBench</h1>
<p align="center"><strong>An open-source benchmark for AI coding agents maintaining a live service.</strong></p>

<p align="center">
  <a href="https://github.com/Rayjk123/ThesusBench/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Rayjk123/ThesusBench/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/Rayjk123/ThesusBench/actions/workflows/full-tests.yml"><img alt="Docker test suite" src="https://github.com/Rayjk123/ThesusBench/actions/workflows/full-tests.yml/badge.svg"></a>
  <a href="https://github.com/Rayjk123/ThesusBench/releases/tag/v0.1.0-rc.1"><img alt="Release v0.1.0-rc.1" src="https://img.shields.io/badge/release-v0.1.0--rc.1-2367b4"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-237a58"></a>
</p>

## What it tests

Can a coding agent keep a service working as its requirements change? ThesusBench gives the
agent a sequence of tickets and API contracts. At each stage, the evaluator tests the new
code, rolls it out while the previous version is still serving traffic, and checks that
existing data and behavior survive.

The name comes from the Ship of Theseus. Every release replaces part of the service while
people are still using it.

| Twitter stage | What the agent ships |
| --- | --- |
| 1 · Messages | Post, read, edit, and delete short messages. |
| 2 · Feed | List public messages newest first. |
| 3 · Page numbers | Browse older messages by page and see the total count. |
| 4 · Accounts | Add signup and login, protect edits and deletes, and migrate existing posts. |
| 5 · Load more | Replace page numbers with cursors and add a feed for each author. |

## Results

[Implementation effort and replication](docs/model-comparisons.md#implementation-effort)
covers tokens, agent time, measured cost, retry work, regressions and source changes.
These diagnostics leave the stage score unchanged.

### Extended Twitter trial · 18 stages

GPT-6.2 Sol passed **14 consecutive stages** in one unofficial continuous run.
Private Likes rolled back during deployment. The agent continued with its own
code and passed the last three stages, for **17 total passes**. The ID migration
missed its load target despite passing the functional checks.
[Results, deployment errors and scoring limits](docs/twitter18-trial.md)

**Checkpoint recovery stayed at 14/18.** Sol repaired the Stage 15 rollout.
Under load the grader could not verify 53 of 74 writes, triggering a stop.
All 74 were readable after restore. A separate continuation reached Stage 18.
[Recovery results and limitations](docs/twitter18-trial.md#stage-15-recovery-experiment)

In two local recovery experiments, Qwen3-Coder 30B and Devstral 24B still
failed to start at Stage 1. [Feedback and timeout details](docs/twitter-contract-audit.md#startup-feedback-with-local-models)

### Follow-up with clarified requirements

**GPT-6.2 Sol passed 5/5 Twitter stages** in one fresh, unofficial trial. It passed
all 13 Feed security checks, including both disputed cases. One unrelated regression
failed within the allowed margin. The original attempts below used different
instructions. [Follow-up results](docs/first-trials.md#follow-up-trial)

### First model trials

The score counts consecutive releases passed, starting with Messages. Each system
got one attempt with eight minutes per stage. A failure ends the run.

| System | Stages passed | Where it stopped |
| --- | ---: | --- |
| GPT-6.2 Sol · Codex, medium reasoning | **1/5 (disputed)** | Two feed checks enforced a rule the original ticket left ambiguous. |
| Qwen3-Coder 30B · Ollama | **0/5** | The app could not start because two database libraries were incompatible. |
| Devstral 24B · Ollama | **0/5** | The app needed a database driver it did not install. |

These are **unofficial single attempts** under the original instructions. The Sol
score records the grader's verdict. It does not establish that Sol missed a stated
requirement. Sol could edit files and run local checks.
The Ollama models returned complete files in one response without tools. Those
differences and the small sample make a head-to-head ranking premature.
[Trial settings and evidence](docs/first-trials.md)

### Checking the grader

| Reference validation for Twitter Stages 1–5 | Result |
| --- | --- |
| Full runs from fresh state | **5/5 on all three runs** |
| Deliberately broken implementations caught | **30/30** |
| Clean-stack tests | **Three agreeing runs per stage** |
| Runner | One macOS host using Docker Desktop |

The reference results establish how the evaluator behaved on working and deliberately
broken apps. Independent reproduction on a second host is
pending. The public release includes the frozen source, checksums, and evidence that you
can use to reconstruct the result. [Download v0.1.0-rc.1](https://github.com/Rayjk123/ThesusBench/releases/tag/v0.1.0-rc.1)

## Quickstart

Install [uv](https://docs.astral.sh/uv/) and start Docker Desktop. The example uses the
included reference implementation and needs no model credentials.

```bash
git clone --branch v0.1.0-rc.1 https://github.com/Rayjk123/ThesusBench.git
cd ThesusBench
uv sync --locked --all-extras --python 3.12
uv run --locked theseus run twitter --stages 1 --agent reference --run-id rn-quickstart
```

Open `runs/rn-quickstart/report.html`. Use a new run ID for subsequent runs. To try all
five releases in order, change `--stages 1` to `--stages 1-5`. To reconstruct the
published results, extract the evidence archive in the tagged checkout and run the
following command.

```bash
uv run --locked --python 3.12 python scripts/verify-release.py evidence dec14b
```

## How scoring works

A continuous trial carries forward the agent's own code and production database.
**A full stage pass requires both correctness and performance.** The report
shows each outcome separately. An otherwise correct service that misses its
load target can use a repair. A diagnostic without load shows `not_run` for
performance and cannot establish a full pass.

| Observation after load | Outcome |
| --- | --- |
| A read succeeds within three attempts | Readability confirmed |
| Three HTTP 404s for the same tracked write | Missing write, functional failure and mandatory stop |
| Timeouts, server errors or mixed unresolved reads | Unverified write, retryable performance failure |
| Verification setup or health checks unavailable | Evaluation error, excluded from comparisons |

Older results keep their original verdicts. Their combined lost-or-unverified
count cannot establish how many writes were missing. See the
[grading rules and fault controls](docs/grading-signals.md).

Candidate runs now allow **one initial submission and up to two repairs per stage**.
The first pass advances the trial. Repairs share the stage's agent budget and
continue from the submitted code. The harness restores the pre-stage production
state before grading a repair. Previously passed stages keep their scores.

Before each repair, the agent gets a summary in `TICKET.md`. It identifies
the failed checks by suite and ticket, with hints about behaviors such as
ordering or request validation when recognizable. These hints describe symptoms.
The agent never receives raw assertions, private inputs or test names through
this summary. Startup feedback can include a recognized exception category
and an approved public dependency name. The report keeps each submission's verdict, and earlier evidence lives under `attempts/<stage>/<attempt>/`
in the run directory. Evaluator errors invalidate the run without spending a
repair. Three failed 404 checks for a tracked write stop the run even
with `--keep-going`. External runs are unofficial because agent costs are unmetered.

| Example with five stages | Score |
| --- | --- |
| Messages passes immediately, Feed fails once, then every remaining submission passes | First-attempt horizon **1/5**, final horizon **5/5**, one repair |
| Feed fails on all three submissions after Messages passes | Both horizons **1/5**, two repairs |

**Horizon** counts consecutive stages passed from the start. The first-attempt
horizon uses the first submission at each stage. A later success after an
exhausted stage cannot extend either streak. Use `--keep-going` to explore later
tickets after a failure. The report also covers load, rollout behavior and persistence.

Set `--retries 0` for a single submission using the current grading rules, or `--retries 1` for one
repair. Reference validation always uses one attempt. The published trials above
used the original rules. Their scores remain unchanged.

A forked trial starts from a reference checkpoint to diagnose one transition. Compare
those results separately. In continuous trials, prior tickets and contracts remain
available in the candidate's Git history. [Pack and harness contract](CONTRACTS.md)

| Artifact | Contents |
| --- | --- |
| `run.json` | Configuration, seed, input fingerprints, and horizon. |
| `results/NN.json` and `results/NN.tests.json` | Stage verdict and individual test outcomes. |
| `stages/NN/` | Lifecycle steps, rollout observations, and load evidence. |
| `attempts/NN/XX/` | Earlier submissions for a repaired stage. The final submission stays in the usual result and stage directories. |
| `validate/report.json` | Reference, mutant, and repeat checks for pack validation. |

The first release scores Twitter Stages 1–5. The repository also has development
snapshots through Stage 30. [Release gates](docs/release-readiness.md)

### Twitter roadmap

[Load, security and recovery by stage](docs/twitter-reliability.md) · Full runs
increase traffic from 30 to 372 requests per second through Stage 30. Every
active security check must pass. Selected stages stop an app replica, Redis
or RabbitMQ during traffic and time the recovery.

[Optional stretch targets](docs/twitter-reliability.md#stretch-targets) award
one point for Advanced or two for Exceptional on each passing stage. Reports
show the bonus separately from stages completed and retries used.

[Stages 19–21](docs/twitter-contract-audit.md) test whether sessions survive a move to Redis, notifications survive a RabbitMQ outage and community posts stay in the right feeds.
[Stage 22](packs/twitter/stages/22-private-communities/ticket.md.tmpl) adds private communities. Revoking membership must cut off access even through an old link or cursor.
[Stage 23](packs/twitter/stages/23-moderation/ticket.md.tmpl) adds reports, moderation and appeals. A second moderator can restore a hidden post only within current visibility rules.

[Stage 24](packs/twitter/stages/24-scheduling/ticket.md.tmpl) publishes scheduled posts after checking current permissions.
[Stage 25](packs/twitter/stages/25-scoped-api/ticket.md.tmpl) gives third-party clients revocable access to read or publish.
[Stage 26](packs/twitter/stages/26-account/ticket.md.tmpl) adds private data exports and account deletion.

[Stage 27](packs/twitter/stages/27-ranking-experiment/ticket.md.tmpl) compares two ranking policies under a feed traffic spike.
[Stage 28](packs/twitter/stages/28-ranking-rollback/ticket.md.tmpl) rolls back the experiment while retaining live writes.
[Stage 29](packs/twitter/stages/29-community-merge/ticket.md.tmpl) merges communities without widening private audiences.
[Stage 30](packs/twitter/stages/30-api-retirement/ticket.md.tmpl) retires legacy routes after two days of client migration evidence.

See the [rollout plan](docs/twitter-stages-22-30.md) for development checks and release criteria.

## Contributing

Share reproducible issues on the [issue tracker](https://github.com/Rayjk123/ThesusBench/issues).
Include the commit, stage, run configuration, and sanitized output. For changes, run
`uv run --locked pytest -q -m 'not docker'` before opening a pull request.
[Project spec](docs/main-spec.md)

## License

The original code, documentation, and benchmark task data are available under the
[MIT License](LICENSE). Third-party dependencies retain their own licenses.
