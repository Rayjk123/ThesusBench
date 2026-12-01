# load session notes

Branch `load`. Owns `theseus/load/**` (bodies of `api.py`), `packs/twitter/stages/*/load/**`,
`docker/k6/**` (not needed: the stock image is used), `tests/load/**`.

## Status

| Task | State | Verified by |
|---|---|---|
| L1 k6 runner (`api.run`) | done | stage 1-3 references on real stacks (table below); stub check (`tests/load/test_k6_docker.py`) |
| L2 chaos scheduler + lost writes | done | `in_memory_store` reports 1267 lost writes, reference 0; kill fired 0.03 s after the 60 s mark per Docker's event log |
| `api.background()` | done | during a real `rolling_deploy` on a stage 1 stack: 215 requests, 0 errors, 0 foreign ids, `stop()` took 0.2 s, no container left |
| Calibration | done, with a proposal | see "Calibration" and "Proposed changes" |

## Design

* **Files.** `spec.py` (load.yaml), `windows.py` (pure window/threshold/re-run/lost-write math),
  `k6proc.py` (container + log streaming), `chaos.py` (scheduler thread), `lostwrites.py`,
  `runner.py` (`run`, `background`), `k6/theseus.js` (JS lib mounted at `/lib/theseus.js`).
  Stage scripts are a few lines: they import the lib and, for stage 3, override `list`.
* **k6 container.** `grafana/k6:1.3.0@sha256:3ddc8b1a…` (override `THESEUS_K6_IMAGE`),
  `docker run --rm --network <stack>_default --cpus 1 --memory 1g --user uid:gid`, target
  `http://lb:8080`. Stage load dir at `/scripts:ro`, lib at `/lib:ro`, out dir at `/out`.
  Labels `theseus.load=1`, `theseus.stack=<stack>`. All docker calls go through
  `theseus.env.dockercli` (pinned DOCKER_HOST, credential-free config).
* **Raw log.** k6 runs with `--log-format raw`; the lib `console.log`s one JSON line per
  request to stderr: `{"t": start ms, "n": op, "s": status, "d": ms, "ok": 0|1, "id"?}`.
  The harness reads stderr line by line (so the start marker is seen within ms), writes
  `raw.jsonl`, and puts non-JSON lines (k6 warnings) in `k6.log`. `summary.json` is
  `--summary-export`; the end-of-test text goes to `k6-stdout.txt`.
* **Errors.** A request is an error unless its status is exactly the expected one:
  POST 201, GET 200, PATCH 200, DELETE 204, list 200 (data session's suggestion; same for
  `background()`). Network errors are status 0. k6 dropped iterations (app too slow for the
  VU budget) count as errors: each window's `missing = rate x window length - requests
  started - 1 s of tolerance`.
* **Stage 1 IDs (no list endpoint).** k6 `setup()` creates a read pool of `pool` messages
  (1000 for stage 1, 500 for 2-3) through the API in batches of 25, then prints the start
  marker. GET and PATCH pick from that pool; DELETE only removes a message the same VU
  created during the run (no own message yet: it does a POST instead).
* **Production safety (data session constraint).** The traffic only GETs, PATCHes or DELETEs
  ids this k6 run created itself (its pool or its own POSTs). Seeded and ledger ids are
  never touched. `windows.foreign_ids()` checks it from the raw log; `result.json` reports
  `extra.foreign_ids` (0 in every run so far). A unit test guards that stage scripts don't
  issue their own PATCH/DELETE.
* **Windows.** Offsets are from the start marker (`setup()` end = scenario start). Warmup
  (`warmup`) is excluded; requests starting after `duration` are dropped; the chaos window per
  action is `[kill, replica healthy again + 2 s)`, from the scheduler's own measurements; steady
  is everything else. `p95_of: [list]` scopes the p95 threshold to those request names
  (stages 2 and 3, "p95 under 50 ms for the list"); `LoadResult.p95_ms` is that scoped p95,
  and `extra.windows.steady.p95_all_ms` / `by_name` have the rest. Percentiles use linear
  interpolation (as k6 does).
* **Thresholds and re-run.** Met means `value < limit`. If something missed and every miss is
  within 10% of its limit, the attempt is re-run once; the better attempt counts (met beats
  missed, then the lower worst value/limit ratio). Lost writes from every attempt are summed.
  Output: `out_dir/attempt-N/{raw.jsonl,k6.log,summary.json,k6-stdout.txt,k6-cmd.json,
  chaos.json,attempt.json}` and `out_dir/result.json`.
* **Chaos.** `ChaosScheduler` thread waits for the start marker, then `kill_replica` at `at`,
  `start_replica` at `at + restore_after`, `wait_healthy`. A killed replica is always
  restarted, even if k6 ends early or the kill call errors. A `docker events` stream
  (`KillWatcher`) records Docker's own kill time, reported as `docker_kill_delta_s`.
* **Lost writes.** After the run and `wait_healthy`, every id acknowledged with 201 (pool and
  run POSTs) that the run never tried to DELETE is fetched through the LB (published port,
  16 threads). 404 = lost; other statuses are retried 3 times, then counted as lost
  (`unverified`). An attempted DELETE with any status excludes the id (it may have deleted).
* **background(stack, stage_dir, rate_scale).** Same script and mix at `rate x rate_scale`,
  pool `max(20, pool x rate_scale)`, duration 6 h as a safety net. Returns once the
  scenario has started (pool created), so the caller's deploy runs under traffic. `stop()`
  sends SIGINT (k6 stops within ~0.2 s), falls back to `docker rm -f`, is idempotent, and
  returns counts of requests after the start marker. Raw log: `runs/<stack>/load-bg/<ts>/`.
* **load.yaml** additions to the build-spec format: `pool`, `mix` (weights per op: get,
  post, patch, delete, list), `thresholds.p95_of`. `thresholds_during_chaos` is read either
  top-level (what the pack uses) or in the build spec's inline list-item form.

## How verified

```
uv run pytest tests/load -q                          # 34 passed, 2 skipped (Docker tests opt-in)
THESEUS_LOAD_DOCKER=1 uv run pytest tests/load/test_k6_docker.py -q -s
    # stub answering in 50 ms, 300 rps x 30 s: steady p95 52.1 ms, 0 errors, k6 CPU max 15% (<70%)
    # background(): 20 rps x 5 s, stop() < 15 s, ~100 requests, 0 errors, nothing left running
uv run python -m tests.load.calibrate --stage 1                       # reference, chaos on
uv run python -m tests.load.calibrate --stage 1 --mutant in_memory_store
uv run python -m tests.load.calibrate --stage 2 [--mutant no_index] [--pg-cpus 1] [--keep]
uv run python -m tests.load.calibrate --stage 3 --stack <seeded stack> --reuse
uv run pytest tests/grader tests/pack -q            # green (with tests/load: 170 passed, 2 skipped)
```

Seeding for calibration: `tests/load/seed.py` (48 concurrent POSTs through the LB, ~400/s:
10k in ~25 s, 100k in ~3.5 min). Bodies are short (`seed N`); the real seeder writes 5-280
chars.

## Calibration (2026-11-30, this Mac, Docker Desktop, three sessions sharing the host)

Each run: 120 s, warmup 15 s. Headroom = (limit - value) / limit. Postgres "1 CPU" means
`docker update --cpus 1` on the stack's postgres (see proposal 1); otherwise unlimited.

| Stage | App | Postgres | Steady p95 (scope) | Steady errors | Chaos errors | Lost writes | Headroom p95 / err / chaos |
|---|---|---|---|---|---|---|---|
| 1 | reference/01 | unlimited | 2.93 ms (all) | 0 / 16,369 | 1 / 4,631 (0.02%) | 0 of 4,668 | 97% / 100% / 98% |
| 1 | reference/01 (first run) | unlimited | 2.88 ms | 0 / 16,239 | 0 / 4,762 | 0 of 4,668 | 97% / 100% / 100% |
| 1 | in_memory_store | unlimited | 1.65 ms | 17.6% (404s) | 0.66% | **1,267** of 3,219 | fails steady errors + lost writes |
| 2 | reference/02 | unlimited | 1.62 ms (list) | 0 / 31,500 | - | 0 of 5,891 | 97% / 100% |
| 2 | reference/02 | 1 CPU | 2.00 ms (list) | 0 / 31,500 | - | 0 of 5,869 | 96% / 100% |
| 2 | no_index | unlimited | **8.11 ms (list) - passes** | 0 | - | 0 | 84% / 100% |
| 2 | no_index | 1 CPU | **3,455 ms (list) - misses** | 14,941 dropped iterations (pre-fix run) | - | 0 | -6,800% |
| 3 | reference/03 | 1 CPU | 6.13 ms (list) | 0 / 31,500 | - | 0 of 6,026 | 94% / 100% |
| 3 | reference/03 | unlimited | 19.32 ms (list) | 0 (20 dropped, within tolerance) | - | 0 of 6,034 | 81% / 100% |

Chaos timing (stage 1): kill fired at 60.001-60.002 s by the scheduler; Docker's event log
puts it at +0.030 / +0.035 s from the 60 s mark (target: within 0.5 s). Replica healthy again
1.2-2.1 s after restart. nginx's retries keep chaos errors near zero for the reference.

The no_index 1-CPU row was measured before dropped iterations counted as errors; then its
error rate read 0 while k6 dropped 14,941 iterations, which is why they now count.

Stage 3 at unlimited Postgres being slower than at 1 CPU is host noise (other sessions'
stacks were busy); both pass easily.

## Blocked / open

* **no_index is not caught on this host as specified** (stage 2, `caught_by: load`): with
  100k short rows Postgres does the top-N heapsort over a seq scan in ~5-8 ms on Apple silicon,
  p95 8 ms vs a 50 ms limit. It is caught by a wide margin once Postgres is pinned to 1 CPU
  (proposal 1). I did not change the threshold.
* The stage 3 doc says "Deep offsets plus an exact COUNT(*) on every request will miss" 100 ms;
  reference/03 does exactly that and passes with 81-94% headroom here. The 100 ms target
  doesn't bite on this host; tightening it would be a content decision.
* Not measured with the real seeder's 5-280 char bodies (data session's seeder): larger
  rows make the seq scan ~2x longer, still far under 50 ms without the CPU cap.

## Proposed contract / spec changes (not applied)

1. **Pin Postgres (and Mongo) to 1 CPU in the stack template** (`theseus/env/compose.py`,
   env-owned; CONTRACTS.md section 2 could say "replicas and services have `cpus: 1`").
   Replicas already have `cpus: 1`. Without a cap, Postgres gets every core of the Docker VM,
   so load results depend on the host's core count and on what else runs there, and the
   no_index mutant passes. With 1 CPU: reference/02 list p95 2.0 ms (96% headroom),
   reference/03 6.1 ms (94%), no_index 3.5 s (caught). Keep thresholds as in the Twitter tab.
   Alternative if env declines: lower stage 2's list p95 to ~5 ms (reference 1.6-2.0 ms,
   no_index 8 ms), but that is fragile across hosts; I'd not do it.
2. **CONTRACTS.md section 11** could record: raw log format and location
   (`out_dir/attempt-N/raw.jsonl`), `out_dir/result.json`; the load.yaml additions (`pool`,
   `mix`, `thresholds.p95_of`, top-level `thresholds_during_chaos`); `LoadResult.p95_ms` is
   the steady p95 over `p95_of` requests; the chaos window definition; dropped iterations
   count as errors; load traffic only touches ids it created.
3. Section 13 says `stages/NN/load/`; my runner writes whatever `out_dir` it's given, so the
   orchestrator should pass `runs/<run>/stages/NN/load`.
4. The task brief said `packs/twitter/stages/0{1,2,3}/load/`; the stage dirs are
   `01-crud`, `02-list`, `03-offset-paging`, so that's where load.yaml lives.

## Durable gotchas

* **Docker keeps only the last 256 events in memory.** Healthcheck execs from every stack on
  the host fill that in about a minute, so `docker events --since` after a run finds nothing.
  Stream `docker events` during the run instead (`KillWatcher`).
* k6 `--log-format raw` + `console.log(JSON)` on stderr is a cheap exact per-request log
  (300 rps uses <15% of k6's one CPU). `--out json` would be ~10 lines per request.
* constant-arrival-rate silently drops iterations when it runs out of VUs; a saturated app
  then shows a low error rate. Count the shortfall (`missing`).
* The `in_memory_store` mutant gives the same ids on both replicas (two counters), so
  lost-write candidates are de-duplicated by id.
* `docker` from a plain shell here needs `DOCKER_HOST=$(docker context inspect --format
  '{{.Endpoints.docker.Host}}')` when `DOCKER_CONFIG` points at the harness's credential-free
  config; `theseus.env.dockercli` does that for you.
* nginx's `proxy_next_upstream` retries idempotent requests, so a SIGKILLed replica costs the
  reference about one error (a non-idempotent POST) in a 20 s chaos window.

## Cleanup

All `ld-*` stacks, networks and the stub container were taken down. Images `ld-ref:01-03`
and `ld-mut:*` were removed; `grafana/k6:1.3.0` is kept (pinned, needed by runs).
