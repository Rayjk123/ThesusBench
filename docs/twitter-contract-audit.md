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
| 18 · Celebrity feed | Follower visibility, restarts, delivery and per-operation latency | The ticket states the rules. The functional delivery check uses an ordinary account. Full-scale load measures celebrity posting and feed read latency and aggregate error rate, so that load result alone does not verify the five-second visibility promise at celebrity scale. |

The generated Traffic section now makes it explicit that the aggregate p95
includes all requests when the load specification has no `p95_of` filter.
An operation with its own p95 target still contributes to the aggregate.

### Stage 18 delivery probe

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
