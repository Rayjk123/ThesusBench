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
