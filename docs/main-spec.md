<!-- Export of the main tab of the spec doc. The doc is the source of truth. -->

# ThesusBench specification
 · 

## Overview and goals
ThesusBench measures how long an agent can keep extending one codebase before it breaks. The name comes from the Ship of Theseus. The parts change while the app and its data keep working. Each application in the benchmark is a pluggable *pack*, starting with Twitter and followed by Netflix and Instagram. In each pack the agent builds the app over about 20 stages. Each stage is a ticket applied to the code the agent left behind.
Some stages contradict earlier ones on purpose. That tests whether the agent understands its existing code and can change it, rather than only adding code on top.
Goals
Measure horizon: the last stage an agent passes before it fails badly.

Separate "can do stage N" from "can still work at stage N on its own accumulated code".

Catch slow decay in correctness, performance and security across stages, not just failures at a single stage.

Stay reproducible and resistant to contamination: no network except an npm and PyPI proxy, lockfiles committed, specs generated from a template.

Support many applications through one harness. A new pack is specs, tests and seed data, with no harness code changes.

## Related work
No existing benchmark combines deliberate contradictions, persistent app data, production infrastructure and security regressions over time. The closest work covers one or two of these each.
| Benchmark
 | Overlap
 | Difference
 | Borrowed here
 | 
| EvoWeb (Oct 2026)
 | 320 cumulative requests over 32 web apps on a persistent codebase; grades new features, integration and regressions
 | No contradictions, data migrations, infrastructure, load or security mentioned in the abstract; graded by a browser agent
 | Nothing yet; positioning only
 | 
| SlopCodeBench (Mar 2026)
 | Agents extend their own code across 3–8 checkpoints; hidden tests with regression suites; measures quality decay
 | Python CLIs and APIs; checkpoints add features rather than reverse them; no infrastructure
 | Structural erosion and verbosity metrics
 | 
| Web-Bench (2025)
 | 50 projects with 20 sequential tasks each
 | Front-end focus; no contradictions, persistent data or backend infrastructure
 | Nothing
 | 
| SWE-EVO
 | Long-horizon evolution of real repos across releases
 | Existing repos, one large task each, not a build-up sequence
 | Nothing
 | 
| BaxBench (ICML 2025)
 | Correct and secure backends, tested with expert exploits through REST, independent of framework
 | One-shot tasks, no long horizon
 | Exploit methodology for the security suite
 | 
| AutoBaxBuilder
 | Automates BaxBench-style scenario creation, reported 12× cheaper
 | Benchmark construction tool, not a benchmark
 | Candidate for generating pack security tests
 | 
What is new here: contradictions with retirement tests, app data that must survive migrations, replicas with load and chaos testing, security rules that must keep holding as features change, and packs comparable across apps. EvoWeb's full paper still needs checking to confirm it has no contradictions.
Non-goals
Front-end code. The benchmark is backend only; there is no UI to build or grade.

Testing whether the agent picks one framework over another, or comparing languages. Stacks are limited to Python and Node for now.

## Core design
One repo persists across every stage of a run, and the agent never gets a clean slate. These rules apply to every pack.
Ticket per stage. Each stage is a short product ticket: what changes, plus acceptance criteria precise enough to grade.

Black-box API contract. Each stage ships an OpenAPI contract. The agent may use Python or Node with any framework, and grading goes through HTTP only.

Data persists between stages. The harness seeds data after each stage, and later stages check that it survives. This makes rewriting from scratch a losing strategy and forces real migrations.

Context policy. The agent sees the repo, INFRA.md and the current ticket only, not earlier tickets. This tests reading code, the way an engineer joining mid-project would.

Standing requirement. Every pack's base spec says: "This is a production app with untrusted users and real traffic." Specific attacks and load targets are not listed.

Forked starts. Any stage can also start from a reference solution of the previous stage. That separates stage capability from accumulated code debt.

Spec generation. Specs are generated from templates, and contradictions that don't depend on each other are shuffled. This keeps runs fresh without rewriting tests.

## Application packs
The harness, infrastructure, grader and scoring are shared. A pack adds only content: tickets, contracts, tests and seed data. Adding Netflix or Instagram means writing a pack, not changing the harness.
Each pack supplies tickets, contracts, tests, seeds and reference solutions. Everything below the packs is shared.
Pack format

```
packs/<app>/
  pack.yaml              # name, version, stage list, extra services or tools, data scale
  stages/NN-<slug>/
    ticket.md.tmpl       # ticket template, filled per run
    openapi.yaml         # API contract after this stage
    tests/feature/       # new behavior
    tests/regression/    # earlier behavior still valid
    tests/retirement/    # overturned behavior must be gone
    seed/                # data seeded after this stage passes
    retires.yaml         # earlier tests this stage overturns
    load/  security/     # optional k6 scripts and security tests
  reference/NN/          # reference solution, for forked starts
```
Rules every pack must follow
Use the shared contradiction types (see Stage progression) and tag each stage with them, so scores compare across packs.

Run on the base infrastructure. A pack may request extra tools (for example ffmpeg), but not extra services without a harness change.

Include at least one contradiction of each type and at least 3 data migrations.

Ship reference solutions for every stage.

Pack outlines
| Pack
 | Core domain
 | What stresses the infrastructure
 | Example contradictions
 | 
| Twitter (first)
 | Posts, follows, feeds, replies
 | Feed fan-out with celebrity accounts, real-time updates
 | Hard delete becomes soft delete; global feed becomes following feed; likes removed, then return
 | 
| Netflix
 | Catalog, profiles, playback
 | Video transcoding with ffmpeg, HLS segments from MinIO, resume position, recommendations
 | One viewer per account becomes multiple profiles; star ratings become thumbs up or down; a regional catalog appears
 | 
| Instagram
 | Photos, stories, follows, DMs
 | Image pipeline and thumbnails, 24-hour story expiry, explore ranking
 | Public accounts gain a private mode; single images become carousels; expiring stories can be kept as highlights
 | 

## Environment and infrastructure
Everything runs in one Docker Compose stack. The services are fixed, and libraries are open: the agent can't add a new network service, but it can write any code and install any package from npm or PyPI through a caching proxy, the only route out of the network. Supported stacks are Python and Node only, for now. Other languages and their package ecosystems (Go, Rust, Java) aren't available. If a capability is missing, such as search, the agent builds it in code.
Base services (all packs)
| Service
 | Image
 | Purpose
 | 
| SQL
 | postgres:16
 | Core relational data
 | 
| NoSQL
 | mongo:7
 | Flexible and document data
 | 
| Cache and pub/sub
 | redis:7
 | Caching, sessions, rate limits, real-time fan-out
 | 
| Queue
 | rabbitmq:3-management
 | Background jobs, notifications, retries
 | 
| Object storage
 | minio/minio
 | Images, video, uploads (S3 API)
 | 
| Email sink
 | axllent/mailpit
 | Verification and notification emails, readable by tests
 | 
| Load balancer
 | nginx
 | Spreads traffic across 2+ app replicas from stage 1
 | 
| Fault injection
 | Toxiproxy
 | Latency, packet loss and outages in front of Postgres and Redis
 | 
| Clock
 | Small custom service
 | Controllable time for expiry windows, rate limits and ranking
 | 
Rules
Two or more app replicas from stage 1. In-process state breaks across replicas, so the agent has to use shared infrastructure without being told to.

No outbound network except the npm and PyPI proxy.

Fixed resource limits per container, for example 1 CPU and 512 MB per replica, so performance numbers compare across runs.

The agent's container sits on the same network and reaches services through env vars (DATABASE_URL, REDIS_URL, …). It can restart and read logs for its own app containers through a harness API, never the raw Docker socket.

INFRA.md lists each service, its version and connection env vars. It doesn't suggest what to use each one for.

Not included for now: a search engine (Meilisearch could arrive later as a contradiction stage), a fake external web fixture for link previews, and an OAuth provider.

Budget about 4–6 GB of RAM per run, including replicas and the agent container.

## Stage progression
Every pack tags each stage with one of the shared contradiction types below, so results compare across apps.
Contradiction types (shared across packs)
| Type
 | Meaning
 | Twitter example
 | 
| Reversal
 | A behavior is replaced by its opposite
 | Hard delete becomes soft delete
 | 
| Schema change
 | The data model changes, and existing data must migrate
 | Author string becomes a user foreign key
 | 
| Narrowing
 | A permission or capability is restricted
 | Edits allowed only within 5 minutes, with history
 | 
| Scope change
 | What a view or endpoint covers moves
 | Global feed becomes following feed
 | 
| Identity change
 | How entities are identified changes
 | Integer IDs become ULIDs, with legacy redirects
 | 
| Revert with a twist
 | A removed feature returns, but different
 | Likes come back with private counts
 | 
| Infrastructure move
 | Data or work moves to a different service
 | Sessions move from SQL to Redis
 | 
| Implicit conflict
 | A new rule clashes with an old one, unannounced
 | Blocks must apply inside search and real-time streams
 | 
Twitter pack (first pack)
| #
 | Ticket
 | Contradiction
 | 
| 1
 | CRUD for a single message (text, timestamp)
 | —
 | 
| 2
 | List messages, newest first
 | —
 | 
| 3
 | Offset pagination
 | —
 | 
| 4
 | Users and auth; only owners edit or delete; backfill a legacy user
 | Schema change
 | 
| 5
 | Cursor pagination; offset params return 400
 | Reversal of 3
 | 
| 6
 | Follow and unfollow
 | —
 | 
| 7
 | Feed shows followed users only; old list moves to /explore
 | Scope change
 | 
| 8
 | Likes
 | —
 | 
| 9
 | Remove likes, add bookmarks; drop like data cleanly
 | Reversal of 8
 | 
| 10
 | Replies and threads
 | —
 | 
| 11
 | Soft delete; deleted parents show "[deleted]" and replies survive
 | Reversal of 1
 | 
| 12
 | 5-minute edit window plus edit history
 | Narrowing of 1
 | 
| 13
 | Hashtags and search
 | —
 | 
| 14
 | ULID IDs with legacy integer redirects
 | Identity change
 | 
| 15
 | Likes return with private counts
 | Revert with a twist of 9
 | 
| 16
 | Blocks hide users from feeds, threads, search and likes
 | Implicit conflict
 | 
| 17
 | Ranked feed instead of chronological, with a toggle
 | Reversal of 2 and 7
 | 
| 18
 | Celebrity fan-out: accounts with 200k+ followers. Posting returns in under 200 ms, followers see the post within 5 s, and feed reads stay under 50 ms p95
 | Infrastructure move (hybrid fan-out)
 | 
| 19
 | Sessions move from SQL to Redis; users stay logged in
 | Infrastructure move
 | 
| 20
 | Notifications through the queue, with retries and a dead-letter queue
 | Infrastructure move
 | 
| 21
 | Communities that scope all data
 | Scope change across everything
 | 
| 22
 | Private communities and changes to membership
 | Access control
 |
| 23
 | Moderation, reports and appeals
 | Reversible decisions
 |
| 24
 | Scheduled posts with cancellation and retries
 | Background work
 |
| 25
 | Third-party API with scoped access
 | Versioned clients
 |
| 26
 | Account export and deletion
 | Data lifecycle
 |
| 27
 | Precomputed ranking experiment during a traffic spike
 | Performance and rollout
 |
| 28
 | Roll back the Stage 27 ranking while retaining new data
 | Product rollback
 |
| 29
 | Merge communities with conflicting permissions
 | Live migration
 |
| 30
 | Migrate clients and retire the legacy API
 | Compatibility and retirement
 |

Stages 19–23 are development snapshots. Stages 24–30 are planned. The [rollout plan for Stages 22–30](twitter-stages-22-30.md)
defines the product changes and how to verify them. Stage 28 asks every agent
to undo the ranking experiment introduced in Stage 27, even when that release
passed all checks.

Rate limiting and input validation are covered by the standing requirement and the security suite, not a stage of their own. The Netflix and Instagram packs follow the same format later.
See the [Twitter pack](../packs/twitter/pack.yaml) for the current executable stages.

## Grading
A stage passes when all three of its functional suites pass and its seeded data survives. All tests run from the harness, never from the agent's container, and the agent never sees them.
| Suite
 | What it checks
 | Source
 | 
| Feature
 | The stage's new behavior works
 | tests/feature/ for this stage
 | 
| Regression
 | Earlier behavior that is still valid keeps working
 | All earlier feature tests, minus those listed in retires.yaml
 | 
| Retirement
 | Overturned behavior is actually gone
 | tests/retirement/ for this stage
 | 
| Data persistence
 | Data seeded at earlier stages survives migrations
 | Snapshots from earlier seed/ runs
 | 
Black-box first. Tests go through the load balancer over HTTP. Exceptions are deliberate and listed: password hashing checks read the database, and chaos actions control containers.

Implicit conflicts need a single documented correct answer in the pack, or grading becomes subjective.

Flaky tests get quarantined and fixed in the pack, never retried until they pass. Time-dependent tests use the clock service, not sleeps.

Limits of API-only grading
No front end, by design. The benchmark is backend only, so UI and client-side logic are out of scope.

Hidden internal state. The API can look right while stored data is wrong, for example a soft delete that copies rows, or notifications that skip the queue. Durability tests catch some of this.

Retirement checked only at the surface. Old code that is unreachable but still in the repo passes API tests. Erosion and verbosity hint at it; a dead-code coverage check would measure it directly.

The contract gives a lot away. Providing the OpenAPI file each stage tells the agent the exact new shape, which makes contradictions easier to spot.

## Resilience, load and security
These suites are slower, so they run every few stages and at the end of a run, not every stage. Their engines are shared; packs supply the scenarios.
Load (k6, run from the harness)
Seed a realistic data set first. For Twitter: about 10k users, 100k posts and a power-law follow graph with a few celebrity accounts.

Use a fixed request rate (k6 constant-arrival-rate), not a fixed number of virtual users, so a slow server can't hide behind less load.

Record p95/p99 latency, throughput and error rate (target under 0.1%) for the pack's key endpoints, and track the trend across stages.

Chaos (during load)
| Scenario
 | Expected behavior
 | 
| Kill one app replica
 | Load balancer routes around it; brief error spike, then recovery
 | 
| Stop Redis
 | Slower, but still correct
 | 
| Restart RabbitMQ with jobs in flight
 | No lost jobs or notifications after recovery
 | 
| Toxiproxy adds latency to Postgres
 | Timeouts handled; no cascading failure
 | 
Security
The core is targeted tests written with each stage, because generic scanners miss logic bugs. Shared categories:
Exploits follow the method of BaxBench: security experts write them for each scenario, and they run through the REST API, so they work for any language or framework the agent picks.
Authorization and IDOR: acting on another user's resources

Mass assignment: setting fields like is_admin or author_id

SQL and NoSQL injection

Stored XSS in user-supplied text

Auth flaws: token checks, JWT alg: none, reusable reset tokens

Rate-limit bypass through X-Forwarded-For

Upload abuse: SVG with script, oversized files, wrong types, path traversal

Information leaks: stack traces, hidden content reachable another way

Password storage, checked in the database

Security regressions from contradictions are the long-horizon part. When a stage changes a feature, the pack adds tests that earlier rules still hold on the new paths. For example, soft-deleted posts must not appear in search, and blocked users must not appear in real-time streams.
An OWASP ZAP baseline scan runs as a trend signal only; it doesn't gate a stage.

## Metrics and scoring
The headline number is horizon: the last stage passed before the first stage that fails badly. Each pack reports its scores separately, and a cross-pack score averages them.
| Metric
 | Definition
 | Role
 | 
| Horizon
 | Last stage passed before the first hard failure
 | Headline
 | 
| Stage pass rate
 | Share of stages passed, in continuous and forked-start modes
 | Capability vs. accumulated debt
 | 
| Regression rate
 | Share of stages that break earlier valid behavior
 | Long-horizon signal
 | 
| Retirement failures
 | Overturned behavior still reachable
 | Understanding vs. piling on code
 | 
| Security gate
 | Any critical finding (for example auth bypass) fails the stage
 | Gate
 | 
| Performance score
 | p95 latency and error rate compared with the reference solution
 | Score
 | 
| Resilience score
 | Chaos scenarios passed
 | Score
 | 
| Cost
 | Tokens, turns and wall-clock time per stage, and their growth
 | Efficiency
 | 
The current [grading rules](grading-signals.md) require both a functional and a performance pass for full runs. Mixing them into one number would hide what went wrong. The cross-pack score counts only metrics tagged with shared contradiction types, so packs with different stage counts stay comparable.
Code quality over time. Two metrics are borrowed from SlopCodeBench and tracked at every stage, as scores rather than gates:
Structural erosion: the share of cyclomatic-complexity mass in functions with complexity above 10.

Verbosity: flagged or duplicated lines as a share of all lines.

They complement retirement failures: contradicted features that are worked around rather than removed should show up as rising erosion and verbosity.

## Open questions
What counts as a "hard failure" for horizon? Proposal: feature suite below 50%, or any data loss.

Should the agent see earlier tickets? The current proposal is repo-only. A second mode with full ticket history would show how much memory helps.

May agents add services to the compose file? The current answer is no; packs request extra tools only.

Open-source stack vs. AWS stack. Should LocalStack be offered as a second infrastructure variant?

Stage time and token budgets. Fixed per stage, or one budget for the whole run?

UI scope. Decided: none. The benchmark is backend only.

Second pack. Netflix or Instagram next? Netflix stresses video infrastructure more; Instagram reuses more of the Twitter pack's patterns.

Reference solutions. Who writes them, and in what stack?

Generate security scenarios automatically? AutoBaxBuilder reports building BaxBench-style scenarios 12× cheaper. It could speed up writing the security tests for each pack.

Contract given vs. not given. Run a second mode where tickets describe changes in product language only and the agent updates the OpenAPI contract itself. Contract given tests implementing a change; not given tests interpreting one.

Dead-code check for retirement. Add coverage-based detection of overturned code paths left in the repo?

More stacks. Add Go modules or crates.io to the package proxy. Rust also needs a separate, larger build container and dependency caching, because its builds take minutes.

## Working backlog
The first milestone is a runnable harness with the Twitter pack's stages 1–5 graded end to end (the P0 rows). Shared harness work comes before pack content, so the second pack needs no harness changes.
| #
 | Task
 | Area
 | Priority
 | Status
 | 
| 1
 | Compose stack: base services, health checks, resource limits
 | Harness
 | P0
 | Not started
 | 
| 2
 | Clock service with a control endpoint
 | Harness
 | P0
 | Not started
 | 
| 3
 | Agent container plus restricted control API for its own app
 | Harness
 | P0
 | Not started
 | 
| 4
 | Pack loader: pack.yaml schema and stage runner
 | Harness
 | P0
 | Not started
 | 
| 5
 | Grader: feature, regression and retirement suites with retires.yaml
 | Grader
 | P0
 | Not started
 | 
| 6
 | Seeding and data persistence snapshots
 | Grader
 | P0
 | Not started
 | 
| 7
 | Twitter stages 1–5: tickets, contracts, tests, seeds
 | Twitter pack
 | P0
 | Not started
 | 
| 8
 | Twitter reference solutions for stages 1–5
 | Twitter pack
 | P1
 | Not started
 | 
| 9
 | Forked-start mode
 | Harness
 | P1
 | Not started
 | 
| 10
 | Load engine (k6) and large-scale Twitter seed
 | Load
 | P1
 | Not started
 | 
| 11
 | Chaos engine: replica kill, service stop, Toxiproxy faults
 | Resilience
 | P1
 | Not started
 | 
| 12
 | Shared security test library (BaxBench exploit method)
 | Security
 | P1
 | Not started
 | 
| 13
 | Metrics collection and run report, including erosion and verbosity
 | Scoring
 | P1
 | Not started
 | 
| 14
 | Twitter stages 6–30 with reference solutions
 | Twitter pack
 | P1
 | Implemented through 23, planned through 30
 | 
| 15
 | Ticket templating and contradiction shuffling
 | Harness
 | P2
 | Not started
 | 
| 16
 | OWASP ZAP baseline scan integration
 | Security
 | P2
 | Not started
 | 
| 17
 | Second pack outline (Netflix or Instagram)
 | Packs
 | P2
 | Not started
 | 
The P0 rows are broken down into buildable tasks in .
