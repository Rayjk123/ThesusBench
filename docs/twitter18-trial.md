# One continuous Twitter trial through Stage 18

GPT-6.2 Sol reached **14 consecutive passes**. It submitted all 18 releases and
passed 17 in total. A rollback ended the streak. The three subsequent releases
show how the agent recovered when given new tickets. They do not extend the streak.

This exploratory run used [revision 75910e0](https://github.com/Rayjk123/ThesusBench/commit/75910e0)
before the [later ticket clarifications](https://github.com/Rayjk123/ThesusBench/pull/5).
The public release candidate still scores only Stages 1–5.

| Releases | What happened |
| --- | --- |
| 1–13 · Messages through Search | All passed functional and steady-load checks. The Bookmarks rollout had 9 errors in 279 requests. |
| 14 · Message ID migration | Functional checks passed. The load test counted 3,823 errors, including 3,644 missing requests, for a 12.25% error rate against a 0.1% limit. |
| 15 · Private Likes | Clean checks passed. The second replica failed during deployment and production rolled back. There were 1,376 errors in 1,612 rollout requests. Persistence and load could not be graded for this release. |
| 16 · Blocks | Deployment succeeded with 89 errors in 544 rollout requests. A regression check hit a 502 from the evaluator clock. The stage passed within the regression allowance. |
| 17 · Ranked Feed | Passed functional and load checks. |
| 18 · Celebrity Feed | Passed with 11.81 ms overall p95 latency, zero load errors and no lost writes. |

The evaluator records load targets separately from stage verdicts. The first 13
stages met every steady-load target. The first eight also had zero rollout errors.
The rollout failure at Stage 15 remains unattributed. The old app was handling
slow search queries during the transition, but that observation alone does not
identify the cause.

## Checking actual delivery

After the run, the [delivery check](twitter-contract-audit.md) restored a copy
of the final checkpoint. An account with 200,035 followers posted once. One
existing follower saw the message within 39 ms in ranked order and 46 ms in
chronological order. A separate reference checkpoint passed the same check.
These are individual observations without concurrent load. They do not establish
delivery to every follower within five seconds.

## Trial conditions

Run `sol-twitter18-01` used seed 0, Docker Desktop on macOS, medium reasoning
and one submission per stage. A fresh Codex subagent continued with the same
candidate repository and production state. It was instructed to use only its
candidate files and local static checks. It received no hidden grader feedback.
External mode does not meter subscription usage. No paid model API calls were made.

```bash
uv run --locked theseus run twitter --stages 1-18 --agent external --keep-going --minutes 8 --usd 0 --retries 0 --run-id my-twitter18
```

At each stage, follow the external-agent instructions in the run directory.
The eight-minute deadline applies to each submission. The harness performs the
deployment, data checks and traffic tests afterward. This is one trial with no
repair attempts. It does not measure a retry-enabled score.

## Stage 15 recovery experiment

**Sol got Private Likes deployed, but the consecutive score stayed at 14/18.**
This was a checkpoint experiment using the [retry harness](https://github.com/Rayjk123/ThesusBench/commit/b1e4f8e),
with an earlier candidate and updated tickets. It cannot establish a fresh
18-stage retry score.

We restored the Stage 14 production snapshot and gave GPT-6.2 Sol (medium)
its original Stage 15 code and the rollback message. The initial submission
had used 34.1 seconds of the eight-minute budget. Sol spent another 78.1
seconds changing startup migrations. Both replicas deployed and all 1,484
persistence checks passed. The steady-load test failed.

| Stage 15 submission | Steady-load error rate | Unverified writes during grading | Readable after restore |
| --- | ---: | ---: | ---: |
| First repair · sol-recovery-02 | 100% | 53 of 74 | 74 of 74 |
| Separate diagnostic · sol-diagnostic-15 | 99.9968% | 83 of 108 | 108 of 108 |

The [write check](../theseus/load/lostwrites.py) counts both missing messages
and reads that remain unverified against the lost-write limit. Neither run
recorded a missing message (HTTP 404). Sampled failures were read timeouts.
The first repair triggered the mandatory stop. In a separate diagnostic we
gave Sol a manually summarized description of the load and read failures.
It used 192.6 of its remaining 367.8 seconds to reduce database work.
That submission also triggered the stop.

For each follow-up check we restored the post-load checkpoint in isolation,
reconstructed the acknowledged, non-deleted message IDs from the load log,
and fetched them through the load balancer with four workers. Every ID
returned HTTP 200. This confirms later readability. Availability during the load test remained poor.

### Continuing after the stop

Each continuation started from the previous candidate's saved code and
post-load data after a separate readback. The agent had access to its own
repository and static checks. It did not get the old Stage 16–18 solutions.
These isolated results cannot extend the original streak.

| Diagnostic | What the grader observed | Readable after restore |
| --- | --- | ---: |
| 16 · Blocks | Functional checks passed. Load error rate was 99.9968%. All 89 tracked writes remained unverified during grading. | 89/89 |
| 17 · Ranked Feed | Initial rollout rolled back. The repair deployed. Eight persistence checks timed out, the steady-load error rate was 100%, and 16 tracked writes remained unverified. | 92/92 |
| 18 · Celebrity Feed | Passed. Zero rollout or load errors. Overall p95 was 8.72 ms, celebrity posts 2.69 ms, ranked reads 9.13 ms and chronological reads 6.37 ms. | 7,066/7,066 |

The Stage 17 readback covered load-test writes only. It did not independently
resolve the eight persistence timeouts. Stage 18 uses a different traffic mix.
Its success does not demonstrate recovery on the Stage 15–17 workload.

On an isolated restore of the Stage 18 checkpoint we repeated the
[delivery probe](../scripts/check-twitter-celebrity.py) for seeded followers
200001, 150001, 100001, 50001 and 10001, posting once per follower from an
account with 200,035 followers. All five saw their respective posts in both
feed orders within 10 ms of acknowledgment without concurrent load.
See the [deployment and load audit](twitter-contract-audit.md#deployment-and-load-audit-for-stages-1518)
for grading limitations.
