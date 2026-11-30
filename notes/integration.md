# Integration (env + grader + Twitter pack on real Docker stacks)

Run on 2026-11-30, macOS, Docker Desktop 28.5.1, after merging `env`, `grader`, `content`.

```
scripts/integ_clean.sh               # stages 1-3: restricted build, theseus env up, theseus grade, down
PERSIST=1 scripts/integ_clean.sh     # also restart_all + persistence suite (needs a ledger; see below)
scripts/integ_production.sh          # one production stack: ledger on 01, restart_all, deploy 02, deploy 03
```

## Results

| Stage | Selected | Passed | Verdict |
|---|---|---|---|
| 1 | 109 | 109 | pass |
| 2 | 143 | 143 | pass |
| 3 | 171 | 171 | pass |

Selection counts match the content session's dev rig exactly.

Production stack: 60 ledger records (10 edited, 10 deleted) all match after a fresh write,
after `restart_all`, after a rolling deploy to 02 and after a rolling deploy to 03.
The `in_memory_store` mutant fails the same persistence check (50 of 60 lost after restart;
the 10 deleted records 404 either way).

## Bugs found by the first runs (fixed on main)

- Leak detector recursed on the 20,000-deep `deep_nesting` payload (RecursionError).
- That test then hit the 60 s timeout while pytest formatted its huge traceback; the
  SIGALRM landed outside the test and crashed the xdist worker, silently losing 1-3
  queued tests per stage. Timeout is now function-only; lost tests make the verdict `error`.
- `payloads.odd_unicode` contained U+0000, which stage 1 must reject.
- Reference Dockerfiles didn't declare `PIP_TRUSTED_HOST`, so a restricted build
  would refuse the plain-http proxy.
- The real pack loader rejected `mutants.yaml` (empty `expect_failing`); now `caught_by`.

## Still not covered

- The ledger writer is the pack's dev stand-in (`packs/twitter/dev/persistence_check.py`);
  the orchestrator's background traffic (R-tasks) will replace it.
- Mutant runs other than `in_memory_store` through the real grader (V1 on the real stack).
- Load and chaos (`load.yaml`), Linux hosts.
