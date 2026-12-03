# Stage 6 — Follow and unfollow

- Adds authenticated, idempotent follow changes, public profiles with counts, and two lists
  that page by follow time and the listed user's ID. The unique edge key serializes duplicate
  inserts. Explicit inbound and outbound indexes serve enumeration and counts. Counts come
  from the graph in the same statement as the profile response.
- The seeder generates 150,000 distinct edges over 3,000 users and creates them through the
  public API. The largest account has 2,500 followers and five accounts follow 500 each.
  A retry replays the same graph with idempotent PUTs. The 300 rps mix exercises profile reads,
  follow lists, follow changes, and global message reads.
- The persistence writer records an isolated follow and a message from its target, for Stage 7
  to inspect after rollout. The full seeded graph still needs a persistence check.
- The four mutants cover missing counts, ineffective unfollow, reversed ordering, and a follow
  list that ignores the requested page size.
- Local PostgreSQL smoke covered migration from Stage 5, 50 concurrent follows of one account,
  both profile counts, and the followers list. The forked Docker reference run passed 4 feature, 292 regression, 2 security and
  1,407 persistence checks. Seeding took 386.823 s. At 300 rps, p95 was 4.46 ms with no errors.
- The non-Docker repository suite passed (330 passed, 4 skipped). An independent graph check
  verified repeatability, edge uniqueness, and both maximum degrees.
- Docker pack validation repeated the 298 clean-stack tests three times with zero flakes.
  All four Stage 6 mutants failed their named tests.
- GPT-6.2 Sol's independent external-agent submission also passed the Docker lifecycle
  from the seeded Stage 5 checkpoint. At 300 rps, p95 was 3.59 ms with no errors.
