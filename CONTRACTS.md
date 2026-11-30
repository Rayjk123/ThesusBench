# TheseusBench: shared contracts

These are the interfaces three parallel build sessions depend on. They are
**frozen**. If you need a change, don't make it; write it under "Proposed contract
changes" in your `NOTES.md` and work around it.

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
| Frozen, shared | nobody | `CONTRACTS.md`, `schemas/**`, `theseus/grader/interfaces.py`, `theseus/env/endpoints.py`, `theseus/env/api.py` (signatures only: `env` fills in bodies) |

Don't edit another session's paths. `pyproject.toml` is shared: add
dependencies only to your own optional-dependency group (`env`, `grader`,
`pack`). Each session keeps a `NOTES.md` at `notes/<session>.md` with what's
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
| `clock` | 7000 | Clock service, public API only |
| `pkg-proxy` | 4873 / 3141 | Verdaccio (npm) / devpi (PyPI) caching proxies. Shared across stacks. |
| `control-api` | 7100 | Working stack only. The agent's handle on its deployment. |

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
| `NPM_CONFIG_REGISTRY` | `http://pkg-proxy:4873/` (build time) |

The app's repo has a `Dockerfile` at its root. The image serves HTTP on `PORT`, answers
`GET /healthz` with `200 {"status":"ok"}` once ready, and runs its own migrations on
start, safely with two replicas starting at once. Python or Node only.

## 4. Clock service

Public, on port 7000 (apps use this):

- `GET /now` returns `{"now": "2026-01-05T09:30:00.000Z", "epoch_ms": 1767605400000}`.
  The format is RFC 3339, UTC, milliseconds, `Z`.

Admin, on port 7001, published to the host only, never on the stack network:

| Call | Effect |
|---|---|
| `POST /admin/freeze` `{"at": "<iso>"}` or `{"at": null}` | Freeze at `at`, or at the current clock time if `null` |
| `POST /admin/advance` `{"ms": 60000}` | Move the clock forward. Works frozen or running. Negative values give `400`. |
| `POST /admin/resume` | Unfreeze and keep running from the current clock value. No jump. |
| `POST /admin/reset` | Real time, not frozen, offset 0 |
| `GET /admin/state` | `{"frozen": bool, "now": "<iso>", "offset_ms": int}` |

Clock time never goes backwards except through `reset`.

## 5. Harness-side environment API (`theseus/env/api.py`)

The grader's `deployment` fixture and the orchestrator call these Python functions. `env`
implements them, and `grader` uses them (with a fake in its own tests). See the
signatures in `theseus/env/api.py`.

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
  mutants/mutants.yaml            # [{name, base: "01", expect_failing: [test ids]}]
```

**OpenAPI slicing.** The loader takes stage N's `openapi.yaml`, removes every path,
operation, parameter or schema property whose `x-theseus-since` is greater than N, then
removes all `x-theseus-*` keys. The result is what the agent sees and what the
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

`stage` and `suite` may be set in a module with `pytestmark`. If `suite` is missing, it
comes from the folder name (`tests/feature/` gives `feature`).

**Test ID:** `f"{stage:02d}.{suite}.{name}"`, where `name` is the test function name
without its `test_` prefix, plus `[param-id]` for parametrized tests. For example:
`03.feature.walk_all_pages`, `01.security.sqli_body[drop_table]`. Function names
must be unique within a stage and suite.

**Fixtures:** names, types and behaviour are in `theseus/grader/interfaces.py`.
Pack tests may only use those fixtures, plus `pytest` builtins and the helpers in
`theseus.grader.lib` (also listed in `interfaces.py`).

**Persistence:** `persistence/expect.py` defines
`expect(record: dict) -> Expect`. `Expect` lives in `theseus.grader.interfaces`.

## 8. Results

`results/NN.json` validates against `schemas/results.schema.json`.
