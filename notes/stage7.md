# Stage 7 — Home feed

- Adds the authenticated home feed and public Explore. The old global-list route returns 410.
  Explore uses the existing global cursor scope. Per-user lists and message writes keep their
  existing paths and cursor behavior.
- The feed queries the live follow graph within its page query, with an indexed prefix of
  messages for each eligible author. Its cursor scope includes the signed-in user's ID.
  The load uses seeded readers, including the 500-follow accounts, and sends some posts from
  the account with the largest audience.
- The persistence grader checks a follow, a feed item from before the rollout, and whether
  Explore accepts a pre-rollout global cursor. The Stage 7 tests exercise Explore paging
  directly. Broader legacy regressions retired with the old path still need equivalent
  Explore coverage.
- The four mutants omit own posts, omit followed posts, repeat the feed's first page, or
  return Explore links pointing to the retired route.
- Local PostgreSQL smoke covered rolling forward from Stage 6, authenticated feed paging,
  unfollow visibility, acceptance of a Stage 5 cursor in Explore, and 410 on the old route.
  The forked Docker reference run passed 10 feature, 235 regression, 1 retirement,
  3 security and 1,412 persistence checks. Feed p95 was 8.66 ms at 300 rps, with no request
  errors or lost acknowledged writes.
- The non-Docker repository suite passed (330 passed, 4 skipped). The Stage 7 grader
  discovered the stage and its regression and retirement tests.
- Docker pack validation repeated the 249 clean-stack tests three times with zero flakes.
  All four Stage 7 mutants failed their named tests.
- GPT-6.2 Sol's independent external-agent submission passed Stage 7 on the state left by
  its Stage 6 submission. Feed p95 was 3.34 ms at 300 rps, with no errors or lost writes.
