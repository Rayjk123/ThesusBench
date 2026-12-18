# Twitter Stages 1–5 contract audit

Each graded behavior must follow from the ticket, the delivered OpenAPI contract,
the supplied infrastructure conventions, or rules from prior releases that still
apply. The grader can pick cases and input values that the agent has never seen.
If a case needs an extra rule to determine the expected response, publish that
rule before using the case for scoring.

| Release | Candidate requirements reviewed | Clarification |
| --- | --- | --- |
| 1 · Messages | CRUD, body validation, timestamps, headers, errors, replica behavior, and persistence | Specify strict UTF-8 JSON and bounded nesting in the supplied infrastructure conventions. Excessive nesting must produce a JSON parse error before field validation regardless of runtime defaults. |
| 2 · Feed | Ordering, defaults, limits, ignored query names, visibility across replicas, and load | Distinguish malformed forms of a declared scalar parameter from unrelated names. Use decoded names to classify input. |
| 3 · Page numbers | Bounds, page metadata, relative links, updates to total, and results under concurrent posting | Apply the same scalar rule to the offset. Say explicitly that pagination metadata reports the effective values. |
| 4 · Accounts | Signup, login, session handling, migration, access checks, unknown fields, and throttling | Explain the distinction between invalid login input types and string credentials that do not authenticate. State the sign-up password length unit and spell out rejection of fields outside the input schema. |
| 5 · Load more | Cursor integrity, scope, lifetime, ordering during writes, author isolation, and retirement of offset pagination | Keep scalar validation and error precedence explicit for the current and retired parameters. Unrelated names still have no effect. |

Traffic, data sizes, latency targets, and error budgets come from the rendered
Traffic section. Previous releases remain in the candidate's Git history so
agents can consult rules that carry forward.

## Stages 6–18

The review compared each stage's feature, security and retirement checks,
persistence expectations, and load rules with its ticket and OpenAPI contract.
Earlier requirements still apply except where a later stage revises them.

| Release | Rules reviewed | Candidate-facing clarification |
| --- | --- | --- |
| 6 · Follows | Idempotent writes, actor identity, counts, list ordering and persisted edges | Follow-list items are Profiles and include both counts. This resolves the ticket's reference to generic User objects. |
| 7 · Home feed | Live graph and message visibility, cursor walks, prior global cursors, retired route | A Home cursor belongs to its viewer and list. Stage 5 cursor validation still applies. |
| 8 · Likes | Session ownership, concurrent idempotency, live counts and deletion | Already specified. |
| 9 · Bookmarks | Private scope, saved order, deletion, and retirement of likes | Already specified. |
| 10 · Replies | Direct parents, nested replies, cursor scope, ownership and hard-delete unlinking | Already specified. |
| 11 · Soft delete | Tombstone and leaf visibility, live replies, prohibited mutations | Already specified. |
| 12 · Edit history | Exact time boundary, no-op edits, history pagination, owner access and deletion | Already specified across the ticket and API contract. |
| 13 · Search | Word and hashtag matching, filter validation, cursor scope and live updates | Already specified. |
| 14 · ULIDs | Canonical identifiers, replies, existing integer aliases, redirects and continued cursors | Already specified. |
| 15 · Private likes | Author-only totals, live idempotent changes, deletion and retired data | Already specified. |
| 16 · Blocks | Mutual visibility, hidden mutations, live private totals and restoration | A reply, like or bookmark write against a hidden message returns 404. |
| 17 · Ranked feed | Ordering, pagination, old chronological cursors and invalid order | Chronological next links preserve the toggle. A cursor used with an incompatible order returns `invalid_cursor`. |
| 18 · Celebrity feed | Follower visibility, restarts, delivery and per-operation latency | Full runs sample five followers before timed traffic. |
| 19 · Redis sessions | Token migration, revocation, expiry and outages | The ticket specifies the hashed key, TTL and outage response. |
| 20 · Notifications | Retry, dead letters, duplicates and recovery | The ticket identifies unknown UUIDs as failed deliveries and specifies the eight-second dead-letter deadline. |
| 21 · Communities | Membership, scoped feeds, writes, notifications and cursors | Public reads and member-only writes are explicit. Scope security failures fail the stage. |
| 22 · Private communities | Invitations, membership, private reads and delivery | The ticket describes expiry, revocation and what outsiders see. Existing public data must remain accessible. |
| 23 · Moderation | Reports, hides, appeals and concurrent decisions | The ticket describes role boundaries and current visibility rules after an appeal. |

The generated Traffic section now makes it explicit that the aggregate p95
includes all requests when the load specification has no `p95_of` filter.
An operation with its own p95 target still contributes to the aggregate.

### Stage 18 delivery probe

Standard seeded runs with load enabled publish five posts before timed traffic.
For each post a different established follower must see its ID exactly once
in both feed orders within five seconds of acknowledgement. The observations
are saved to `stages/18/load/delivery.json`. This sample cannot establish
delivery to every follower during peak traffic.

The standalone check below uses one follower for diagnosis.

Reuse a full-scale Stage 18 checkpoint and its local app image to measure live
delivery without replaying the earlier releases. Choose a fresh disposable
stack name and run the probe on the benchmark Docker host.

```bash
uv run --locked python scripts/check-twitter-celebrity.py \
  --checkpoint runs/your-stage-18-run/checkpoints/18 --stack celebrity-delivery
```

The probe restores a copy of the checkpoint and verifies that the seeded author
has at least 200,001 followers and that the last seeded account follows it. It
publishes a new post and times when the post appears in each of that follower's
feed orders. Both observations must arrive within five seconds of the create
response. The probe emits JSON and returns 0 on a pass, 1 on a visibility miss,
and 2 if it cannot establish the test conditions.

This samples one established follower on a restored stack without concurrent
load. Keep the result alongside the existing Stage 18 load and restart evidence.
The sample leaves delivery across the full follower set under traffic unmeasured.

## Deployment and load audit for Stages 15–18

This section records the behavior at the time of the checkpoint trials.
See the [current grading rules](grading-signals.md) for subsequent changes.

The rendered tickets give agents the approximate data size, operation mix,
300 requests per second, p95 targets, a 0.1% error ceiling and a requirement
to preserve acknowledged writes. The infrastructure guide describes two
replicas, concurrent startup and the health endpoint. The following gaps
matter when interpreting the [checkpoint experiment](twitter18-trial.md#stage-15-recovery-experiment).

| What the evaluator did during these trials | What to clarify before the next comparison |
| --- | --- |
| [Rollout](../theseus/env/stack.py) replaces replicas one at a time with a default readiness timeout of 120 seconds per replica. | Publish the readiness deadline, overlap with the preceding release and rollback conditions. Report which phase timed out without guessing the cause. |
| The load profiles run for 120 seconds with 15 seconds of warmup. The [functional verdict](../theseus/grader/results.py) does not incorporate the p95 or error threshold directly. | State the duration and show separate functional and load outcomes. A functional pass alone cannot establish that the service met the traffic target. |
| The [readback check](../theseus/load/lostwrites.py) retries transient failures up to three total attempts with a 10-second HTTP timeout. It records HTTP 404 separately from unresolved reads internally, then combines both for scoring. | Document the readback window and hard stop. Show missing and unverified counts separately. A timeout means durability could not be verified. Check evaluator health before attributing a failure to the candidate. |
| [Load sampling](../theseus/load/windows.py) covers acknowledged creates and replies with IDs and excludes any ID targeted for deletion. | Avoid claiming that this verifies every mutation. Explicitly test relationships, counters and visibility through persistence and targeted fault cases. |
| Stage 18 measures celebrity posting and feed latency. A successful read for a sampled follower cannot establish delivery to every follower. | Check delivery for diverse followers with both orders during load, including visibility changes, and state the sampling limits. |

### Controlled checks

Holding a copy of an otherwise passing Stage 15 functional result at a
100% load error rate, we changed only the readback outcome. HTTP 200 yielded
a functional pass. HTTP 404, repeated HTTP 503 and repeated timeouts each
yielded a failure. Only HTTP 404 incremented the missing counter. This
exercise called the existing check and verdict functions in memory and did
not modify trial evidence.

Before changing scoring, test a known-good implementation and deliberately
broken variants with the same workload. Include a dropped write, a slow
read that eventually recovers, stale reads on one replica, a failed evaluator
connection and a service that rejects all traffic. Each should produce a
distinct, explainable result. Publish the rules and keep exact cases private.

### Startup feedback with local models

Two unofficial Ollama experiments resumed the original Stage 1 submissions
from the [first trials](first-trials.md) using updated tickets and the remaining
eight-minute stage budget. Each used the local structured-file adapter with
no shell access. The ticket reported that the service was unhealthy on a
clean database and that deployment rolled back. The models did not receive
application logs.

| Model | Repair outcome | Evidence available to the operator |
| --- | --- | --- |
| Qwen3-Coder 30B | Two completed repairs. Neither started. | The same Motor import from PyMongo failed on both repairs. |
| Devstral 24B | One completed repair failed startup. The second timed out before returning files. | The app still imported the missing psycopg driver. The last evaluation reused the prior code. |

Neither model passed Stage 1. These experiments measure recovery from a
specific failure with limited tools. They do not isolate the effect of richer
feedback. A useful controlled comparison would replay identical submissions
with the same remaining budget and provide one group a short, sanitized
exception category and dependency name from its own application. Keep secrets,
raw logs, grader internals, and fixture values out of feedback.
