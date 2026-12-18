# Twitter reliability roadmap

The product roadmap and these checks advance together. Every full stage runs its
own workload after the rolling deployment and persistence check. The ticket's
Traffic section comes from the same configuration as the grader. Earlier trial
scores keep their original workloads and grading rules. Compare results only
within the same revision, hardware class and attempt budget.

## Stretch targets

All 30 development stages opt into `stretch: v1` in their load files. The
generated ticket lists exact targets before the agent starts. Required still
means the stage passed. Advanced earns one point and Exceptional earns two
points total. Each tier requires every applicable limit in its column.

| Measurement | Advanced | Exceptional |
| --- | ---: | ---: |
| Stage p95 response time, same request scope as Required | 25% of required limit, capped at 12 ms | 10% of required limit, capped at 6 ms |
| Each separately timed operation | 25% of its limit | 10% of its limit |
| Steady error rate | 0.05% | 0% |
| Error rate during an outage | 0.5% | 0% |
| Recovery after restart | 50% of deadline | 25% of deadline |
| Dropped load generator iterations | 0 | 0 |

Limits include equality. Stage 1 uses a 15-second deadline solely for computing
the bonus. For example, Stage 23 at 354 requests per second needs a feed p95
of at most 12.5 ms for Advanced or 5 ms for Exceptional. Its corresponding
recovery limits are 7.5 and 3.75 seconds. The usual Redis outage exception
still applies.

Only a passing stage with full seed and load is eligible. The grader uses the
same selected load attempt for every metric. Missing bonus measurements leave
the stage unscored. A missed target never triggers a retry or blocks the next
stage. A successful repair can earn points once. The report sums final stage
bonuses in `stretch_points` and shows each tier in `stretch`. Archived results
without these fields remain unscored. Compare bonuses on the same stages and
hardware. These targets measure performance at the published rate and make no
claim about the maximum traffic a service could handle.

## Current development workload

Each run lasts 120 seconds, including 15 seconds of warmup. The load generator
targets a constant request rate. Dropped iterations count as errors. The steady
error budget is below 0.1%. Each stage defines latency targets for the mix or
individual operations. After traffic, the harness reads back tracked creates
and replies. A confirmed lost write fails functional grading. An unresolved
read fails performance grading.

| Stage | Requests per second | Security checks introduced or extended | Fault exercise |
| --- | ---: | --- | --- |
| 1 | 30 | Inputs and stored content | Lose one replica for 20 seconds under load |
| 2–3 | 60, 100 | List and pagination inputs | Continue restart and persistence coverage |
| 4 | 150 | Credentials, login throttling, token and owner checks | Check sessions across replicas and restarts |
| 5 | 300 | Cursor validation | Resume pagination across restart as data grows tenfold |
| 6–10 | 303–315 | Follows, feeds, likes, private bookmarks and replies | Upgrade under previous-stage traffic |
| 11–14 | 318–327 | Deleted reply redaction, edit history, search cursors and ID aliases | Verify old links and data across migrations |
| 15–17 | 330–336 | Like totals, blocks and viewer-bound feed cursors | Check prior behavior across replicas |
| 18 | 339 | Block enforcement with previously issued feed cursors | Lose a replica during celebrity traffic |
| 19 | 342 | Revoked sessions on both replicas | Stop Redis and verify the session outage contract |
| 20 | 345 | Recipient-only inboxes and blocked actors | Stop RabbitMQ during traffic and test redelivery separately |
| 21–22 | 348, 351 | Scope isolation, invitation expiry and revocation | Revoke access while notifications are queued |
| 23 | 354 | Moderator authority and independent appeals | Lose a replica during traffic and restart during appeal tests |
| 24 | 357 | Only owners see schedules, publication rechecks permissions | Lose a replica while twelve posts come due together |
| 25 | 360 | Compare active and revoked grants for private reads | Check delegated access while a replica is down and after it rejoins |
| 26 | 363 | Owner export download and non-owner denial | Repeat the outage under export, delegated and scheduling traffic |
| 27 | 366 | Check current visibility on experiment cursors | Compare matched groups through a replica outage |
| 28 | 366 | Reject experiment cursors and preserve prior walks | Repeat the Stage 27 workload after rollback |
| 29 | 369 | Enforce both approvals, bans and imported private audiences | Read original links after a merge while a replica is down |
| 30 | 372 | Require client migration evidence and enforce retired aliases | Restart after retirement and check pending work |

From Stage 5 onward, the target rises by three requests per second at each
upgrade except the matched rollback. The workload mix and data volume also
change. Stages 27 and 28 increase ranked feed traffic from 11% to 20%.
Both use the same deterministic operation schedule, viewer assignments and
outage timing. Each stage creates fresh viewers and content against live data.

### Comparing ranking and rollback

Each viewer follows one celebrity and two smaller authors. Before the load
starts, both viewers must see the same new celebrity post exactly once in
ranked and chronological feeds within five seconds of acknowledgement.
After warmup, divide the spike into three consecutive 35-second paired trials.
These are windows in one run. The second window includes the outage.
In every window each group must have nonempty feed observations and meet both
p95 budgets, 50 ms for feed reads and 200 ms for celebrity writes. The same
celebrity receives writes from both groups at equal scheduled rates.

The HTML report gives the median of the three experiment-minus-control feed
p95 differences. Positive means slower for the experiment group. Each row
includes errors and the fraction of observed first-page entries written by
the two smaller authors. That fraction is descriptive. The product decision
to roll back applies regardless of the measured difference.

## What fails a stage

**Security.** Any active security test failure fails the stage, including an
earlier rule now running in the regression suite. Ordinary regressions keep
their 95% threshold. A skipped or missing selected security test is an
evaluation error. Explicitly retired tests leave the active set. These are
targeted behavioral tests and do not establish that the application is secure.

**Fault recovery.** The harness confirms the target is running before the
fault and stopped afterwards. It restores the target even on cancellation.
After restart it checks readiness and looks for a new successful workload
response. The recovery timer includes startup and health checks. The outage
error budget runs from injection until two seconds after readiness. During
that window fewer than 1% of requests may fail. Failure to inject or restore
the target invalidates the measurement. A service that starts but cannot
serve traffic fails the recovery check.

At Stage 19, Redis is stopped for 15 seconds. During confirmed downtime,
authenticated requests must return 503 with `session_unavailable` and
anonymous reads must succeed. The strict check excludes one second at each
boundary to allow for requests in flight. Only correctly formed session
outage responses during shutdown through Redis readiness are exempt from
the error budget. A new authenticated request must succeed within 15 seconds
of restart. Normal error limits still apply to steady traffic.

Stage 1 requires recovery within the scenario. Stages 18 and 23–30 require
recovery in under 15 seconds after a restart request. At Stage 20 RabbitMQ
has a 30-second recovery budget. This measures broker readiness and the
return of successful API traffic. Separate tests check that queued actions
survive, deliveries are unique and poison messages reach the dead-letter
queue. A successful HTTP response alone cannot prove the backlog drained.

Inspect the report's **Fault recovery** table and
`stages/NN/load/attempt-1/chaos.json`. The selected attempt, observed checks
and workload mix are in `stages/NN/load/result.json`. Run calibration on an
idle host. A fault exercise is part of a stage, so it uses the same submission
and repair budget as the other checks.

## Calibration evidence

The first trial added 10 requests per second after Stage 5. With one
replica offline, Stage 18 missed its outage budget at 430 requests per
second. Later workloads also missed latency or error limits. The smaller
step above keeps the same latency, error and data integrity rules.

In local Docker checks, each of the first 23 workloads passed on a restored
reference checkpoint at the listed rate. Each fault below lasted its
configured duration. Recovery is measured from the restart request.

| Stage | Component stopped | Recovery in this check |
| --- | --- | ---: |
| 1 | App replica | 1.263 s |
| 18 | App replica | 1.148 s |
| 19 | Redis | 1.595 s |
| 20 | RabbitMQ | 6.905 s |
| 23 | App replica | 1.151 s |

At Stage 19, all 3,993 authenticated requests in the measured offline
interval received the required session error. All 454 anonymous reads
succeeded. This exercise exposed an infrastructure bug where retrying
HTTP 503 responses caused the proxy to eject healthy replicas. The proxy
now passes application 503 responses through.

These are individual calibration observations. They do not measure model
performance or qualify a full release. The [release checklist](release-readiness.md)
requires independent continuous runs on the declared hardware.

## Further fault coverage

The current outage targets a replica. Extend these drills with a dedicated
ranking worker backlog, interruption during the merge transaction, and
replica replacement at the exact legacy cutover. Keep these separate from
the existing restart and concurrent approval checks until each drill has a
reproducible failure case. See the [product rollout plan](twitter-stages-22-30.md)
and [release gates](release-readiness.md).
