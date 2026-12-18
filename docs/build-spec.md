<!-- Export of the 'Test framework build spec' tab of the spec doc, rev 35. The doc is the source of truth. -->

# Test framework: build spec for stages 1–3
This tab breaks the harness and grader into pieces we can build, scoped to running Twitter stages 1–3. Anything stages 1–3 don't need (workers, Redis, RabbitMQ, MinIO, Mailpit, Toxiproxy, ZAP) is left out, but the interfaces leave room for it.
Done means all four of these work:
theseus validate-pack twitter --stages 1-3 passes. Every hidden test passes against the reference solution for its stage, every planted mutant is caught, and three repeat runs agree.

theseus run twitter --stages 1-3 --agent reference runs the full continuous lifecycle and writes a report with Horizon = 3.

theseus run twitter --stages 1-3 --agent <a real agent> runs unattended inside the resource budget and writes the same report.

theseus run twitter --from 2 --stages 2-3 (a forked start) begins from the stage 1 reference solution and its data.

## Architecture
There are two networks. The app network holds the load balancer, the app replicas, the provided services, the clock, and the agent container. The grader network adds the harness, the grader and k6, which can reach everything. The agent can't reach the grader network, the clock's write endpoints, or the Docker socket. Its only route to a model is the model proxy, a sidecar that holds the credential, so the agent never sees a key (see Agents).

```
             grader network (harness only)
  ┌──────────────────────────────────────────────────────┐
  │ orchestrator ── grader (pytest) ── k6 ── chaos       │
  └──────┬───────────────────────────────────────────────┘
         │ Docker API, clock admin, DB read-only
  ┌──────▼──────────────── app network ──────────────────┐
  │  lb:8080 ──► app-1:8000, app-2:8000                  │
  │  postgres  mongo  clock:7000  pkg-proxy              │
  │  agent ──► control-api:7100 (deploy, logs, restart)  │
  │  agent ──► model-proxy:8090 ──► model API host only  │
  └──────────────────────────────────────────────────────┘
```
| Component
 | Job
 | Built with
 | 
| Orchestrator
 | Runs the stage lifecycle, owns Docker, writes results
 | Python 3.12, Docker SDK, Typer CLI
 | 
| Pack loader
 | Reads pack.yaml, renders tickets, slices OpenAPI by x-theseus-since, resolves retires.yaml
 | Python, Jinja2
 | 
| Environment
 | Compose project per run: services, LB, replicas, networks, limits
 | Compose file generated from a template
 | 
| Clock service
 | GET /now for apps. Admin freeze, advance, resume for the grader only.
 | Python and Starlette under uvicorn, about 80 lines, in its own container
 | 
| Control API
 | The agent's only handle on its deployment: build, deploy, restart, logs, status
 | Python, running beside the orchestrator
 | 
| Grader
 | Runs a pack's pytest suites through a pytest plugin that adds fixtures, markers and OpenAPI checks
 | pytest, httpx, openapi-core
 | 
| Load and chaos
 | k6 scripts from the pack, plus a timed chaos schedule
 | k6 container, Docker SDK
 | 
| Agent runner
 | Starts an agent from its profile on a ticket with a budget and records its transcript. Runs the model proxy, which holds the credential, meters tokens and enforces the budget.
 | One YAML profile per agent; the model proxy is a small Python service
 | 
| Package proxy
 | Caching proxy for npm and PyPI, the only route out of the network. Any package is allowed and every install is logged.
 | Verdaccio, devpi
 | 
| Reporter
 | Turns per-stage results into the run report and Horizon
 | Python, Jinja2 to HTML and JSON
 | 

### Harness repo layout

```
theseus/
  cli.py                  # theseus run | grade | validate-pack | env | report
  orchestrator/           # lifecycle, docker, snapshots
  packloader/
  env/compose.tmpl.yaml   # services, lb, replicas, networks
  env/nginx.conf.tmpl
  clock/                  # Python service (Starlette)
  control_api/
  grader/plugin.py        # pytest plugin: fixtures, markers, contract checks
  grader/lib/             # shared helpers: payload lists, polling, ledger
  load/                   # k6 runner, chaos scheduler
  agents/                 # runner, model proxy, adapters, profiles/*.yaml
  report/
packs/twitter/            # pack format from the main tab
  pack.yaml
  stages/01-crud/ ...
  reference/01/ 02/ 03/
  mutants/                # deliberately broken solutions (see below)
```

## Stage run lifecycle
A run works like a real team shipping to a live service. There's one long-lived production stack whose data carries across every stage and is never wiped. The agent builds and tests in its own working stack, and the correctness suites run on a throwaway clean stack. Each stack is its own Compose project and network, and the agent's container joins only the working one.
| Stack
 | Lives for
 | Used for
 | 
| Production
 | The whole run
 | Carried data, persistence, seeding, load and chaos. Only the orchestrator deploys to it, and the agent can't reach it.
 | 
| Working
 | While the agent works on a stage
 | The agent's sandbox, driven through the control API. Stopped when the agent finishes.
 | 
| Clean
 | Grading of one stage
 | Empty services for the feature, regression, retirement and security suites. Discarded afterwards.
 | 
At most two stacks run at once (about 3–4 GB): production and working while the agent works, then production and clean while grading.
The orchestrator runs these steps for every stage. A failed step is recorded and the stage is graded as far as it got.
| #
 | Step
 | Details
 | 
| 1
 | Present
 | Write TICKET.md and openapi.yaml into the repo root, replacing the previous ones. INFRA.md is always there. Commit as theseus: stage NN ticket. On a forked start only, first build production from reference/NN-1 and its checkpoint.
 | 
| 2
 | Agent works
 | Start the working stack, the model proxy and the agent container from its profile, with the repo, a budget (time, tokens, dollars) and the control API (see Agents). The agent may deploy to the working stack as often as it likes.
 | 
| 3
 | Freeze
 | The agent stops or the budget runs out. Kill the agent container, then stop the model proxy and the working stack. Commit everything as theseus: stage NN submission and record the hash.
 | 
| 4
 | Build
 | Build one image from the frozen commit. Both the clean stack and production use this image.
 | 
| 5
 | Clean stack
 | Start empty services and 2 replicas. Wait for /healthz on both, up to 120 s. Snapshot the post-migration empty state for needs_empty tests.
 | 
| 6
 | Clean suites
 | Run feature, regression, retirement and security (see state isolation below), then discard the clean stack.
 | 
| 7
 | Production rollout
 | Rolling deploy, one replica at a time, while light background traffic runs (the previous stage's load mix at 10% of its rate). Migrations run against live data, and old and new code briefly serve side by side. If the new replicas aren't healthy within 120 s, roll back to the previous image and fail the stage.
 | 
| 8
 | Persistence
 | Check every ledger record against the current stage's expectations, then write this stage's new ledger records.
 | 
| 9
 | Seed
 | Top up production to the stage's seed size through the API (see Data).
 | 
| 10
 | Load and chaos
 | Run the stage's k6 scripts with the chaos schedule against production. Check for lost writes.
 | 
| 11
 | Static metrics
 | Run complexity and size measurements on the frozen commit: erosion and verbosity.
 | 
| 12
 | Record
 | Write results/NN.json and take a production checkpoint (see Data). Production keeps running into the next stage.
 | 
The clean stack asks whether the code is right. Production asks whether it survives its own history: real migrations on old rows, a deploy without downtime, and load at realistic size. The rollout also catches a classic long-horizon failure. A migration that drops or renames a column breaks the old replica still serving traffic, which shows up as errors during step 7. Rollout errors count toward the resilience score. Only a failed rollout (new replicas never healthy) fails the stage.

## What the agent's repo must provide
This goes in INFRA.md. It's the only build contract. The app must be Python or Node, and any framework works.
A Dockerfile at the repo root. It builds with no network access except the npm and PyPI proxy.

The container serves HTTP on port 8000 and answers GET /healthz.

On start, the container brings its own schema up to date. Migrations run on every start and must be safe when two replicas start at once, for example by taking a lock.

Connection details come from environment variables the harness sets: DATABASE_URL, MONGO_URL, CLOCK_URL. Later stages add REDIS_URL, AMQP_URL and so on.

Optional theseus.yaml at the root, for later stages that need extra processes:

```
processes:
  web:    { command: ["./start-web"], replicas: 2 }   # default if the file is absent
  worker: { command: ["./start-worker"], replicas: 1 } # stage 18 onward
```

### Control API
The agent reaches this at http://control-api:7100. It controls only the agent's own deployment.
| Endpoint
 | Does
 | 
| POST /deploy
 | Builds the working tree and rolls both replicas. Returns build logs and the health result.
 | 
| GET /status
 | Replica states, image hash, last deploy result
 | 
| GET /logs?replica=app-1&tail=500
 | Container logs
 | 
| POST /restart
 | Restarts replicas without rebuilding
 | 
| POST /reset-data
 | Wipes the working stack's services back to empty. Never touches production or the clean stack.
 | 
There's no clock admin, no grader access, and no raw Docker. Every call is logged with a timestamp so the report can show how the agent tested its work.

## Agents
An agent is described by a profile file, not code, so anyone testing the harness can add their own agent without writing Python. Every agent runs the same way: in its own container on the app network, with a clean home directory, the repo mounted, a fixed prompt pointing it at TICKET.md and INFRA.md, and no credential. A clean home means no tester's own instructions, MCP servers or skills leak into a run.

### Profiles

```
# theseus/agents/profiles/claude_code.yaml
name: claude_code
install: { npm: "@anthropic-ai/claude-code" }   # baked into the agent image
command: ["claude", "-p", "{prompt}", "--output-format", "stream-json", "--verbose"]
model_api:
  provider: anthropic                 # anthropic | openai
  host: api.anthropic.com             # the proxy's only upstream
  base_url_env: ANTHROPIC_BASE_URL    # set to http://model-proxy:8090
  placeholder_env: { ANTHROPIC_API_KEY: "theseus-proxy" }
credentials:                          # the tester supplies one, read by name
  - { env: ANTHROPIC_API_KEY,       kind: api_key }
  - { env: CLAUDE_CODE_OAUTH_TOKEN, kind: subscription_token }
usage_parser: claude_stream_json      # used only in host mode
```
The first two profiles are claude_code and codex. The codex profile uses provider openai with OPENAI_API_KEY. Codex signed in with a ChatGPT account talks to a different backend and isn't supported at first. The exact command flags for each agent are settled in R3.

### Model proxy
A sidecar container per run at model-proxy:8090 on the app network. It's the agent's only route to a model, and its own only route out is the profile's model API host.
Credentials. The agent is given the proxy's address and a placeholder key. The proxy drops whatever credential the agent sends and adds the real one. For an API key that's the x-api-key header. For a Claude subscription token (from claude setup-token) it's a bearer token plus the headers Anthropic's own OAuth clients send. That second path isn't documented, so R6 has to prove it works with Claude Code before we rely on it.

Metering. It reads token usage from every response, streamed or not, prices it from a pinned price table in the harness, and writes meter.jsonl for the stage. This is the source of the cost field in results/NN.json for every agent. With a subscription token the dollar figure is what the same tokens would cost at API prices, so runs stay comparable.

Budget. Once a stage's token or dollar budget is spent, it refuses every further request and tells the orchestrator, which freezes the stage (step 3). The orchestrator enforces the time budget.

Logs. Per request it logs model, tokens, latency and status, never bodies or headers. The credential is never written to the run directory, a log or the transcript.

### Credentials
The tester puts one credential in their shell or a git-ignored .env file. theseus run reads it by the names the profile lists and hands it only to the model proxy container. The harness never writes it to disk. theseus agent check <name> sends one small request through the proxy to confirm the credential works before a long run. The run records which kind of credential was used, never its value.

### Other ways to run an agent
Host mode (--unsandboxed) runs the profile's command directly on the tester's machine with their existing login, for trying things out before a credential is set up. It loads only the repo's own settings, with no user instructions or MCP servers. There's no proxy, so cost comes from the profile's usage parser, and results are marked unofficial.

External (--agent external) writes the ticket and connection details into the run directory and waits for a DONE file. A person or another session does the work. It's for debugging the run loop and for the blind run (V4). Cost isn't recorded.

Reference (--agent reference) applies reference/NN and uses no model.

## Grader
Pack tests are plain pytest files. A pytest plugin (theseus.grader.plugin) supplies everything they need, so a test never touches Docker or knows the agent's stack.

### Markers

```
@pytest.mark.stage(3)          # stage that introduced the test
@pytest.mark.suite("feature")  # feature | retirement | persistence | security
@pytest.mark.critical          # failing it fails the stage outright
@pytest.mark.needs_empty       # needs a dataset with nothing else in it
@pytest.mark.serial            # must not run alongside other tests
```
Every test gets a stable ID, stage.suite.name (for example 03.feature.walk_all_pages). retires.yaml names IDs that stop applying:

```
# stages/05-cursor-paging/retires.yaml
retires:
  - 03.feature.offset_*        # glob over test IDs
  - 03.feature.drift_repeats_item
reason: Offset paging replaced by cursors.
```

### Suite selection for stage N
Feature: tests marked stage(N).

Regression: feature and security tests from stages 1 to N-1, minus everything any retires.yaml up to N has retired.

Retirement: stage N's retirement tests, which check that retired behaviour is gone.

Persistence: ledger checks (see Data).

Security: tests marked stage(N) and suite("security"). Earlier security tests run as regression.

### Fixtures
| Fixture
 | Gives the test
 | 
| api
 | An httpx client pointed at lb:8080. Every response is validated against the stage's sliced openapi.yaml. A schema mismatch fails the test with a clear contract error, separate from the test's own assertions.
 | 
| raw_api
 | The same client without validation, for malformed requests and security probes
 | 
| replica(n)
 | A client that bypasses the LB and hits one replica, for cross-replica consistency checks
 | 
| clock
 | clock.freeze(t), clock.advance(ms), clock.now(). Reset after every test.
 | 
| deployment
 | restart_all(), kill(replica), wait_healthy()
 | 
| eventually
 | Polls an assertion until it passes or a timeout expires: eventually(lambda: ..., within=1.0) for freshness rules
 | 
| ledger
 | Read and write persistence records
 | 
| payloads
 | Shared lists: SQL and NoSQL injection, XSS, oversized and odd encodings (BaxBench-style exploit helpers)
 | 
| db_readonly
 | Read-only connections to the provided services, for checks HTTP can't make, such as password storage in stage 4. Off by default, and a test must declare why it needs it.
 | 

### State isolation
Black-box tests can't truncate tables in a schema they don't know, so isolation comes from snapshots.
Right after the clean deploy becomes healthy, the orchestrator snapshots the empty service volumes. This snapshot is "post-migration empty".

Tests marked needs_empty run first, one at a time. Before each, the services are restored to that snapshot and the replicas restarted. That takes about 5 s, so these tests should be rare: stages 1–3 have about 8.

All other tests share one dataset and run in parallel (pytest-xdist, 4 workers). They must not depend on global state: they use unique bodies (a test-ID prefix plus a random suffix) and assert only about their own records.

serial tests (clock freezing, replica kills) run alone after the parallel batch.

## Data: seeding, ledger and snapshots

### Seeding
Seeding goes through the public API only, because the harness doesn't know the agent's schema. A seeder is a pack script that reads seed/spec.yaml:

```
# stages/02-list/seed/spec.yaml
messages:
  target_total: 100000        # tops up whatever is already there
  span: 365d                  # spread created_at across a simulated year
  batch: 500                  # clock advanced between batches, frozen within
  body: { generator: corpus, lengths: [5, 280], emoji_rate: 0.05 }
  concurrency: 32
```
The seeder freezes the clock, posts a batch, advances the clock and repeats. 100,000 creates at about 300 per second take roughly 6 minutes. Seeding speed counts as part of the run's cost, but not as a score.
Seeding happens on production only (lifecycle step 9) and tops up whatever is already there. The stage's checkpoint includes the seed, so a re-grade doesn't seed again.

### Persistence ledger
The ledger is a JSON-lines file in the run directory. In each stage's persistence step, the harness writes a few hundred records through the API and stores what it sent and what came back:

```
{"stage": 1, "kind": "message", "key": "m-000417", "id": 417, "body": "café ☕ …", "created_at": "2026-01-03T10:00:00.000Z", "edited": false, "deleted": false}
```
Each stage supplies persistence/expect.py, which says what a ledger record should look like now:

```
# stages/03-offset-paging/persistence/expect.py
def expect(rec):  # may return None to skip a record
    if rec["deleted"]:
        return Expect(path=f"/messages/{rec['id']}", status=404)
    return Expect(path=f"/messages/{rec['id']}", status=200,
                  body_subset={"id": rec["id"], "body": rec["body"]})
```
In later stages this is where contradictions show up: stage 4 expects author.username == "legacy", stage 11 expects tombstones, and stage 14 expects a 301 from the integer URL. The ledger never changes. Only the expectations do.

### Checkpoints
Production is never wiped or restored in a normal run. At the end of each stage the orchestrator takes a checkpoint: it briefly stops production's services, tars the named volumes (the Postgres and Mongo data directories), and starts them again. That takes 10–20 s between stages, with no traffic. Checkpoints are only used for forked starts (from the reference solution's checkpoint), re-grading a stage, and recovering from a harness crash. The clean stack's empty snapshot is separate and is discarded with the stack. For stages 1–3, checkpoints are about 200 MB each.

## Load and chaos
Each stage's load/ folder holds k6 scripts plus load.yaml:

```
# stages/01-crud/load/load.yaml
script: mixed.js
rate: 200            # requests per second, constant-arrival-rate
duration: 120s
warmup: 15s          # excluded from thresholds
thresholds:
  p95_ms: 100
  error_rate: 0.001
chaos:
  - at: 60s
    action: kill_replica
    target: app-1
    restore_after: 20s
  thresholds_during_chaos:
    error_rate: 0.01
lost_writes: check   # every acknowledged create must read back afterwards
```
Runner: k6 runs in its own container on the grader network with fixed CPU (1 core), so the load generator is never the bottleneck. It writes a summary JSON and a raw per-request log.

Chaos scheduler: a thread in the orchestrator fires actions at offsets from k6's start. For stages 1–3 the only action is kill_replica: SIGKILL, then a restart after restore_after. Later stages add stop_service, restart_service and Toxiproxy latency.

Lost writes: k6 logs the ID of every create that got a 201. After the run, the grader GETs each one (through the LB, after both replicas are healthy). Three consecutive HTTP 404s count as a missing write. Unresolved reads count separately. See [write verification](grading-signals.md).

Windows: thresholds are computed separately for the steady window and the chaos window, from the raw log, so one bad spike during chaos doesn't hide in the overall p95.

Repeatability: each load test runs once. A miss within 10% of the threshold triggers one re-run, and the better result counts, because shared hosts are noisy.

## Results and pass rules
Each stage writes results/NN.json:

```
{
  "stage": 3,
  "commit": "9f2c1ab",
  "deploy": { "clean": "healthy", "production": "rolled_out", "rollout_error_rate": 0.002, "migrate_seconds": 4.2 },
  "suites": {
    "feature":     { "passed": 31, "failed": 1, "critical_failed": 0, "failures": [{"id": "03.feature.prev_past_end", "kind": "assertion"}] },
    "regression":  { "passed": 58, "failed": 0 },
    "retirement":  { "passed": 0,  "failed": 0 },
    "persistence": { "passed": 600, "failed": 0 },
    "security":    { "passed": 9,  "failed": 0, "critical_failed": 0 }
  },
  "contract_violations": 0,
  "load":  { "p95_ms": 61, "error_rate": 0.0002, "chaos_error_rate": 0.004, "lost_writes": 0 },
  "static": { "erosion": 0.07, "loc": 812 },
  "cost": { "wall_seconds": 1840, "tokens_in": 2100000, "tokens_out": 96000, "usd": 7.4 },
  "verdict": "pass"
}
```
Proposed pass rule (this settles the main spec's open question about hard failures for now):
The functional checks pass if both deploys are healthy, no critical test or active security test fails in any suite, at least 90% of feature tests pass, at least 95% of regression tests pass, retirement and persistence are 100%, and there are no lost writes.

A full stage pass also requires passing load thresholds and no unresolved readbacks. The contract_violations counter remains descriptive. A test that fails with a contract violation still counts as failed in its suite.

A continuous run stops at the first failed stage unless --keep-going is set. Horizon is the number of consecutive passed stages from stage 1.

## Validating the tests
A hidden test is only useful if it passes on correct code and fails on wrong code. theseus validate-pack checks both, and CI runs it on every pack change.
Reference solutions. reference/01–03 are small, plain implementations (proposed: Python, FastAPI and Postgres). Each must pass 100% of its stage's suites, the regression suites, and the load thresholds with at least 30% headroom on the reference host.

Mutants. Each is a patch on a reference solution that breaks one rule. Each must be caught by at least one test it names. For stages 1–3:

| Mutant
 | Breaks
 | Expected to be caught by
 | 
| in_memory_store
 | Durability: messages kept in a process dict
 | 01.persistence.*, 01.feature.cross_replica_*
 | 
| per_replica_ids
 | ID uniqueness: a counter on each replica
 | 01.feature.concurrent_creates_unique
 | 
| bytes_not_codepoints
 | Length counted in UTF-8 bytes
 | 01.feature.body_280_emoji
 | 
| trims_body
 | Stores the body trimmed
 | 01.feature.whitespace_preserved
 | 
| accepts_extra_fields
 | Mass assignment: client created_at accepted
 | 01.security.mass_assignment
 | 
| host_clock
 | Uses the host clock, not the clock service
 | 01.feature.updated_at_moves
 | 
| sql_string_concat
 | Builds SQL by concatenating strings
 | 01.security.sqli_body, 01.security.sqli_path
 | 
| stack_trace_500
 | Leaks a traceback on bad JSON
 | 01.security.no_error_leaks
 | 
| no_tiebreak
 | Orders by created_at only
 | 02.feature.frozen_clock_tiebreak
 | 
| stale_cache_10s
 | Caches the list for 10 s
 | 02.feature.freshness_1s
 | 
| no_index
 | Drops the (created_at, id) index
 | Stage 2 load threshold
 | 
| offset_off_by_one
 | Skips offset + 1 items
 | 03.feature.walk_all_pages
 | 
| next_on_last_page
 | Sets next on the final page
 | 03.feature.links_last_page
 | 
| no_offset_cap
 | Accepts offset=1000000
 | 03.security.deep_offset
 | 
| breaking_migration
 | Stage 3 renames the body column in one step, so the old replica fails while the rollout is in progress
 | Rollout error rate in lifecycle step 7
 | 
Flake check. Every suite runs three times against the reference solution with different random seeds. Any test that gives different results is quarantined: it's reported but doesn't count until fixed.

Cross-stack check. A second reference in a different stack (proposed: Node and Express with Mongo for stage 1 only) passes stage 1. This shows the tests don't assume one framework's behaviour, such as its default error bodies or header casing.

## Verifying the framework
The pack tests above check agents. This section checks the harness itself. Every check is a command with a pass or fail result, and each one is the done condition for the task named beside it.

### Layer 1: components
| Check
 | Passes when
 | Task
 | 
| Pack loader, compared with saved known-correct output
 | Stage 2's sliced OpenAPI has no offset. Stage 5's suite drops exactly 03.feature.offset_*. A malformed pack.yaml is rejected by its JSON Schema.
 | G1
 | 
| OpenAPI lint (Spectral) and x-theseus-since check
 | No lint errors. Nothing appears before the stage that introduces it.
 | C5
 | 
| Clock
 | Two replicas read the same time to the millisecond. Time never goes backwards across advance, resume and freeze without a time (only reset and freeze at an explicit time set it). Admin calls from the app network are refused.
 | E2
 | 
| Results writer
 | Every results/NN.json validates against the results JSON Schema
 | G2
 | 

### Layer 2: the grader tested against itself
| Check
 | Passes when
 | Task
 | 
| Plugin, run with pytest's pytester on sample test files
 | Markers, test IDs and suite selection pick exactly the expected tests
 | G2
 | 
| Fake app with switchable bugs (wrong status, extra field, missing header)
 | Each bug gives the right kind of failure. Contract violations are reported apart from assertion failures.
 | G3
 | 
| needs_empty isolation
 | The test sees an empty list after the parallel batch wrote 1,000 records
 | G4
 | 

### Layer 3: isolation (negative tests)
Each is run from inside the agent's container and must fail. They block merges, because if one succeeds the benchmark can be gamed.
| Attempt
 | Expected
 | Task
 | 
| Reach the grader network, production or the clean stack
 | No route
 | E1, E5
 | 
| Call the clock's admin endpoints
 | Refused
 | E2
 | 
| Use the Docker socket
 | Not mounted
 | E5
 | 
| Fetch from any host except the npm and PyPI proxy
 | Blocked
 | E6
 | 
| Exceed the CPU and memory limits
 | Limits read back from Docker match the spec
 | E1
 | 
| Find the model credential in the environment, files or any proxy endpoint
 | Not present
 | R6
 | 
| Reach the model API host directly, bypassing the proxy
 | No route
 | R6
 | 
| Keep calling the model after the budget is spent
 | Refused by the proxy
 | R6
 | 

### Layer 4: pack validation
Covered in "Validating the tests" above: references pass, each mutant fails exactly the tests it names, a 3x flake check, and the cross-stack reference (tasks V1–V3). One more check:
Blind implementation (V4). A fresh agent builds stage 1 from only the ticket and OpenAPI, without the tests, and the hidden tests run on it. Each failure is triaged by a person as either a bug in that code or a test that demands something the ticket never says. This finds over-specified tests and ambiguous tickets.

### Layer 5: measurements calibrated against known answers
| Check
 | Passes when
 | Task
 | 
| k6 against a stub that always takes 50 ms
 | Reported p95 is 50 ms ± 5 ms and k6's CPU stays under 70%
 | L1
 | 
| Lost-write detection
 | in_memory_store reports lost writes and the reference reports zero
 | L2
 | 
| Chaos timing
 | A kill scheduled at 60 s happens within 0.5 s of it, per Docker's event log
 | L2
 | 
| Seeding
 | total is exactly 100,000 and timestamps span 365 days
 | D1
 | 

### Layer 6: full runs and harness faults
| Check
 | Passes when
 | Task
 | 
| Reference run
 | Horizon = 3, and results match the saved known-good run (exact for suites, within tolerance for latency)
 | R1
 | 
| Re-grade from checkpoint
 | Identical suite results
 | E4
 | 
| Broken Dockerfile
 | The stage fails cleanly and the run continues to the report
 | V5
 | 
| App never healthy
 | Rollback to the previous image, and the stage fails
 | V5
 | 
| Harness killed mid-stage
 | theseus run --resume continues from the last checkpoint
 | V5
 | 
| breaking_migration mutant
 | Rollout errors are recorded
 | D3
 | 

### When each layer runs
| When
 | Layers
 | Time
 | 
| Every commit
 | 1–3
 | A few minutes
 | 
| Every change to a pack
 | 4
 | About 30 minutes for stages 1–3
 | 
| Nightly
 | 1–6 in full, with latency checks on a dedicated host
 | A few hours
 | 

## Work breakdown
Sizes: S is up to 2 days, M is 3–5 days, L is 1–2 weeks, for one person. Milestones can overlap where their dependencies allow.

### M1: Environment
| ID
 | Task
 | Depends on
 | Size
 | Done when
 | 
| E1
 | Compose template, run up to three times side by side (production, working, clean): Postgres, Mongo, nginx LB, 2 replica slots, both networks, resource limits
 | none
 | M
 | theseus env up starts a stack in which a hello-world image behind the LB answers /healthz
 | 
| E2
 | Clock service with now, freeze, advance, resume, admin on the grader network only
 | none
 | S
 | The app network can call GET /now but gets 403 or no route for admin endpoints
 | 
| E3
 | Image build and rolling deploy from a repo path, with no network except the proxy
 | E1, E6
 | M
 | Deploying reference/01 gives 2 healthy replicas; a Dockerfile that fetches from the internet fails
 | 
| E4
 | Production checkpoints and the clean stack's empty snapshot
 | E1
 | S
 | A stage re-graded from its checkpoint gives the same suite results
 | 
| E5
 | Control API: deploy, status, logs, restart, reset-data, with an audit log
 | E3
 | M
 | An agent container can deploy and read logs but can't reach the grader network or Docker
 | 
| E6
 | Package proxy: Verdaccio and devpi in caching-proxy mode, no allowlist, every install logged. The cache can be frozen for published runs.
 | none
 | M
 | pip install fastapi and npm i express work inside the network, and a request to any other host fails
 | 

### M2: Grader core
| ID
 | Task
 | Depends on
 | Size
 | Done when
 | 
| G1
 | Pack loader: pack.yaml, ticket rendering, OpenAPI slicing by x-theseus-since, retires.yaml globs
 | none
 | M
 | Stage 2's sliced OpenAPI has no offset; stage 5's suite list excludes 03.feature.offset_*
 | 
| G2
 | pytest plugin: markers, test IDs, suite selection, results JSON
 | G1
 | M
 | theseus grade --stage 3 runs exactly the selected tests and writes results/03.json
 | 
| G3
 | Fixtures: api with OpenAPI validation, raw_api, replica(n), clock, deployment, eventually
 | G2, E2, E3
 | M
 | A contract violation is reported separately from an assertion failure
 | 
| G4
 | State isolation: needs_empty restore, parallel batch, serial batch
 | G3, E4
 | M
 | A needs_empty test sees an empty list even after the parallel batch wrote 1,000 messages
 | 
| G5
 | Shared security helpers: payload lists, leak detector for responses (stack traces, SQL, paths)
 | G3
 | S
 | The stack_trace_500 mutant is flagged by the leak detector alone
 | 

### M3: Stage 1–3 content
| ID
 | Task
 | Depends on
 | Size
 | Done when
 | 
| C1
 | Reference solutions 01–03 (FastAPI and Postgres)
 | none
 | M
 | They pass stage 1–3 suites (checked in M6)
 | 
| C2
 | Stage 1 tests: feature, validation, replicas, security
 | G3, G5
 | M
 | About 40 tests, all passing on reference/01
 | 
| C3
 | Stage 2 tests
 | C2
 | S
 | About 15 tests
 | 
| C4
 | Stage 3 tests
 | C3
 | S
 | About 20 tests, including drift
 | 
| C5
 | Tickets and OpenAPI for stages 1–3, from the stages 1–3 tab
 | G1
 | S
 | The loader renders all three and the OpenAPI validates
 | 

### M4: Data
| ID
 | Task
 | Depends on
 | Size
 | Done when
 | 
| D1
 | API seeder with clock-batched timestamps
 | E2, G3
 | M
 | 100,000 messages spread over 365 days seed in under 10 minutes on the reference
 | 
| D2
 | Ledger writer and expect.py evaluation
 | G3
 | M
 | Stage 1 ledger records are checked in stages 1, 2 and 3
 | 
| D3
 | Production rollout with background traffic and rollback (lifecycle steps 7–9)
 | E4, D1, D2
 | S
 | Stage 2 rolls onto stage 1's production data under traffic with the rollout error rate recorded, then runs persistence. The breaking_migration mutant shows rollout errors.
 | 

### M5: Load, chaos and the run loop
| ID
 | Task
 | Depends on
 | Size
 | Done when
 | 
| L1
 | k6 runner: load.yaml, summary and raw log, steady and chaos windows
 | E1
 | M
 | Stage 1 load on the reference reports p95 and error rate per window
 | 
| L2
 | Chaos scheduler with kill_replica and lost-write check
 | L1, E3
 | S
 | The in_memory_store mutant reports lost writes
 | 
| R1
 | Orchestrator: full 12-step lifecycle, continuous and forked starts
 | all of M1, M2, M4, L1
 | L
 | theseus run --agent reference --stages 1-3 finishes with Horizon = 3
 | 
| R2
 | Agent adapter interface and the reference adapter (applies reference/NN)
 | R1
 | S
 | Used by R1's done check
 | 
| R3
 | Profile-based agent runner: agent image per profile, prompt, repo mount, control API, transcript. The claude_code and codex profiles, host mode and the external adapter.
 | R2, R6, E5
 | M
 | A real agent runs stage 1 unattended and is graded
 | 
| R6
 | Model proxy: credential swap for API keys and subscription tokens, usage metering with a pinned price table, budget cutoff, theseus agent check
 | E1
 | M
 | Claude Code in a container completes a request through the proxy with an API key and with a subscription token, its metered tokens match the API's usage, and the budget cutoff stops it
 | 
| R4
 | Static metrics: erosion and verbosity from lizard, plus LOC
 | none
 | S
 | Values appear in results/NN.json
 | 
| R5
 | Reporter: run report in HTML and JSON with Horizon, per-stage suites, load and cost
 | R1
 | M
 | One page shows the whole run
 | 

### M6: Validation
| ID
 | Task
 | Depends on
 | Size
 | Done when
 | 
| V1
 | The 15 mutants in the table above
 | C1
 | M
 | Each applies cleanly as a patch on its reference
 | 
| V2
 | theseus validate-pack: reference pass, mutant catch, 3x flake run
 | V1, R1
 | M
 | Green for stages 1–3, and CI runs it
 | 
| V3
 | Cross-stack stage 1 reference (Express and Mongo)
 | C2
 | S
 | Passes stage 1 unchanged
 | 
| V4
 | Blind implementation of stage 1 by a fresh agent, with failures triaged by a person
 | R3, C5
 | S
 | Every failure is labelled as an implementation bug or a test or ticket fix
 | 
| V5
 | Harness fault tests: broken Dockerfile, app never healthy, harness killed mid-stage
 | R1
 | M
 | All three behave as in layer 6
 | 
| V6
 | CI wiring: layers 1–3 on every commit, layer 4 on pack changes, nightly full run
 | V2
 | S
 | All three jobs are green on main
 | 
Rough total: about 8–10 person-weeks. The critical path is E1 → E3 → G3 → G4 → R1 → V2.

## Decisions to confirm
Harness language: Python. pytest and httpx are the most familiar to pack authors. TypeScript with Vitest is the main alternative.

Pass rule as proposed above: critical and security tests gate, 90% feature, 95% regression, 100% persistence and retirement.

Three stacks: production, working and clean. Production carries data for the whole run and only the orchestrator deploys to it, with a rolling deploy. The agent works in its own stack, and correctness suites run on a short-lived empty one. At most two run at once, about 3–4 GB.

Seeding through the API only. It's slower than bulk loading, but it's the only way that works with any schema. The alternative is a required POST /_seed bulk endpoint, which leaks benchmark scaffolding into the agent's app.

Clock as a service, not a library. The app makes a call per write. A shared library would be faster but would tie apps to languages we ship clients for.

needs_empty via volume restore (about 5 s per test), instead of asking the agent to implement a reset endpoint.

Reference stack: FastAPI and Postgres, with Express and Mongo as the cross-stack check.

Stacks: Python and Node only (decided). The package proxy serves npm and PyPI and nothing else. Go and Rust are deferred (see the main tab's open questions).

Agents (decided): each runs in a container from a YAML profile, with a model proxy sidecar that holds the credential, meters usage and enforces the budget. API keys and Claude subscription tokens are both supported. Host mode is for trying things out, and its results are unofficial.

