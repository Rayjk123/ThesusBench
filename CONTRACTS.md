# TheseusBench: shared contracts

These are the interfaces the harness's parts depend on. Change them only on purpose,
in the same commit as the code that follows them. Revision 2 (2026-11-30) applied the
changes the env, grader and content build sessions proposed. Revision 3 (2026-11-30)
adds sections 10–13 for the data, load and run build sessions. Revision 4 (2026-11-30)
applies what those sessions proposed after building them. Revision 5 (2026-12-02) adds
accounts (pack.yaml `auth_from`) for Twitter stage 4 and later: see section 14. Revision 6
(2026-12-02, Twitter stage 5): `x-theseus-until` in OpenAPI (section 6), list values in
`Expect.body_subset` (section 7), long request lines through the LB (section 2), and the `walk`
and `user_list` load ops with `walk:` in load.yaml (section 11).

The full spec is the Claude Doc "TheseusBench — Spec"
(https://claude.ai/artifact/HJj4SKDCPHV6Tm5ZzrGnoP). It has three tabs: the main
spec, "Twitter stages 1–3" (API contracts, rules, hidden tests) and "Test
framework build spec" (architecture, lifecycle, grader, verification layers,
task IDs such as E1 and G3). Where this file and the doc disagree, this file wins
for interfaces and the doc wins for behaviour.

## 1. Who owns what

| Area | Owner session | Paths |
|---|---|---|
| Environment | `env` | `theseus/env/**`, `theseus/clock/**`, `theseus/control_api/**`, `theseus/cli/env.py`, `tests/env/**`, `docker/**` |
| Grader core | `grader` | `theseus/packloader/**`, `theseus/grader/**` (except `interfaces.py`), `theseus/cli/grade.py`, `tests/grader/**` |
| Twitter content | `content` | `packs/twitter/**`, `tests/pack/**` |
| Data | `data` | `theseus/data/**` (except `api.py` signatures), `packs/twitter/stages/*/seed/**`, `packs/twitter/stages/*/persistence/write.py`, `tests/data/**`, and the build fallback in `theseus/env/stack.py` (`build_image` only) |
| Load and chaos | `load` | `theseus/load/**` (except `api.py` signatures), `packs/twitter/stages/*/load/**`, `docker/k6/**`, `tests/load/**` |
| Validation | `validate` | `theseus/validate/**`, `theseus/cli/validate.py`, `tests/validate/**`, `tests/faults/**` |
| Run loop | `run` | `theseus/orchestrator/**`, `theseus/agents/**` (except `api.py` signatures), `theseus/report/**`, `theseus/metrics/**`, `theseus/cli/{run,report,agent}.py`, `docker/agent/**`, `docker/model-proxy/**`, `schemas/agent-profile.schema.json`, `tests/run/**` |
| Frozen, shared | nobody | `CONTRACTS.md`, `schemas/**`, `theseus/grader/interfaces.py`, `theseus/env/endpoints.py`, `theseus/env/api.py`, `theseus/data/api.py`, `theseus/load/api.py`, `theseus/agents/api.py` (signatures only: the owner fills in bodies), `docs/*.md` (exports of the spec doc) |

Don't edit another session's paths. `pyproject.toml` is shared: add
dependencies only to your own optional-dependency group (`env`, `grader`,
`pack`, `data`, `load`, `run`). Each session keeps a `NOTES.md` at `notes/<session>.md` with what's
done, what's verified and how, what's blocked, and proposed contract changes.

## 2. Stack topology

One **stack** is one Compose project with its own network: the load balancer, 2 app
replicas, the provided services and the clock. A run has up to three stacks side by
side, named `<run>-production`, `<run>-working` and `<run>-clean`.

Inside a stack's network:

| Host | Port | What |
|---|---|---|
| `lb` | 8080 | nginx, round robin over `app-1` and `app-2`, health-checks `/healthz` |
| `app-1`, `app-2` | 8000 | The app image under test |
| `postgres` | 5432 | postgres:16, db `app`, user `app`, password `app` |
| `mongo` | 27017 | mongo:7, db `app` |
| `clock` | 7000 | Clock service, public API. Admin port 7001 answers `403` without the stack's admin token, which only the gateway holds. |
| `pkg-proxy` | 4873 / 3141 | Verdaccio (npm) / devpi (PyPI) caching proxies. Shared across stacks. |
| `control-api` | 7100 | Working stack only. The agent's handle on its deployment. An alias of the gateway. |
| `gateway` | (alias `gw-int`) | nginx that publishes the stack's ports to the host and forwards `control-api` to the harness |

The stack network is Docker `internal: true`: no route out, and no route to the host
(`host.docker.internal`). Only the gateway is on a second network, and it publishes
ports bound to `127.0.0.1`. Each replica, Postgres and Mongo is capped at one CPU
(`cpus: 1`), so load results don't depend on the host's core count. The LB and gateway send `server_tokens off` and pass the
app's own `Server` header through unchanged. The LB accepts bodies up to 10 MB, so the
app (not nginx) answers oversized requests. The LB and the gateway's LB port accept request lines
and headers up to 32 KB (`large_client_header_buffers 4 32k`), so a long query string (stage 5's
10 KB cursor) reaches the app instead of getting nginx's 414.

The harness and grader run **on the host**. Each stack publishes these ports bound to
`127.0.0.1` only, so containers (including the agent) can't reach them: the LB, each
replica, the clock admin port, Postgres and Mongo (read-only checks).

### `endpoints.json`

`theseus env up --stack <name>` writes `runs/<name>/endpoints.json`. The grader finds
it through the `THESEUS_ENDPOINTS` environment variable (a path).

```json
{
  "stack": "demo-clean",
  "lb": "http://127.0.0.1:18080",
  "replicas": { "app-1": "http://127.0.0.1:18001", "app-2": "http://127.0.0.1:18002" },
  "clock_admin": "http://127.0.0.1:17001",
  "postgres_dsn": "postgresql://app:app@127.0.0.1:15432/app",
  "mongo_url": "mongodb://127.0.0.1:17017/app"
}
```

## 3. What the app container receives

| Variable | Value inside the stack |
|---|---|
| `PORT` | `8000` |
| `DATABASE_URL` | `postgresql://app:app@postgres:5432/app` |
| `MONGO_URL` | `mongodb://mongo:27017/app` |
| `CLOCK_URL` | `http://clock:7000` |
| `PIP_INDEX_URL` | `http://pkg-proxy:3141/root/pypi/+simple/` (build time) |
| `PIP_TRUSTED_HOST` | `pkg-proxy` (build time; pip refuses a plain-http index without it) |
| `NPM_CONFIG_REGISTRY` | `http://pkg-proxy:4873/` (build time) |

The app's repo has a `Dockerfile` at its root. The image serves HTTP on `PORT`, answers
`GET /healthz` with `200 {"status":"ok"}` once ready, and runs its own migrations on
start, safely with two replicas starting at once. Python or Node only.

The build-time variables are passed as `--build-arg`. A build arg is visible to `RUN`
steps only if the Dockerfile declares it, so the Dockerfile must have
`ARG PIP_INDEX_URL`, `ARG PIP_TRUSTED_HOST` and/or `ARG NPM_CONFIG_REGISTRY` before the
install step. Builds use Docker's classic builder (it is the only one that can put `RUN`
on the package-proxy network), so BuildKit-only syntax (`RUN --mount`, heredocs) isn't
supported. The agent's `INFRA.md` says the same.

## 4. Clock service

Public, on port 7000 (apps use this):

- `GET /now` returns `{"now": "2026-01-05T09:30:00.000Z", "epoch_ms": 1767605400000}`.
  The format is RFC 3339, UTC, milliseconds, `Z`.

Admin, on port 7001. Reachable on the stack network but every call there gets `403`:
only the gateway adds the admin token, and the gateway publishes it to the host only.

| Call | Effect |
|---|---|
| `POST /admin/freeze` `{"at": "<iso>"}` or `{"at": null}` | Freeze at `at`, or at the current clock time if `null` |
| `POST /admin/advance` `{"ms": 60000}` | Move the clock forward. Works frozen or running. Negative values give `400`. |
| `POST /admin/resume` | Unfreeze and keep running from the current clock value. No jump. |
| `POST /admin/reset` | Real time, not frozen, offset 0 |
| `GET /admin/state` | `{"frozen": bool, "now": "<iso>", "offset_ms": int}` |

Clock time never goes backwards except through `reset` or `freeze` with an explicit `at`,
which are deliberate sets: `at` may be earlier than the current clock time (to pin a
fixed date, or to seed history). `freeze(null)`, `advance`, `resume` and running time
never move it backwards.

## 5. Harness-side environment API (`theseus/env/api.py`)

The grader's `deployment` fixture and the orchestrator call these Python functions. `env`
implements them, and `grader` uses them (with a fake in its own tests). See the
signatures in `theseus/env/api.py`.

- `restart_all` restarts the replicas, the LB, Postgres and Mongo, and returns once
  healthy. Data in volumes survives. The clock and the gateway keep running, so the
  frozen time, the offset and the published ports don't change.
- `start_replica` returns once the container is started; it doesn't wait for `/healthz`.
  Call `wait_healthy` for that.

## 6. Packs

```
packs/<pack>/
  pack.yaml                       # validates against schemas/pack.schema.json
  stages/NN-<slug>/
    ticket.md.tmpl                # Jinja2; variables listed in pack.yaml
    openapi.yaml                  # cumulative up to this stage, x-theseus-since marks
    retires.yaml                  # optional: {retires: [glob, ...], reason: str}
    tests/feature/test_*.py
    tests/security/test_*.py
    tests/retirement/test_*.py    # optional
    persistence/expect.py         # optional, see below
    seed/spec.yaml                # optional
    load/load.yaml + *.js         # optional
  reference/NN/                   # full app for stage NN, Dockerfile at root
  mutants/<name>.patch            # unified diff against reference/<base>
  mutants/mutants.yaml            # [{name, base: "01", expect_failing: [test ids], caught_by?}]
  INFRA.md                        # optional: conventions appended to the agent's INFRA.md
```

`caught_by` is `load` or `rollout` for a mutant that no pytest test catches (the load
threshold or the rollout error rate does). `expect_failing` may then be empty; without
`caught_by` it must be non-empty.

**`INFRA.md`.** The orchestrator gives the agent one `INFRA.md`: the harness's own part
(services, hosts, env vars, package proxy, build rules from section 3), followed by the
pack's `packs/<pack>/INFRA.md` if it has one. Conventions the hidden tests depend on
across every endpoint (error envelope and codes, 413, 415, headers, clock) go in the
pack fragment, not in a single stage's ticket.

**Visible requirements and hidden tests.** Every graded behavior must follow from
the ticket, the API contract available at that stage, the supplied infrastructure
rules, or an earlier requirement still in force. Describe the input class and
observable outcome. Keep test inputs, fixtures and scoring probes out of the
candidate workspace. A general warning about hostile traffic cannot resolve a
conflict between ignoring a request field and rejecting it.

When adding a check, identify the rule that justifies it and check the nearest
valid boundary too. If two reasonable readings predict different results, clarify
the rule before using the check to compare agents. Preserve historical scores
with their original inputs and report new trials separately.

**OpenAPI slicing.** The loader takes stage N's `openapi.yaml`, removes every path,
operation, parameter or schema property whose `x-theseus-since` is greater than N, or whose
`x-theseus-until` (revision 6: the last stage it exists in, for what a later stage removes, e.g.
stage 3's `offset` and `page` with `x-theseus-until: 4`) is less than N, then removes all
`x-theseus-*` keys. A removed property also leaves its schema's `required`, so a field that is
required from a later stage on goes in `required` with its property marked `x-theseus-since`. The result is what the agent sees and what the
`api` fixture validates against.

## 7. Tests: markers, IDs and fixtures

Markers (registered by the grader plugin):

```python
@pytest.mark.stage(3)
@pytest.mark.suite("feature")   # feature | retirement | persistence | security
@pytest.mark.critical
@pytest.mark.needs_empty
@pytest.mark.serial
```

`stage` and `suite` may be set in a module with `pytestmark`. If `stage` is missing, it
comes from the `stages/NN-slug/` folder the file is in. If `suite` is missing, it comes
from the folder name (`tests/feature/` gives `feature`). A test with neither, an unknown
suite, or a duplicate ID makes the run's verdict `error`.

**Timeout.** Each test has a timeout, 60 s by default (`theseus grade --timeout`). A slow
test may raise its own with `@pytest.mark.timeout(seconds)`. Expiry is failure kind
`timeout`.

**Test ID:** `f"{stage:02d}.{suite}.{name}"`, where `name` is the test function name
without its `test_` prefix, plus `[param-id]` for parametrized tests. For example:
`03.feature.walk_all_pages`, `01.security.sqli_body[drop_table]`. Function names
must be unique within a stage and suite.

**ID globs** (in `retires.yaml` and `expect_failing`): `*` matches any run of characters
and `?` one character. `[` and `]` are literal, because parametrized IDs contain them:
`01.security.sqli_body[*]` matches every case of that test.

**Fixtures:** names, types and behaviour are in `theseus/grader/interfaces.py`.

**Contract validation.** The `api` fixture validates every response against the stage's
sliced OpenAPI and treats every response object as closed (`additionalProperties:
false`) unless the OpenAPI sets `additionalProperties` itself. So a pack must declare
every response field. An undocumented status, field or required header raises
`ContractViolation`. Requests aren't validated, since tests send bad input on purpose.
Pack tests may only use those fixtures, plus `pytest` builtins and the helpers in
`theseus.grader.lib` (also listed in `interfaces.py`).

**Persistence:** `persistence/expect.py` defines
`expect(record: dict) -> Expect | None`. `None` skips the record. `Expect` lives in
`theseus.grader.interfaces`. The grader adds one check per ledger record, with ID
`NN.persistence.ledger[<key>]`.

**Ledger location:** `runs/<run>/ledger.jsonl`, passed to the grader as
`THESEUS_LEDGER`. Order of precedence: `--theseus-ledger`, then `$THESEUS_LEDGER`, then
`ledger.jsonl` next to `endpoints.json`.

## 8. Results

`results/NN.json` validates against `schemas/results.schema.json`. Each entry in a
suite's `failures` is an object `{id, kind, message?}`, with `kind` one of
`assertion`, `contract`, `error`, `timeout`.

`contract_violations` counts failed tests whose kind is `contract`. The counter itself
doesn't gate the stage, but each of those tests still counts as failed in its suite, so
it does count against the suite's pass rate.

## 9. CLI

`theseus/cli/__init__.py` mounts each area's module as a sub-command with `add_typer`.
A module exports either `app` (a Typer app) or `command` (a function, wrapped in its own
Typer app). Never register a bare command on the root app: Typer collapses a
one-command app and the sub-command name stops working.

## 10. Data (`theseus/data/api.py`)

Signatures are in `theseus/data/api.py`. All calls take a stack name and reach the app
through that stack's `endpoints.json` (the LB and the clock admin), never the app's
database. Seeding and ledger writes go through the public API only.

**Seed spec.** `stages/NN/seed/spec.yaml` as in the build spec's Data section. It's
optional; a stage without one inherits the previous stage's spec (a top-up to the same
target is a no-op). Stage 1 seeds 10,000 messages, stages 2 and 3 seed 100,000.

A seed spec may include `follows: {target_total, largest_inbound, max_outbound, concurrency}`
when signed-in users are available. The seeder generates a deterministic graph over the seeded
users and creates its edges via idempotent follow requests. The stack seed state records a
completed graph so a later stage inheriting the same spec can reuse it.

**Ledger writer.** `stages/NN/persistence/write.py` (optional) defines
`write(client: httpx.Client, stage: int, rng: random.Random) -> list[dict]`. `client` has
the LB as `base_url`. It creates, edits and deletes through the API and returns the
ledger records, each with at least `stage`, `kind` and a `key` unique within the
ledger. The harness appends them to the ledger; `write.py` never touches the file.
`rng` is seeded from the run seed and the stage, so a re-run writes the same records.

**Rollout.** `rollout()` runs lifecycle step 7: background traffic from
`theseus.load.api.background()` at 10% of the previous stage's load rate, a rolling
deploy, then the traffic is stopped and its error rate recorded. Without a previous
stage's load spec there's no background traffic. `rollout()` gets `out_dir =
stages/NN` and writes `rollout.json` there, including `traffic`: `background`, `none`
(no load spec) or `unavailable`, so "0 errors" can be told apart from "no traffic". The
orchestrator adds its own fields to that file.

**Expected statuses.** Background traffic counts as an error any status other than the
one expected for that request (201 for a create, 200 for a read, edit or list, 204 for a
delete), and any connection failure.

**Seed count.** The seeder keeps its count in `runs/<stack>/seed_state.json`. The
orchestrator copies it into `checkpoints/NN/` and back on a restore or forked start.
Nothing else may write to production while it seeds, because the clock is frozen in the
past during seeding.

The load runner sets `BACKGROUND_TRAFFIC=1` only for rollout background traffic. A previous
stage's load script may use it to recognize a documented response from the new version during
a rolling deploy.

## 11. Load and chaos (`theseus/load/api.py`)

Signatures are in `theseus/load/api.py`. `run()` is lifecycle step 10 and returns the
`load` object of `results/NN.json` plus the extra fields listed there. k6 runs in a
container on the stack's app network (`<stack>_default`), pinned to 1 CPU, and reaches
the app at `http://lb:8080`. The chaos scheduler runs in the calling process and uses
`theseus.env.api` (`kill_replica`, `start_replica`, `wait_healthy`). Raw per-request
logs and the k6 summary go under `out_dir` (`runs/<run>/stages/NN/load`):
`attempt-N/raw.jsonl` (one JSON line per request), `attempt-N/summary.json`,
`chaos.json`, and `result.json` for the attempt that counts.

- `load.yaml` adds, beyond the build spec: `pool` (messages created in k6 `setup()` for
  reads, since stage 1 has no list endpoint), `mix` (request shares), `thresholds.p95_of`
  (which requests the p95 is taken over; the list for stages 2 and 3) and a top-level
  `thresholds_during_chaos`.
- `LoadResult.p95_ms` is the steady-window p95 over the `p95_of` requests.
- The chaos window runs from the injection request until health returns, plus 2 s.
  Use `kill_replica` for an app or `stop_service` for Redis or RabbitMQ.
  The harness holds the outage from confirmed stop for `restore_after`.
  Optional `thresholds_during_chaos.recovery_s` limits the time from restart
  request to a successful workload response initiated after health returned.
  With `redis_fail_closed: true` the Redis exercise checks session denials
  and anonymous availability separately and requires an authenticated recovery.
- Iterations k6 drops because the app is too slow count as errors in their window.
- Load and background traffic only read, edit or delete ids they created in the same
  run. Production holds ledger records that must never be touched.
- **The agent is told the numbers.** `Pack.render_ticket(n)` appends a `## Traffic` section
  generated from the stage's `load.yaml` and its (possibly inherited) `seed/spec.yaml`
  (`theseus/packloader/traffic.py`): data size, rate, mix, the p95 target and which requests
  it covers, error budgets, the scheduled fault and recovery limit, and a "growing fast" note when rate or data is
  at least 3x the previous stage's. Pack tickets never restate these numbers by hand.
- **Load ramps over the pack.** Twitter stages 1–4 run at 30, 60, 100 and 150 requests per second.
  Stage 5 runs at 300 with ten times the launch data. The [ramp](docs/twitter-reliability.md)
  adds 3 requests per second at each later stage through Stage 23. Load-caught mutants belong to the first
  stage whose load would catch them.
- **Cursor walks (revision 6).** Ops `walk` and `user_list` may appear in `mix`; the shared
  library doesn't implement them, the stage's script does (in `custom`). `walk: {max_pages, limit}`
  in load.yaml (required with the `walk` op) reaches k6 as `WALK_PAGES` / `WALK_LIMIT` and the
  Traffic section as "walks follow the cursor up to page N". A request name in the raw log may
  differ from its op (stage 5 logs walk pages 100+ as `walk_deep`); `p95_of` and `p95_by_name`
  take request names, and the Traffic section words them (`NAME_WORDS` in traffic.py).

## 12. Agents (`theseus/agents/api.py`)

Signatures are in `theseus/agents/api.py`. A profile is
`theseus/agents/profiles/<name>.yaml`, validated by `schemas/agent-profile.schema.json`
(build spec, Agents section). Special names: `reference` (applies `reference/NN`),
`external` (waits for `DONE`).

- The agent container joins `<run>-working_default` only, as do the model proxy (alias
  `model-proxy`, port 8090) and nothing else new. The model proxy also joins one egress
  network of its own and forwards only to the profile's `model_api.host`.
- The credential is read from the host environment by the names the profile lists, in
  order, first one set wins, and is passed only to the model proxy container. If none
  is set in the harness's own environment, the harness reads
  `<repo root of the harness>/.env`. It is never written to the run directory, logged
  or put in an error message.
- The credential reaches the proxy through a tmpfs file written over `docker exec -i`
  on stdin, never `-e`: `docker inspect` shows environment values.
- The model is the profile's default, overridden by `THESEUS_AGENT_MODEL` (set by
  `theseus run --model`).
- When the budget is spent the proxy answers `403 permission_error`. Claude Code treats a
  403 as an auth failure and exits at once; a 429 would make it retry.
- The proxy writes `meter.jsonl` (one line per model request: ts, model, input,
  output, cache_read, cache_write tokens, usd, status) in the stage's agent dir.
- `run_agent()` returns once the agent stops, its budget runs out or its time is up.
  The orchestrator then commits the repo (step 3).

## 13. Runs

```
runs/<run>/
  run.json                  # pack, stages, agent, profile, credential kind, seed, started/finished, horizon
  repo/                     # the agent's git repo (TICKET.md, openapi.yaml, INFRA.md, its code)
  ledger.jsonl              # persistence ledger, never rewritten
  results/NN.json           # schemas/results.schema.json
  stages/NN/agent/          # transcript, meter.jsonl, agent.json (AgentResult)
  stages/NN/grade/          # theseus grade --work-dir
  stages/NN/load/           # k6 summary and raw logs
  stages/NN/rollout.json    # RolloutResult plus `traffic` and the orchestrator's fields
  stages/NN/steps.json      # status of each lifecycle step
  checkpoints/NN/           # production volume tarballs, ledger.jsonl, seed_state.json
  report.html, report.json
```

Reference checkpoints are cached in
`runs/_refcheckpoints/<pack>/<NN>-<digest>/{seeded,unseeded}/`, where the digest hashes
`reference/01..NN`. A `--agent reference` run whose stages have all passed fills it, and
`--from N` restores stage N-1 from it (`--build-reference` makes it if missing).

Stacks are named `<run>-production`, `<run>-working` and `<run>-clean`. CLI:
`theseus run <pack> --stages 1-3 --agent <name> [--from N] [--keep-going]
[--unsandboxed] [--run-id ID]`, `theseus report <run dir>`, `theseus agent check <name>`,
`theseus run --resume --run-id ID` (after a crash or kill: takes down stray stacks,
restores production from the newest checkpoint and continues; `run.json` records
`resumed` and `interrupted`), and `theseus validate-pack <pack> --stages 1-3
[--repeat 3]` (reference passes, every mutant caught, flake check; writes
`report.json` and `report.txt`).

If lifecycle step 8's ledger write fails, the stage gets a failed
`NN.persistence.ledger_write` test, so it can't pass persistence.

## 14. Accounts (revision 5)

**`auth_from`.** `pack.yaml` may set `auth_from: N` (schema: integer >= 1). From stage N on the
pack's writes need a signed-in user, and every harness part that writes signs in first. The API
convention such a pack follows: `POST /users {"username", "password"}` -> 201 User (`{"id",
"username", ...}`), 409 when taken; `POST /sessions {"username", "password"}` -> 201
`{"token", "expires_at", "user"}`; requests send `Authorization: Bearer <token>`. Usernames match
`^[a-z0-9_]{3,20}$`. Shared helpers: `theseus/packloader/auth.py` (`Identity`, `BearerAuth`,
`sign_up`, `log_in`, `new_username`, `stage_auth_on`); `Pack.auth_from`, `Pack.auth_on(n)`.

**Grader (section 7).** From `auth_from`, each test gets its own user (`g_<16 hex>`, unique across
xdist workers), signed up and logged in on its first request, and `api`, `raw_api` and `replica`
send its token on every request unless the request sets its own `Authorization` header or passes
`auth=None`. `api.anonymous()` drops the token; `api.as_new_user()` is a client signed in as
another fresh user; `api.user`, `.username`, `.password`, `.token`, `.identity` describe the test's
user. `replica(name, identity=None)` is anonymous on one replica, `replica(name,
identity=other.identity)` another user's. `raw_api.anonymous()` is a plain client. Before
`auth_from` nothing changes and `as_new_user()` raises. This is what keeps earlier stages' tests
running as regression tests. New fixture `find_plaintext(needle) -> list[str]`: places where an
exact string occurs, searched read-only in every Postgres table, every Mongo collection and every
replica's full log (env adapter `logs`). `Expect` gains `request_headers` (sent with the check's
request), and a dict value in `body_subset` now matches as a subset (`{"author": {"username":
"legacy"}}`). Revision 6: a list value matches a list of the same length element by element, so
`{"items": [{"id": 9}, {"id": 8}]}` checks a page's ids in order and ignores the other fields.

**Seeder (section 10).** `seed/spec.yaml` may have `users: {target_total, concurrency}`. In an
auth stage the seeder first tops users up through the API (`seed000000`, ... with passwords
derived from the name, a thread pool because the hash is CPU-bound), keeps `{username, id, token}`
of each in `seed_state.json` under `users`, then posts every seeded message as a user picked on a
Zipf curve (`messages.authors: {distribution: zipf, s: 1.1}`).

**Ledger (section 10).** In an auth stage `write_ledger` signs up a ledger user first, appends the
record `{"kind": "user", "key": "sNN-user", "id", "username", "token"}` and hands `write()` a
client that sends its token (`client.ledger_user` holds the record; `message_records` stamps
`author` on each record). Every later stage's `expect.py` must handle `kind: user` (check the
token still works) and whatever kinds earlier stages wrote.

**Rollout into the auth stage (section 10).** When the rollout goes from stage `auth_from - 1`
to `auth_from`, the background traffic (the old stage's, anonymous) runs post-heavy
(`{"post": 2, "get": 1}`) at half the old stage's load rate rather than 10%, a 401 on an anonymous write counts as expected (new replicas), and
every message it created that wasn't deleted (accepted by an old replica) becomes a ledger
record `{"kind": "rollout_message", "key": "sNN-r-<id>", "id"}` in `rollout.json`
(`ledger_records`). The orchestrator appends them to the ledger before step 8's persistence
check. validate-pack's `caught_by: rollout` jobs do the same and also count failed persistence
checks as caught. `theseus.load.api.background()` gains keyword arguments `mix` and
`anon_writes_401_ok`; `BackgroundTraffic.created_ids()`.

**Load (section 11).** `load.yaml` may set `tokens: N`: k6 `setup()` signs up and logs in N users;
posts use their tokens, edits and deletes only touch messages with their author's token, reads
stay anonymous. New op `login` (POST /sessions for one of those users, expects 201).
`thresholds.p95_by_name: {login: 500}` adds one check per request name (`p95_ms[login]`), on top
of `p95_ms` over `p95_of`. The ticket's Traffic section names both targets and the user count.


### Switching a schema or response across releases

Use `x-theseus-schema-variants` on an existing schema or response to supply its replacement
for a later range. Each entry is a complete replacement mapping with its own
`x-theseus-since` and optional `x-theseus-until`. At most one entry can apply at a stage.
Where no entry applies, the original mapping follows its ordinary stage bounds. This keeps
earlier API slices intact when a value changes type or a response returns after retirement.

### Ledger checks across permanent redirects

Set `Expect.redirect_status` to verify a redirect at the recorded URL and then check the
destination. The harness follows one same-origin relative location. A body subset may contain
a `RedirectTail(path, pattern)` in place of an old identifier to derive the current identifier
from a verified 301 redirect, without assuming the application's migration algorithm.

Use `Expect.paginated_item` for a record that must remain present in a growing collection.
The grader follows relative `links.next` URLs and matches one item against the supplied
fields. It fails for missing items, cyclic links, or a walk beyond 1,000 pages. The ordinary
`body_subset` list comparison still checks exact length and order for snapshot records.

### Optional services

Twitter adds Redis at Stage 19 (`REDIS_URL`) and RabbitMQ at Stage 20
(`AMQP_URL`). The harness brings up the declared services before replacing
replicas and preserves their data across checkpoints. Apps can use
`REPLICA_COUNT` to check peer readiness during an upgrade.

Serial grader tests can use the `services` fixture to stop and start optional
services, inspect Redis keys and publish or retrieve RabbitMQ messages.
Tests that simulate downtime must restore the service in a finally block.
