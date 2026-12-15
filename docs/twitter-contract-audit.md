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
