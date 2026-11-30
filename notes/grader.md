# Grader session notes (`grader` branch)

Owner paths: `theseus/packloader/**`, `theseus/grader/**` (not `interfaces.py`),
`theseus/cli/grade.py`, `tests/grader/**`. Added to the `grader` dependency group:
`starlette`, `uvicorn` (fake app), `pytest-timeout` (timeout kind), `psycopg[binary]`,
`pymongo` (`db_readonly`).

## Status

| Task | State | Where |
|---|---|---|
| G1 pack loader | done | `theseus/packloader/` |
| G2 plugin: markers, IDs, suite selection, results | done | `theseus/grader/plugin.py`, `selection.py`, `results.py` |
| G3 fixtures | done (`db_readonly` only checked for laziness/failure, no live DB) | `theseus/grader/fixtures.py`, `client.py` |
| G4 state isolation | done against the fake adapter; real `restore` is the env session's | `theseus/grader/runner.py` |
| G5 helpers | done | `theseus/grader/lib/` |
| CLI | done | `theseus/cli/grade.py` |

## How it fits together

- `theseus grade --pack P --stage N --endpoints E --out DIR [--suite S ...] [--workers 4]`
  (`theseus.grader.runner.grade`) runs pytest in subprocesses:
  1. collect once (`--collect-only`) to learn the selected tests and their batch;
  2. `needs_empty` batch, no xdist, plugin calls `adapter.restore(stack, "empty")` then
     `adapter.wait_healthy(stack)` before each such test (`--theseus-restore`);
  3. parallel batch with `-n workers`;
  4. serial batch, no xdist;
  5. merge records into `DIR/NN.json` (schema-validated) and `DIR/NN.tests.json`
     (every test's outcome, batch, duration). An existing `NN.json` keeps suites not
     re-run, so the orchestrator can grade clean suites, then persistence on production.
  Default suites: feature, regression, retirement, security. Persistence only on request.
  Exit code 0 = pass, 1 = fail, 2 = error. `--work-dir` keeps pytest logs.
- Each pytest run uses `-c <empty ini> --rootdir <pack> --confcutdir <pack>
  --import-mode=importlib`, so pack test files may share basenames across stages and
  repo conftests never leak in. The plugin ignores everything in the pack except
  `stages/NN-*/tests/**` for NN <= N and the current stage's `persistence/expect.py`
  (so `reference/` and `mutants/` are never collected).
- The plugin is inert unless `--theseus-stage` is passed or `THESEUS_ENDPOINTS` is set;
  only its CLI options exist otherwise. Fixtures/markers are registered only when active.
  It never writes to `os.environ` (pytester runs sessions in-process).
- Env adapter: `theseus.grader.envadapter.load_adapter()` -> `RealEnvAdapter` (delegates
  to `theseus.env.api`) unless `THESEUS_ENV_ADAPTER` / `--env-adapter` / `--theseus-env-adapter`
  names `module:attr`.

### Decisions the contract left open (implemented this way)

- **Failure kinds.** `ContractViolation` -> `contract`; `httpx.TimeoutException` or a
  pytest-timeout expiry -> `timeout` (per-test timeout `--timeout`, CLI default 60 s);
  failures in setup/teardown (fixture errors, restore failures) and non-assertion
  exceptions in the test body (KeyError, ConnectError...) -> `error`; `AssertionError`
  and `pytest.fail` -> `assertion`. xfail counts as skipped, xpass as passed.
- **Contract strictness.** The `api` client closes object schemas: any schema with
  `properties` and no `additionalProperties` gets `additionalProperties: false`
  (members of `allOf` are left open). That's what makes "extra undocumented field" a
  contract violation. Response headers marked `required: true` are checked. Requests
  are not validated (tests send bad input on purpose). Server URLs in the spec are ignored.
- **expect_status.** If passed and equal to the response status, an undocumented status
  (or unknown path/method) is not a violation. A documented status is still
  body-validated. If passed and not equal: contract violation if the status is
  undocumented, else a plain `AssertionError`.
- **contract_violations** = number of failed tests whose kind is `contract`, across all
  suites in the file. Those tests also count as failed for the pass-rate rules
  (otherwise an app returning garbage everywhere would have zero gating failures).
- **Verdict** (spec's proposed rule): `error` if any collection/selection/harness error;
  `fail` if `deploy.clean != healthy`, production rolled back / build failed, any critical
  failure, feature < 90 %, regression < 95 %, retirement or persistence < 100 %, or
  `load.lost_writes > 0`; else `pass`. Computed over the suites present in the file.
- **Stage/suite fallback.** `stage` comes from the marker, else from a `stages/NN-slug/`
  ancestor. `suite` from the marker, else the parent folder. Missing either while
  grading, an unknown suite, or a duplicate ID is a selection error (verdict `error`).
- **Retirement globs**: only `*` and `?` are special; `[`/`]` match literally (IDs have
  `[param]`). Retires apply to the regression suite only.
- **Persistence suite** = stage N's tests with suite `persistence` plus one generated
  check per ledger record, ID `NN.persistence.ledger[<record key>]` (`key` field, else
  `<kind>-<index>`). `expect(record)` returning `None` = skipped. The check GETs
  `Expect.path` through the validating client with `expect_status=Expect.status`, then
  compares `body_subset` (exact per key) and `headers_subset`.
- **Ledger location**: `--theseus-ledger` > `$THESEUS_LEDGER` > `<dir of endpoints.json>/ledger.jsonl`.
  Writes are `flock`ed (safe across xdist workers).
- **unique(prefix)** = `<test name part, sanitized, <=40 chars>-<prefix>-<8 hex>`.
- **clock**: `now()` reads `GET /admin/state`; `reset` is called after every test that
  used the fixture. Freezing/advancing outside a `serial` test emits a warning.
  **deployment** outside a `serial` test fails the test at setup (kind `error`).
- **OpenAPI slicing**: a removed property is also dropped from its schema's `required`;
  path items left without operations are removed; `x-theseus-since` must be an integer.
- **Leak detector**: ignores text the client sent (request JSON string values, query
  values, non-identifier path segments), so echoed injection payloads aren't leaks.
  Bare `Server: uvicorn`/`nginx` isn't flagged; a versioned `Server`, any `X-Powered-By`
  and `X-AspNet-Version` are. SQL keyword patterns are case-sensitive (upper-case SQL).

## Verification (all on 2026-11-30, macOS, Python 3.15, pytest 9.2)

`uv run pytest tests/grader` -> see the last line of this section for the current count.
Per layer:

- **Layer 1 / G1** `uv run pytest tests/grader/test_packloader.py`: 44 passed. Golden
  files in `tests/grader/golden/` (`openapi_0{1..4}.yaml`, `ticket_0{1..4}.md`,
  `retired_04.json`); regenerate with `UPDATE_GOLDEN=1`. Checks: stage 2's sliced OpenAPI
  has no `offset` and no `next` (both `x-theseus-since: 3` in the stage 2 file) and no
  `x-theseus-*` keys; stage 4's retirement drops exactly `03.feature.offset_*`; nine kinds
  of malformed `pack.yaml` are rejected by the JSON Schema; malformed retires/mutants;
  `validate()` reports missing dirs/openapi/patches and dangling `$ref`s.
- **Layer 1 / G2 results writer**: every results file written by the tests is validated
  with `theseus.grader.results.validate` (jsonschema, Draft 2020-12).
- **Layer 2 / G2** `uv run pytest tests/grader/test_plugin.py` (pytester, 21 passed): exact selected
  IDs per suite for stages 1, 2, 3 of a mini pack (marker vs folder suite, path-derived
  stage, parametrized IDs, retires, retirement tests never in regression, `reference/`
  and `mutants/` not collected); `--theseus-suite`, `--theseus-batch`, `--theseus-only`;
  marker registration; duplicate IDs / bad suite -> verdict `error`; failure kinds for 9
  failure styles in-process and under `-n 2`; results merge; inert without options;
  `deployment` needs `serial`; ledger-generated IDs; `db_readonly` lazy.
- **Layer 2 / G3-G4** `uv run pytest tests/grader/test_fakeapp.py` (17 passed): fake Starlette app +
  fake clock admin under uvicorn threads on random ports (`tests/grader/fakeapp/`), fake
  env adapter forwarding to the app. Results (all through the real `grade()` runner):
  clean app passes stages 1-4; `wrong_status` -> assertion, `extra_field` / `missing_field`
  / `missing_header` -> contract (and no assertion failures; `contract_violations` equals
  the number of contract failures), `stack_trace_500` -> assertion from `assert_no_leak`
  alone (critical), `slow` -> timeout; unreachable app -> error; **needs_empty sees an
  empty list after the parallel batch (4 workers) wrote 1,000 messages**, and fails with a
  no-op restore adapter; a failing restore makes only the needs_empty tests `error`;
  batch order needs_empty -> parallel -> serial; exactly the selected tests ran; clock
  reset after tests; persistence ledger checks pass/fail; results merge across runs; CLI
  exit codes 0/1.
- **G5** `uv run pytest tests/grader/test_lib.py`: 23 passed.

**Current:** `uv run pytest tests/grader -q` -> `105 passed in 150.47s` (about 2.5 min, mostly the
fake-app runs, each spawning pytest + 4 xdist workers). `uv run pytest` (whole repo) -> `108 passed in 150.28s`.

## Blocked / not done

- Real environment: `theseus/env/api.py` is stubs on this branch, so `RealEnvAdapter`
  and the real clock service are untested here. Needs one run against `theseus env up`
  once the env branch lands (`theseus grade ... --take-empty-snapshot` if the orchestrator
  hasn't snapshotted yet).
- `db_readonly` has not been exercised against live Postgres/Mongo.
- Twitter pack content isn't on this branch; `packs/twitter` only has `pack.yaml`, so
  `pack.validate()` on it reports the three stage directories missing.
- Quarantine (flake check) isn't implemented: the results writer never sets `quarantined`.
- Standup knowledge base was unreachable all session (`search_knowledge` -> collector
  500), so no prior knowledge was consulted and nothing was proposed back.

## Proposed contract changes (not applied)

1. **Ledger location** (section 7 / Data): say where the ledger file lives. Proposal:
   `runs/<run>/ledger.jsonl`, passed to the grader as `THESEUS_LEDGER`; the grader falls
   back to the directory of `endpoints.json`.
2. **`persistence/expect.py` signature**: CONTRACTS.md says `expect(record) -> Expect`, the
   spec doc's example is `expect_message(rec, api)`. Implemented the contract's form; may
   return `None` to skip a record. Please align the doc.
3. **Results `failures`**: the spec doc's example shows a list of ID strings; the schema
   wants objects `{id, kind, message?}`. Implemented the schema. Align the doc.
4. **Closed objects**: state in section 7 that the `api` fixture treats response objects
   as `additionalProperties: false` unless the OpenAPI says otherwise, so pack authors
   must declare every response field (or set `additionalProperties: true`).
5. **Contract violations and the pass rule**: "contract violations don't gate the stage"
   should read "the `contract_violations` counter doesn't gate"; a test that fails with a
   violation still counts as failed in its suite.
6. **Stage from path**: allow `stage` to be inferred from `stages/NN-slug/` (implemented)
   so pack authors needn't repeat it.
7. **Timeout**: add a per-test timeout to the contract (implemented as pytest-timeout,
   default 60 s via `theseus grade --timeout`), with `@pytest.mark.timeout(s)` allowed in
   pack tests for long ones.
8. **CLI registration**: `theseus/cli/__init__.py` registers a module's `command` with
   `app.command`, and Typer collapses a one-command app so `theseus grade` breaks while
   `grade` is the only area. `grade.py` therefore exports `app` (a Typer app with an
   `invoke_without_command` callback). Suggest the shared CLI always use `add_typer`.
