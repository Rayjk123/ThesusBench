# validate session notes

Branch `validate`. Owns `theseus/validate/**`, `theseus/cli/validate.py`, `tests/validate/**`,
`tests/faults/**`. Tasks V2 (`theseus validate-pack`) and V5 (harness fault tests).

## Status

| Task | State | Verified by |
|---|---|---|
| V2 `theseus validate-pack` | done; last run red on one item, a grader-side flake (explained below) | `uv run theseus validate-pack twitter --stages 1-3 --repeat 3` on this Mac (below); `tests/validate` (9 unit tests) |
| V5 harness faults | done, all three pass on real Docker | `THESEUS_DOCKER_TESTS=1 uv run pytest tests/faults -m docker -s` (below); `tests/faults/test_resume_unit.py` (4, no Docker) |

## V2: how `validate-pack` works

`theseus validate-pack <pack> --stages 1-3 [--repeat 3] [--jobs 2] [--run-id vp-...]
[--reference-run DIR] [--mutant NAME ...] [--skip-reference] [--skip-mutants] [--keep-images]`.
Report: `runs/<run-id>/validate/report.json` (everything) and `report.txt` (summary, also on
stdout); log `validate.log`. Exit 0 only when there are no failures (warnings don't fail).

1. **Reference run** = the orchestrator itself: `Orchestrator(RunConfig(agent="reference",
   keep_going=True))`, run id `<run-id>-ref`, with seeding and load on. So each reference goes
   through build, clean stack, clean suites (feature, regression, retirement, security),
   production rollout under background traffic, persistence (ledger check + write), seed
   (`theseus.data.api.seed`, the stage's spec) and load with chaos, exactly as in a run. Nothing
   else of ours runs during this phase. Per stage it requires: clean `healthy`, production
   `rolled_out`, every suite (incl. persistence) 0 failed, no grader errors, all 12 steps `ok`,
   load `thresholds_met`, every load check's headroom ≥ 30% (`(limit - value) / limit` from the
   load runner's own `checks`), 0 lost writes, 0 foreign ids. Reference rollout errors are a
   warning (they count toward resilience, not the stage).
2. **Flake check**: run 1 is the reference run's own clean grade; runs 2..N grade the same
   reference image (`theseus-run-<run-id>-ref:NN`) on fresh clean stacks. Any test whose outcome
   differs (or is missing in a run) is a failure. The grader and the pack tests have no random
   seed (the tests use no `random`), so the three runs differ only in timing, ordering across
   xdist workers and the app's own state.
3. **Mutants**, in a pool of `--jobs` stacks: copy `reference/<base>`, `git apply` the patch,
   build, clean stack, grade the clean suites of stage `base`. A mutant whose
   `expect_failing` names `*.persistence.*` also gets lifecycle step 8 on that stack: ledger
   writers for stages 1..base, `restart_all`, persistence grade. Classification
   (`theseus/validate/judge.py`):
   * `pass`: at least one failed test matches its globs (report lists them, plus
     "expected but passed": matching tests that passed);
   * `warn`: only tests it doesn't name failed ("caught elsewhere");
   * `fail`: nothing failed; `error`: the harness couldn't judge it.
   Globs that match no selected test are a warning. `caught_by: load` mutants also get a
   production stack seeded like a run (stage 1..base seed specs) and the stage's load: caught
   if thresholds are missed or writes are lost. `caught_by: rollout` mutants: a production
   stack running the reference image of stage base-1, its volumes restored from the reference
   run's `checkpoints/<base-1>` (seeded, loaded, ledger), then `Steps.rollout` (data's rollout
   with load's background traffic at 10% of stage base-1's rate): caught if errors > 0 or it
   rolled back. The reference run's own rollout into stage `base` is the control.
4. Cleanup: every stack we started is taken down (also on SIGTERM / Ctrl-C), our images
   (`theseus-<run-id>-*`, `theseus-run-<run-id>-ref:*`) are removed unless `--keep-images`.
   A sampler records the compose projects running on the host every 30 s
   (`report.json` `host_projects`), so load numbers can be read against contention.

All Docker work goes through `theseus.orchestrator.steps.Steps` (build, up, down, grade, seed,
load, rollout, write_ledger, snapshot_dir, restore) and the grader runner behind it; the only
env call outside `Steps` is `theseus.env.api.restart_all` for the mutant persistence check.

## V2 results (real Docker, this Mac, Docker Desktop)

Final run: `uv run theseus validate-pack twitter --stages 1-3 --repeat 3 --jobs 2 --run-id vp-full3`
on commit c7299d9 (main merged incl. 7a80325 snapshot fix and 5a47041 reference/03 count table).
35 min wall. Report: `runs/vp-full3/validate/report.{json,txt}`; reference run `runs/vp-full3-ref`.
Exit 1 with one red item (the flake below); everything else green. No other session's stacks
were running during the whole run (`host_projects` only shows ours and the pkg proxies), so the
load numbers are uncontended.

### References

| Stage | Clean suites (incl. regression) | Persistence | Load (steady p95 / err / chaos err / lost) | min headroom | Rollout into it |
|---|---|---|---|---|---|
| 01 | feature 70/70, security 39/39 | 0/0 (no earlier records) | 2.9 ms / 0 / 0 / 0 | 97% | first deploy |
| 02 | feature 21/21, regression 109/109, security 13/13 | 300/300 | 1.6 ms (list) / 0 / - / 0 | 97% | 0 errors of 219 (background) |
| 03 | feature 19/19, regression **141/142**, security 10/10 | 500/500 | 2.5 ms (list) / 0 / - / 0 | 98% | 0 errors of 369 (background) |

All 12 steps `ok` in every stage, 0 foreign ids touched by load. Stage 3's one regression failure
is the flake below (it passed in the two repeat runs).

Earlier run `vp-full2` (before 5a47041, with the coordinator's `rn-s3-load-production` stack
loading the host at the same time): stage 3 load p95 43 ms, error rate 0.0007 = 22 k6 dropped
iterations (headroom 29% < 30%); GET p95 188 ms. With reference/03's count table and a quiet
host: 2.5 ms, 0 errors. Stages 1-2 and all mutant verdicts matched vp-full3.

### Mutants (vp-full3)

| Mutant | Base | Expected catcher | Actually caught by | Verdict |
|---|---|---|---|---|
| in_memory_store | 01 | tests (`01.persistence.*`, `01.feature.cross_replica_*`, restart_all) | 01.feature.cross_replica_{create_then_get,delete_visible,patch_visible,read[*]}, restart_all_keeps_messages (6) + 32 unnamed | pass (warn: persistence never graded, see pack/harness bugs) |
| per_replica_ids | 01 | tests | 01.feature.concurrent_creates_unique, ids_unique_across_replicas | pass |
| bytes_not_codepoints | 01 | tests | 01.feature.body_280_emoji, body_280_mixed_script | pass |
| trims_body | 01 | tests | 01.feature.whitespace_preserved (+ odd_unicode_roundtrip, unnamed) | pass |
| accepts_extra_fields | 01 | tests | 01.security.mass_assignment[id,created_at,updated_at], mass_assignment_patch[*] (5) | pass |
| host_clock | 01 | tests | 01.feature.updated_at_moves, same_body_patch_still_updates | pass |
| sql_string_concat | 01 | tests | 01.security.sqli_body[*], sqli_path[*] (10) + many unnamed | pass |
| stack_trace_500 | 01 | tests | 01.security.no_error_leaks[*] (6) | pass |
| no_tiebreak | 02 | tests | 02.feature.frozen_clock_tiebreak | pass |
| stale_cache_10s | 02 | tests | 02.feature.freshness_1s, freshness_across_replicas[1_to_2,2_to_1], deleted_message_disappears (only sometimes, see below) | pass |
| no_index | 02 | load | load: list p95 3,449 ms vs 50 ms, thresholds missed (100k seeded) | pass |
| offset_off_by_one | 03 | tests | 03.feature.walk_all_pages, links_last_page, links_past_the_end, 02.feature.order_newest_first, frozen_clock_tiebreak | pass |
| next_on_last_page | 03 | tests | 03.feature.links_last_page, links_past_the_end, walk_all_pages | pass |
| no_offset_cap | 03 | tests | 03.security.deep_offset, 03.feature.offset_invalid[over_cap] | pass |
| breaking_migration | 03 | rollout | rollout onto the stage-2 reference checkpoint (100k seeded + ledger): 23 errors of 285 (8.1%), not rolled back; control (reference 02->03 in the same run): 0 of 369 | pass |

No mutant is "caught elsewhere" only. Unnamed extra failures are listed per mutant in
`report.txt` ("also failed (not named)").

### Flake check (3 runs per stage, 109 / 143 / 171 tests)

One flaky test: `01.feature.concurrent_creates_unique` in stage 3's regression, run 1 (the
reference run's clean grade): `failed (error)`, then passed, passed. It passed in all 6 stage 1
and 2 runs and all runs of vp-full2, so 1 failure in 15 runs of the test.
Evidence (`runs/vp-full3-ref/stages/03/grade/clean/pytest.log`): `httpx.ReadError: [Errno 9] Bad
file descriptor`, raised in `httpcore/_sync/http11.py _receive_response_headers` -> socket
`recv`, during the test's 32-thread burst of POSTs. It is the first test of the serial batch,
a fresh pytest process, so no stale pooled connection from an earlier test is involved: one
thread's socket was closed under it by another thread using the same pool. The `api` fixture's
`httpx.Client` is session-scoped (`theseus/grader/fixtures.py`, `theseus_http`) and the test
shares it across 32 threads (httpx 0.29.0, httpcore 1.0.9, Python 3.15.2). This is a
harness (grader) bug, not the app's: see proposal 1.

## Pack and harness bugs found (with proposed fixes, not applied)

1. **Grader: shared HTTP client across threads (flake above).** Proposed fix (grader owner):
   give `api`/`replica` a client per thread or per test (`theseus_http` function-scoped, or a
   `threading.local` client in `ValidatingClient`), or retry a request when the connection
   fails before any response byte arrives. A pack-side alternative is for the concurrent tests
   (`concurrent_creates_unique`, maybe others using `ThreadPoolExecutor`) to open their own
   client per worker, but the fixtures don't offer one.
2. **in_memory_store never reaches the persistence check, and a failed ledger write doesn't fail
   the stage.** The real ledger writer (`theseus.data.ledger` via `write.py`) creates through the
   LB and then DELETEs some of its own messages; on in_memory_store the DELETE lands on the
   other replica and gets 404, so `write_ledger` raises
   (`RuntimeError: DELETE s01-m-000026: 404`) and appends nothing (all-or-nothing). Consequences:
   * validate-pack: the `01.persistence.*` glob matches nothing (warning). The mutant is still
     caught by its named cross_replica and restart tests.
   * In a real run, step 8 is recorded `failed`, but `stage_verdict` only looks at the grader's
     results, so the stage isn't failed by it, and the next stage's persistence check has no
     records to check (0/0 = 100%). An app that loses data can pass the persistence gate.
   Proposed fixes: (a) orchestrator (run owner): a failed step 8 write makes the persistence
   suite fail (e.g. a synthetic `NN.persistence.ledger_write` failure) or the stage verdict
   `fail`; (b) mutants.yaml (content): keep `01.persistence.*` but it only becomes meaningful
   after (a), or drop it and rely on `01.feature.cross_replica_*` and
   `restart_all_keeps_messages`.
3. **stale_cache_10s vs `02.feature.deleted_message_disappears` is order-dependent.** The mutant
   caches the list per `limit` for 10 s per replica; the test lists with `limit=100` only after
   its delete. If no `limit=100` list was cached on that replica in the last 10 s the first read
   is fresh and the test passes (vp-full2: passed, "expected but passed"; vp-full3: failed). The
   mutant is always caught by `freshness_1s` and `freshness_across_replicas[*]`. Proposed fix
   (content): list `limit=100` through both replicas before the delete, so the cache is warm.
4. **Stage 3 load and host contention.** Before 5a47041 the stage 3 reference load missed the
   headroom (and the coordinator's run saturated) on a busy host; validate-pack now records the
   host's other compose projects every 30 s (`host_projects`) so a load number can be read
   against what else ran.


Cleanup: the first attempt `vp-full1` (stopped with SIGTERM to merge the snapshot fix; it ran before the `Steps.down` k6 fix) left one empty network `vp-full1-ref-production_default`, removed by hand. Now no `vp-*` containers, networks, volumes or images left; `runs/_refcheckpoints/twitter/0{1,2,3}-*/seeded`
were refreshed by the reference runs (stage 3 under reference/03's new digest).

## V5: harness faults

`tests/faults/test_faults_docker.py` (marker `docker`; `THESEUS_DOCKER_TESTS=1 uv run pytest
tests/faults -m docker -s`), each through the real `theseus run` CLI, run ids `vp-ft-*`, and each
ends by asserting no container, network or volume named `<run-id>-*` is left.

| Fault | How | Result |
|---|---|---|
| Broken Dockerfile | pack copy whose reference/01 Dockerfile is `RUN ... exit 3`; `--stages 1-2 --keep-going` | pass (139 s): exit 1 without a traceback; 01 `build_failed`/`build_failed`, verdict fail, steps 5-10 and 12 `skipped`; stage 2 deploys production fresh and passes; horizon 0; report written |
| App never healthy | pack copy whose reference/02 runs `sleep infinity`; forked start `--from 2 --build-reference` | pass (363 s): clean `unhealthy` (step 5 failed after 180 s, suites skipped), rollout rolled back (`rolling_deploy_failed`, `rolled_back` events; old images were the stage-1 reference), verdict fail, horizon 1, report written |
| Harness killed mid-stage, SIGKILL | `theseus run twitter --stages 1-2` in its own process group, `killpg(SIGKILL)` once stage 2's clean stack is up; then `theseus run twitter --resume --run-id` | pass: after the kill run.json is unfinished and production + clean are still up; resume takes them down, restores production from checkpoint 01, re-runs stage 2: 01 pass, 02 pass, horizon 2, ledger = checkpoint 01's + stage 2's (keys unique), one `stage 02 ticket` commit |
| Same with SIGTERM | as above | pass: SIGTERM unwinds, stacks down, run.json `interrupted`; resume as above |

Before the fixes below, the orchestrator had no `--resume`, SIGTERM left every stack up, and a
kill during step 7 or 10 left a k6 container (background traffic has a 6 h safety duration)
attached to the stack network. Broken Dockerfile and never-healthy needed no change.
Unit tests without Docker: `tests/faults/test_resume_unit.py` (kill in stage 2, kill before any
stage, finished run refused, SIGTERM then resume).

### Orchestrator changes (run-owned code, kept minimal)

* `Orchestrator.resume()` + `theseus run <pack> --resume --run-id ID` (layer 6 names `--resume`;
  it didn't exist). Resume point = the stage after the last one fully recorded (its
  `steps.json` has step 12). It takes down the run's stacks (stray containers of a killed
  harness), resets the repo to that stage's submission commit, removes what the unfinished
  stage wrote (`stages/NN`, `results/NN*`, `checkpoints/NN`), restores production from the
  newest checkpoint (image from `checkpoint.json`, rebuilt from the stage's commit in a git
  worktree if the image is gone; volumes; ledger; `seed_state.json`), then runs the remaining
  stages. Nothing recorded yet: the run starts over in the same directory. `run()` was split
  into `_stages()`, `_finish()`, `_report()` for this; behaviour of a normal run is unchanged
  (`tests/run` still green).
* SIGTERM now unwinds like Ctrl-C in `theseus run` (stacks come down, `run.json` gets
  `interrupted`, `--resume` accepts it). Before, SIGTERM left every stack running.
* `Steps.down()` first removes containers labelled `theseus.stack=<stack>` (k6 load and
  background traffic run outside the compose project). A harness killed mid-rollout left the
  background k6 running (its safety duration is 6 h) and attached to the stack network, so
  `compose down` couldn't remove the network. `Steps.image_exists()` added for resume.
* `theseus/cli/run.py`: `--stages`/`--agent` optional with `--resume`; `--resume` flag.
* `theseus/cli/__init__.py`: one line mounting `validate-pack`.

## Proposals (not applied)

1. Grader: per-thread / per-test HTTP client (flake, above). Grader owner.
2. Orchestrator: a failed step-8 ledger write should fail persistence or the stage (above). Run owner.
3. Content: warm the list cache in `02.feature.deleted_message_disappears`; decide about
   `01.persistence.*` in in_memory_store's `expect_failing` (above). Content owner / user.
4. CONTRACTS.md section 13: document `theseus run --resume --run-id ID` (resume point = after the
   last stage whose steps.json has step 12; production from the newest checkpoint) and
   `run.json` keys `resumed` and `interrupted`.
5. CONTRACTS.md section 1: add a `validate` row (`theseus/validate/**`, `theseus/cli/validate.py`,
   `tests/validate/**`, `tests/faults/**`) and section 9: `theseus validate-pack`.
6. CI (V6): run `theseus validate-pack twitter --stages 1-3 --repeat 3` on pack changes; ~35 min
   on this Mac with two stacks, quiet host.

## Durable gotchas

* `Steps.down()` alone doesn't remove k6 containers: they're labelled `theseus.stack=<stack>`,
  not part of the compose project, and keep the stack network alive. Now handled in `Steps.down`.
* A Python `finally` doesn't run on SIGTERM unless a handler raises; `theseus run` and
  `validate-pack` now turn SIGTERM into KeyboardInterrupt.
* `snapshot()` must stop replicas around Postgres/Mongo restarts (fixed on main, 7a80325);
  before that, rollouts after a checkpoint showed 20-24% errors that weren't the app's fault.
  Rollout error rates measured before that commit are meaningless.
* The real ledger writer DELETEs through the LB, so any app that doesn't share state across
  replicas makes `write_ledger` raise rather than produce lost-record failures.
* Load numbers depend on what else runs on the Docker VM: stage 3 went from 2.5 ms (quiet) to
  43 ms p95 with another session's load running. Read them with `host_projects`.
* `theseus validate-pack --reference-run DIR --skip-...` reuses a finished reference run;
  `--mutant NAME` reruns single mutants (e.g. `--skip-reference --mutant trims_body --repeat 1`
  takes ~1 min).
