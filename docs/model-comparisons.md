# Model comparisons

Use the validated Twitter Stages 1–5 release checkout and a dedicated runner. A trial starts
with a fresh candidate repository and production stack. Each subsequent stage inherits
the candidate's own code and persisted data. Prior tickets remain available in the
candidate's Git history. The scoring unit is the entire trajectory. The horizon is the
last stage in its consecutive passing prefix. Public practice tasks have known solutions
and should be identified as public practice in any report.

## Plan a comparison

The plan freezes the same repair allowance for every system. The default is
`--retries 2`. Use `--retries 0` to match single-submission studies. Plans created
before this option existed retain zero repairs. Compare systems within the same
policy and report both median horizons and the number of repairs used.
The audit checks the archived submissions as well as the final verdict.

Choose exact provider snapshots with confirmed API access and list at least three ledger
seeds. Every system receives the same seeds and per-stage budgets. A system is a model
snapshot and a pinned coding scaffold. If two systems use different scaffolds, differences
in performance include the effect of those scaffolds. The plan records the clean checkout,
pack and harness fingerprints, runtime, scaffold installs, budget, and the stage lifecycle.
Schedule order rotates across seeds.

```bash
uv run --locked theseus compare plan twitter-release-models \
  --system "sol=codex:${SOL_SNAPSHOT}" \
  --system "baseline=codex:${BASELINE_SNAPSHOT}" \
  --seed 101 --seed 102 --seed 103 \
  --runner-class "Dedicated macOS Docker Desktop runner" \
  --minutes 20 --usd 0.70 --tokens 100000
uv run --locked theseus compare run twitter-release-models
```

Set `SOL_SNAPSHOT` and `BASELINE_SNAPSHOT` to the confirmed provider IDs. If the provider
returns a different immutable ID for a request ID, declare both with
`ID=PROFILE:REQUEST_MODEL:RESPONSE_SNAPSHOT`. An alias that changes over time gives weaker
reproduction evidence even if the provider echoes the alias. The second command prints
the planned schedule.

With an API credential configured for each system, add `--execute` to dispatch the
schedule. It runs sequentially, checks all credentials before the first trial, and writes
one receipt per started slot. Codex access through ChatGPT sign-in uses a separate backend
from the instrumented Codex API profile. Stage budgets stop subsequent requests after
reported consumption crosses a limit. With the example's six five-stage runs, the nominal
stage budget sums to $21. An in-flight response can push costs above that sum. Provider
spend-limit enforcement can also lag. Do not launch a study that requires a strict total
ceiling until the permitted spend can be guaranteed. [OpenAI spend limits](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)

```bash
uv run --locked theseus compare report twitter-release-models
```

The report lists every planned slot, verdict sequence, last verified prefix, model and
meter evidence, and the median horizon and stage survival counts per system. It preserves
invalid and pending attempts. IDs returned by the provider must match the declared
snapshot. The report also verifies the agent and proxy images, runtime, budget,
checkpoints, and rollout/load evidence. A measured load threshold miss fails performance and the overall stage.
Compare scores only under the same grading policy. A failed build, startup, or rollout
without decisive behavioral evidence needs attribution review. Review a nonzero exit
or partial report before making a comparison claim. Report the exact per-trajectory outcomes
and avoid broad ranking claims from three seeds. For an interrupted study, the runner
preserves the original attempt receipt even after the operator starts remaining slots.
Keep the plan, report, and run receipts with the release evidence. Raw agent transcripts,
checkpoint data, and Docker logs belong in the restricted run directory.

## Keel with local Ollama

The `keel` profile runs a trusted, committed Keel checkout inside the Docker
agent sandbox. Use a revision with `agent.ts`, `tools.ts` and `features.ts`.
Only these three files enter the image. Uncommitted edits and run history
stay on the host. No Keel code is downloaded by this profile.

```bash
export THESEUS_KEEL_DIR=/path/to/Keel
export THESEUS_KEEL_REV="$(git -C "$THESEUS_KEEL_DIR" rev-parse HEAD)"
uv run --locked theseus agent check keel --model devstral:24b
uv run --locked theseus run twitter --agent keel --model devstral:24b \
  --stages 1-5 --seed 1 --minutes 8 --tokens 100000 --usd 0 --retries 2 \
  --run-id keel-dev-01
```

The check requires the model to use a tool to create a file in a disposable
container. A text answer alone fails. Check each installed model before
running a trajectory. The profile enables all Keel features including native
tools, limits each invocation to 200 model steps and sends Chat Completions
requests through the metering proxy. The proxy restricts requests to the
inspected local model and client-side tools. Use Docker Desktop and local
Ollama with no cloud models. The local profile requires `--usd 0`.

For a matched pilot, rotate Devstral 24B, Qwen3-Coder 30B and GPT-OSS 20B
across seeds 1, 2 and 3. Run one trajectory at a time. Each starts from a
fresh repository and retains its own code through consecutive stages.
Record the Keel commit and model digest from `local_model` in each
`stages/NN/agent/agent.json`, plus the image IDs and benchmark revision.
The proxy is the source of token usage. These practice runs are unofficial.
Compare Devstral and Qwen against their Codex tool runs under matching
budgets. A different benchmark revision or harness protocol can also
influence results.

## Local Ollama diagnostics

On Docker Desktop with Ollama listening locally on `127.0.0.1:11434`, use installed model
tags. Both commands use the pinned Codex CLI through the sandbox proxy. The proxy
forwards only Responses requests for the selected local model. Each stage records the
model manifest digest and Ollama server version alongside measured token usage. These
runs are unofficial and should be reported as local diagnostics. Run one at a time,
after the release evidence run has finished. [Ollama Responses compatibility](https://docs.ollama.com/api/openai-compatibility)

```bash
uv run --locked theseus agent check ollama --model qwen3-coder:30b
uv run --locked theseus agent check ollama --model devstral:24b
uv run --locked theseus run twitter --stages 1 --agent ollama \
  --model qwen3-coder:30b --run-id diag-qwen-s1 --minutes 20 --usd 0 --tokens 100000
uv run --locked theseus run twitter --stages 1 --agent ollama \
  --model devstral:24b --run-id diag-devstral-s1 --minutes 20 --usd 0 --tokens 100000
```

After both profiles pass the provider check, use `--stages 1-5` and fresh IDs for
continuous diagnostics. Ollama's Responses implementation supports a subset of the
OpenAI API, so a CLI transport or tool serialization failure is evidence about scaffold
compatibility and should be investigated before interpreting a horizon. On native Linux,
the Docker Desktop host gateway used by the profile requires an equivalent local setup.

### Structured file submissions

The local Codex profile depends on Ollama returning structured tool calls. For a
separate diagnostic that measures file generation without tools, start a fresh
`--agent external` run with the same stage budget for each model. After
`runs/<run-id>/stages/01/agent/EXTERNAL.md` appears, submit Stage 1 with:

```bash
uv run --locked python scripts/ollama-submit.py runs/<run-id> 1 qwen3-coder:30b
```

Repeat for each subsequent waiting stage with its stage number. Use a fresh
run ID for `devstral:24b`. This scaffold sends the current contract and tracked
candidate source to an installed model at the local Ollama endpoint. It writes
complete files to the candidate and records the raw response and model digest
in the stage's private evidence. Each model receives the same generation
settings. These external-agent results are unofficial and use a different
scaffold from the local Codex runs.

## Implementation effort

Read `efficiency` in `report.json` or open `report.html`. Horizon remains the
primary score. Compare effort at the same stage and budget. An early failure
can make an entire run look cheap.

- `total` includes failed submissions, retries and recorded interruptions.
  `wall_seconds` measures agent time, excluding deployment and grading.
  Tokens combine recorded input and output. USD comes from the run meter.
  A missing measurement makes that total unknown. A measured zero stays zero.
  Reference replay time does not estimate human implementation time.
- `repair` counts work after the first submission. `repair_frequency` is the share
  of attempted stages that reached a retry, whether or not the repair worked.
  `per_success` divides all effort by passed stages and is unknown with no passes.
- `regression_frequency` counts submissions with at least one failed regression
  divided by submissions with executed regression tests. An allowed failure can
  count even on a passing stage.
- `stages` includes Git source changes from the initial ticket to the last submission.
  Each attempt also has a diff against its own ticket. Rewrite fraction divides
  deleted lines by initial source lines. Moves count as deletion and addition.
  Missing history or an empty baseline leaves the fraction unknown.
- Comparison summaries report a median and observation count for each meter
  across scored trajectories. Check the observation counts before comparing.

## Replication protocol

Use fresh run IDs for three independent reference runs with ledger seeds 1, 2
and 3. Keep load, persistence, rollout and chaos checks enabled. Stop each run
at the first failing stage and preserve the evidence. A restored checkpoint
is useful for diagnosis and does not count as another fresh trajectory.

```bash
uv run --locked theseus run twitter --agent reference --stages 1-30 --seed 1 --run-id fresh30-01
```

For a separate Linux host, dispatch **Reference replication** or include
`[reference]` in the title when opening a same-repository pull request. Further pushes also run the matrix.
The workflow runs seeds 1–3 in separate jobs, records each host and uploads partial
evidence on failure. A timeout leaves subsequent stages unmeasured.
Each seed's **Record host and run a fresh reference trajectory** log shows
stage starts, completed step names and statuses, and final stage verdicts as
the run progresses. Large seed operations report aggregate user attempts and
completed follows at 10,000-record milestones. After a minute without a new
step or verdict, a heartbeat repeats the
last observed milestone. Step details and error messages stay in the run evidence.

Local and CI runs use the same Docker CPU limits. Profile
`v2-pg2-service1-replica1` caps PostgreSQL at two CPUs, MongoDB and each
optional database or broker at one CPU, and each application replica at one CPU.
These limits do not reserve host capacity. Check `inputs.resource_profile` in
`run.json` before comparing performance. Earlier unlabelled runs may use the
one-CPU PostgreSQL limit. Keep their performance results separate.
The Linux reference workflow records CPU usage and throttling counters in
`cpu.jsonl` every ten seconds during load attempts across stages 1–30.
In `load-summary.json`, each stage's `postgres_cpu` lists observed periods and
throttled periods per attempt. An empty object means no usable samples.

For local pilots, use installed Ollama models only. Alternate model order across
the three ledger seeds. The ledger seed controls benchmark data, not model sampling.
Each stage shares eight minutes and 100,000 tokens across up to three submissions.
The zero dollar flag disables the dollar cap. Local execution depends on using
the Ollama profile with a local model. Never substitute a paid profile here.

```bash
uv run --locked theseus run twitter --agent ollama --model qwen3-coder:30b --seed 1 \
  --minutes 8 --tokens 100000 --usd 0 --retries 2 --stages 1-5 --run-id local-qwen-own-01
uv run --locked theseus run twitter --agent ollama --model qwen3-coder:30b --seed 1 \
  --minutes 8 --tokens 100000 --usd 0 --retries 2 --stages 2 --from 2 --build-reference --run-id local-qwen-fork-01
```

Repeat with devstral:24b and distinct IDs. Compare Stage 2 only for matched
pairs where the continuous agent actually reached it. A fork alone measures
work on reference code. Exclude transport, tool integration and runner failures
from model rankings and report them separately. These public practice pilots
are outside the audited provider comparison.

## Separating tool compatibility from coding performance

A model that describes a shell command in a text response may never change the
repository. A working agent can also spend its entire budget reading context.
Inspect the transcript, actual tool executions, Git changes and meter before
interpreting a failure. A tool integration failure remains visible in the
end-to-end results. Exclude it from coding-only rankings.

The first twelve local pilots used the same tool interface and gross token
limit. Each row sums three ledger seeds. No pilot passed. The Stage 2 pilots
started from reference code because neither model reached it continuously.

| Model and starting point | Gross tokens | Cached reads | Output | Gross less cached reads |
| --- | ---: | ---: | ---: | ---: |
| Qwen3-Coder 30B, Stage 1 | 325,591 | 279,287 | 5,402 | 46,304 |
| Qwen3-Coder 30B, Stage 2 | 319,345 | 268,788 | 2,669 | 50,557 |
| Devstral 24B, Stage 1 | 59,967 | 39,372 | 2,694 | 20,595 |
| Devstral 24B, Stage 2 | 51,769 | 0 | 1,315 | 51,769 |

Qwen reached the token limit in every trial. A response can cross the limit
before the proxy stops the next request. Devstral emitted literal tool calls
in every trial. These data do not establish which model writes better code.

The report fields `tokens_cache_read`, `tokens_in_non_cache_read` and
`tokens_non_cache_read` separate reads, input excluding reads and gross tokens
minus reads. Cache writes stay in the latter two measures. Missing cache
evidence leaves them unknown. The gross limit still applies to tool runs.
A token count alone does not give a dollar price or normalize different tokenizers.

### Matched file generation

Run the following on an idle host with both local models installed.

```bash
uv run --locked python scripts/ollama-pair.py --prefix files --seed 1
```

Repeat with seeds 2 and 3 to alternate launch order. Stage 1 is the default.
Use a distinct prefix and `--stages 1-5` for continuous pilots. Both models
receive the same file format, ticket, tracked source, feedback policy, 32,768
context setting, 8,000 output token limit per submission and eight minutes
across up to three submissions. Each returns complete files with no shell.
The helper checks paths and the local model manifest. Reports include local
prompt and generation counts where available. Ollama supplies no separate
cache-read count on this route. Incomplete generations require review.

This is a separate experiment. Keep these unofficial file results apart from
tool-agent runs. The modes differ in available actions and budget accounting.
