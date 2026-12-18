# Functional, performance and overall results

A full run reports three verdicts per submission. Only the overall verdict
advances the consecutive score. For example, a service that passes every API
check but rejects all load traffic receives **functional pass, performance fail,
overall fail**. A repair must still pass the functional checks.

| Result | What counts |
| --- | --- |
| `functional_verdict` | A healthy deployment, the existing suite rules and no confirmed missing writes |
| `performance_verdict` | The ticket's latency and error limits, successful responses during each measured window, and no unresolved write checks |
| `verdict` | Both components must pass when load is measured. An evaluator error takes precedence over failure. |

A skipped load test reports `not_run`. A standalone suite or a diagnostic
run with `--no-load` can pass its requested checks without demonstrating
performance. A full trial missing required load evidence cannot pass.
Archived reports keep the verdicts they recorded. Compare only runs with
the same harness revision, workload and repair allowance. A historical
`lost_writes` count without `unverified_writes` combines both categories.

## Deployment and traffic

The candidate receives these requirements in `INFRA.md` and the rendered
ticket. A build has a 900-second timeout. Initial readiness has a 180-second
budget for the two replicas and load balancer. Each rolling replacement
has 120 seconds to become healthy while the old version can still handle
traffic. Failure to become ready triggers rollback. Health checks require
two consecutive successes.

The ticket gives the duration, included warmup, traffic mix and targets.
Steady and disruption windows are evaluated separately. Missing requests
beyond a one-second timing allowance contribute to the error rate.
If every missed threshold is within 10% of its limit, load runs once more.
The better performance measurement counts. Readback failures from **both**
attempts count. A measurement repeat does not give the agent another submission.

## Write verification

For profiles with readback enabled, the verifier waits for health, then
issues up to three reads per tracked ID through the load balancer with up
to 16 workers. Each HTTP operation has a 10-second timeout. The pauses
between attempts are 0.5 and 1 second. Sampling includes acknowledged
message creates and replies with IDs and excludes IDs targeted for deletion.

| Probe sequence | Evidence | Decision |
| --- | --- | --- |
| 200, or any retry returning 200 | Readable | No penalty |
| 404 on all three reads | Missing at verification time | Functional failure and hard stop, including with `--keep-going` |
| Repeated timeout, 503, disconnect or mixed failures | Unverified | Performance failure eligible for repair |
| Verifier could not establish health or initialize | Evaluation error | No candidate score or repair for that error |

Three 404s establish that the service consistently reported absence during
the check. They do not prove physical deletion from storage. Likewise a 200
checks readability only. Persistence and feature tests check message content
and other mutations. The load sidecar stores per-attempt counts and samples.
The result object stores `lost_writes`, `unverified_writes`, `verification_error`
and `thresholds_met`. The last field describes the measured traffic limits
alone, so it can be true when readbacks still fail.

## Feedback and controls

Repair tickets can include a deployment phase, readiness budget, recognized
startup or package failure, approved public module name, numeric traffic
measurements, and a summary of affected behaviors. Unknown dependencies
receive general guidance. Never forward raw build logs, credentials, private
test inputs, assertion text or tracebacks into the ticket.

Run the focused controls from the repository root with loopback available.

```bash
uv run --locked pytest -q tests/load/test_lostwrites_http.py tests/load/test_windows.py tests/grader/test_scoring_signals.py tests/run/test_orchestrator.py tests/run/test_comparisons.py
```

The HTTP fixture serves healthy, missing, stale, delayed, unavailable and
disconnected reads, plus rejected traffic. Synthetic windows check latency
and empty traffic independently of host speed. Lifecycle tests cover startup
failures, redaction, rollback, repair and hard stops. The comparison tests
reject inconsistent evidence. The [original audit](twitter-contract-audit.md)
documents the earlier behavior that motivated these controls.

### Twitter delivery

For Stage 18 with seeding and load enabled, a missed five-second delivery
in either feed order fails functional grading even if latency passes.
Missing or inconsistent sample evidence prevents a valid pass. The
[delivery check](twitter-contract-audit.md#stage-18-delivery-probe) precedes
timed traffic. Historical trial scores retain their original grading rules.

### Security and recovery

A security failure fails functional grading at its original stage and in
every later regression suite where it remains active. A skipped or missing
selected security test is an evaluator error. Retired tests are excluded.
These rules preserve the ordinary 95% regression threshold for other checks.

Scheduled fault exercises contribute to the performance verdict. A failed
injection or infrastructure restore yields an evaluator error. A running app
that cannot recover under traffic fails performance. See the
[reliability roadmap](twitter-reliability.md) for the evidence and deadlines.
