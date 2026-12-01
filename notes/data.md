# data session notes

Branch `data`. Owns `theseus/data/**` (bodies of `api.py`), `packs/twitter/stages/*/seed/**`,
`packs/twitter/stages/*/persistence/write.py`, `tests/data/**`, and `build_image` in
`theseus/env/stack.py` (+ its tests in `tests/env/test_build.py`).

## Status

| Task | State | Verified by |
|---|---|---|
| D1 seeder | done | `tests/data/test_seed.py` (unit, fake app + real `Clock`); real stack: see Integration |
| D2 ledger writer + `write.py` x3 | done | `tests/data/test_ledger.py`; real stack: stage 1 records graded by `theseus grade --suite persistence` in stages 1, 2, 3 |
| D3 rollout | done | `tests/data/test_rollout.py`; real stack: 01→02→03 rollouts and the `breaking_migration` mutant |
| Build fallback fix | done | `tests/env/test_build.py` (3 new unit tests, no Docker; the 4 Docker tests still pass) |

## Code

| File | What |
|---|---|
| `theseus/data/api.py` | Bodies only; delegate to the modules below. |
| `theseus/data/seed.py` | Spec loading (with inheritance), corpus body generator, clock-batched async seeder. |
| `theseus/data/clock.py` | Host client for the clock admin (`endpoints()["clock_admin"]`). |
| `theseus/data/ledger.py` | Runs `write.py`, validates, appends atomically; `message_records()` is the shared body of the pack's `write.py`. |
| `theseus/data/rollout.py` | Step 7: background traffic, `env.api.rolling_deploy`, `rollout.json`. |
| `theseus/data/traffic.py` | `HostTraffic`: httpx GET/POST mix at a fixed rate, `BackgroundTraffic` interface. `host_background()` is a drop-in for `load.api.background`. |
| `tests/data/integ_production.py` | Real-Docker integration driver (not collected by pytest). |

## Design decisions

**Counting for top-ups.** Stage 1 has no list and stage 2's list has no count, so the API
can't always report how many messages exist. The seeder keeps its own count in
`runs/<stack>/seed_state.json` (next to `endpoints.json`, same lifetime as the stack) and,
when the list reports `page.total` (stage 3 on), also reads that. "What's there" is the
max of the two: an app under-reporting its total can't make the seeder redo its own work,
and other writers (ledger, load) count once the API can see them. Consequence: in stages
1-2 messages written by load tests and the ledger aren't counted, so production ends up a
little over target (by a few hundred to a few thousand). That's harmless.

**Timestamps.** Read clock `T0` (≥ any timestamp the API has returned). Batch i is created
with the clock frozen at `T0 - span + i*span/batches` (oldest first, all `< T0`), one
freeze per batch, so a batch's messages share `created_at` and tie-break by id. After
seeding (also on failure, in `finally`) the clock is put back where it would have been:
frozen at `T0` if it was frozen, else frozen at `T0 + elapsed` and resumed. So it never
reads earlier than before seeding, and running time continues with the same offset.

**Failure handling.** POSTs retry 4 times on 5xx/429/connection errors (a retry after a
connection error may double-create; acceptable for seed data). A batch where nothing
succeeds aborts with `SeedError`; more than 1% failed creates overall also raises. The
count file is updated after each batch, so a crashed seed resumes as a top-up.
`out_dir/seed.json` always records the outcome.

**rng.** `api.seed` has no rng argument; bodies use `Random("seed:<stack>:<stage>:<count>")`.

**Ledger.** `write.py` returns records; the harness validates (stage, kind, key present;
stage matches; keys unique within the call *and* against the existing ledger) and appends
all in one flocked write, so a failing writer or a re-run of the same stage appends
nothing (re-running a stage's write raises `duplicate ledger key`, by design: the ledger
is never rewritten). Keys are `sNN-m-NNNNNN`. Stage 1 writes 300 records (60 edited, 40
deleted); stages 2 and 3 write 200 (40 edited, 30 deleted). Every 7th body is a tricky one
(combining marks, ZWJ emoji, 280 emoji, leading/trailing spaces, injection strings,
`​`, tab/newline); every body ends with ` [<key>]` so a mix-up is visible.

**Rollout.** Traffic starts, 2 s settle, `rolling_deploy`, 2 s settle, traffic stops. The
settle windows count old-only and new-only serving too. If `load.api.background` raises
`NotImplementedError` (still a stub on this branch) the deploy runs without traffic and
`rollout.json` says `"traffic": "unavailable"`; `None` (no load.yaml) gives `"none"`.
`rolled_back = not ok` unless `rolling_deploy` raised (then it's re-raised and
`rollout.json` records `exception`). `rollout.json` = `RolloutResult` fields + image,
stack, traffic source, deploy seconds, up to 20 error samples.

**Build fallback.** `build_image` now raises `stack.BuildProxyUnavailable` (a
`RuntimeError`) if the proxy can't be started, after appending a `_builds.jsonl` record
with `rc: null` and the `error`. No build of any kind runs. `THESEUS_BUILD_MODE=plain` is
still an explicit opt-in; its record now says `reason: "THESEUS_BUILD_MODE=plain"`.
`tests/env/test_build.py` no longer has a module-level `docker` mark/autouse proxy
fixture, so the new unit tests run without Docker.

## Integration (real Docker, macOS, Docker Desktop)

Images: `api.build_image(Path('packs/twitter/reference/NN'), 'theseus-dt:NN')` for 01-03, and
`theseus-dt:03-breaking` from a copy of `reference/03` with
`git apply packs/twitter/mutants/breaking_migration.patch`. Driver:
`uv run python tests/data/integ_production.py OUT [--only main|breaking]`, with
`theseus.data.traffic.HostTraffic` (20 rps, 70% GET by id / 30% POST, from the host to the
LB) injected as `load.api.background`.

**Main run** (one stack `dt-prod`, production role; per stage: rollout, persistence grade,
ledger write, grade again, seed; then `restart_all` and grade stage 3 once more). Every
grade is `theseus grade --suite persistence --ledger ...`:

| Step | Result |
|---|---|
| stage 1 ledger write, grade 01 | 300 records, persistence 300/300 pass |
| seed 01 | 10,000 created in 18.2 s (551/s), span 30d |
| rollout 01→02 under traffic | ok, 192 requests, **0 errors** (0.0%), deploy 5.6 s |
| grade 02 (stage 1 records) | 300/300 pass; after stage 2 write 500/500 |
| seed 02 (top-up via own count, no total in stage 2) | 90,000 created in 175.2 s (514/s), 180 batches, created_at 2025-12-01 → 2026-11-29, 0 failed |
| rollout 02→03 under traffic | ok, 243 requests, **0 errors**, deploy 8.1 s |
| grade 03 | 500/500 pass; after stage 3 write 700/700 |
| seed 03 (inherits 02's spec) | no-op: `page.total` = 100,739 ≥ 100,000 |
| `restart_all`, grade 03 | 700/700 pass |

100,000 messages over 365 days: **193 s in total (10k + 90k), well under 10 minutes.**
Clock before seed 02: running, offset −4 ms; after: running, offset −6 ms (restored to
`T0 + elapsed`, not frozen).

**breaking_migration** (stack `dt-bm` on 02 with stage 1+2 ledger data, rollout to
`theseus-dt:03-breaking`, traffic as above): ok (new replicas healthy, no rollback),
191 requests, **17 errors (8.9%)**, all `500 internal` on GET/POST served by the old 02
replica after the new replica's migration renamed `body` to `text`.

Unit/regression: `uv run pytest tests/data -q` (27 pass), `uv run pytest tests/grader tests/pack -q`
(136 pass), `uv run pytest tests/env/test_build.py -q` (7 pass, incl. 4 with Docker).
No `dt-*` containers or volumes left.

## Proposed contract changes

1. **`seed()` count state and checkpoints.** The seeder's own count lives in
   `runs/<stack>/seed_state.json`, outside the volumes, so a forked start or a restore
   from `checkpoints/NN/` loses it (stage 2 would then see 0 seeded and add 100,000 on top
   of stage 1's 10,000). Proposal for section 13: the orchestrator copies
   `runs/<stack>/seed_state.json` into `checkpoints/NN/` and back on restore. (Or add an
   optional `seeded_before: int | None` to `seed()`; I prefer the copy, no signature change.)
2. **`RolloutResult` / `rollout.json`.** Add `traffic: "background" | "none" | "unavailable"`
   to the documented `rollout.json` (already written as an extra key), so a report can tell
   "0 errors" from "no traffic".
3. **Section 10 wording.** "errors: non-2xx/3xx/4xx-by-design" — `HostTraffic` treats any
   status other than the one expected for that request (201 for POST, 200 for GET of an id
   it created) as an error. `load.background` should do the same, since a 404 on a GET of a
   just-created id during a deploy is a real failure.

## Durable gotchas

- **Load tests must not delete or edit ids they didn't create.** Stage 1's load mix has
  5% DELETE and 5% PATCH; if k6 picks random ids from the seeded/ledger range, it will
  delete ledger records and fail persistence. (For the `load` session.)
- `api.rollout`'s settle default is read from `rollout.SETTLE_S` at call time; tests
  patch that module attribute.
- The seeder holds the clock frozen in the past for the whole seed. Nothing else may run
  against production during step 9 (no background traffic, no load), or its writes get
  past timestamps too.
- `breaking_migration` only shows errors because old and new replicas serve side by side:
  `rolling_deploy` drains only the replica being replaced, so the old replica keeps
  serving after the new one's migration renames the column.
