# Twitter rollout roadmap for stages 22–30

**Stages 22–30 have development snapshots. Public scoring remains on Stages 1–5.** These stages build on Redis-backed sessions in Stage 19, queued notifications in Stage 20, and community-scoped data in Stage 21. Each stage begins with live data and traffic from the preceding stage. Routes, schemas, and load profiles belong in the stage contracts. The acceptance criteria below define the product behavior those contracts must cover.

See the [reliability roadmap](twitter-reliability.md) for the traffic ramp,
permission checks and failure scenarios that accompany each product change.

## Rollout rules

- Prepare compatible storage and backfill existing records while the previous release still serves traffic. Exercise reads and writes through the load balancer with old and new replicas during the transition. Switch traffic once both versions can honor the active rules. Remove compatibility paths only after the prior version has drained.
- Verify seeded records and writes accepted during rollout. Recheck existing permissions, blocks, soft deletes, cursor behavior, and job durability wherever a stage adds a new read or write path. Retire only the earlier behavior that the stage explicitly replaces.
- Use the shared clock for due times, expiry, and observation windows. Exercise retries, worker restarts, and concurrent requests where they can affect outcomes. Report feature, regression, retirement, and persistence results separately.

## Stage 22 — Private communities

Public communities remain open to reads under existing visibility rules. Private communities are visible only to active members. A private community can admit people through an invitation accepted by its intended recipient. Owners can revoke membership. Declined, expired, and revoked invitations grant zero access. Private resources return the same response as missing resources to unauthorized callers.

**Rollout and acceptance.** Backfill existing communities as public and preserve their memberships. Enable private communities once every serving read path enforces membership. Check direct links, feeds, threads, search, counts, and queued notifications for members and outsiders. After a revocation or a public-to-private change, the next read on every replica uses current permissions, including reads resumed with an existing cursor. Delivery uses current membership and visibility at send time.

## Stage 23 — Reports, moderation, and appeals

A signed-in user can report a post they can view. Community moderators can review reports and hide content in their community. The affected author can appeal a decision, and a different authorized moderator resolves the appeal. Record the action, reason, actor, timestamp, and resulting state. Expose report details to authorized reviewers and an appeal's status to the affected author.

**Rollout and acceptance.** Start with report intake and enable decisions after every read path can enforce moderation state. Verify that a hide suppresses the post throughout the product and that an accepted appeal restores it only when current deletion, block, and membership rules permit. Confirm that duplicate actions leave one effective decision, concurrent reviewers produce one consistent outcome, and a moderator in one community has authority only there.

### Checking a mixed deployment

Run `PYTHONPATH=. python packs/twitter/dev/check_mixed.py` on a configured Docker host.
It builds the three reference images and uses a temporary stack. It pauses after
each first replica upgrade to check that the new replica refuses privacy changes
and hides while the old one still serves the original post. Report intake should
already work on the new replica. After each cutover, it checks access directly on
both replicas. This developer check runs separately from candidate grading.

Run `PYTHONPATH=. python packs/twitter/dev/check_lifecycle.py` for the next
three upgrades. It starts at Stage 23, checks the scheduling and deletion
gates during replica replacement, and revokes a delegated grant with a
replica offline. Both replicas must enforce the revocation when it rejoins.
After deletion, restart both replicas and check that the post stays hidden.

Run `PYTHONPATH=. python packs/twitter/dev/check_ranking.py` on a Docker host
for the next pair. It carries live viewer cursors across the experiment and
rollback, then checks that accepted writes survive the switch.

## Stage 24 — Scheduled posts

Authors can create, reschedule, and cancel their own pending posts. Only the author can see a pending schedule. At or after the requested time, the worker publishes the post once using the author's current account and community permissions. A successful cancellation prevents publication. A cancellation that loses to publication reports the published state. A schedule that has lost permission when processed ends in a terminal state.

**Rollout and acceptance.** Deploy workers with scheduling disabled, verify recovery of pending work, then allow new schedules. Advance the clock and confirm that published posts enter normal feeds and notifications. Restart workers and replay deliveries around publication to confirm one canonical post and one effective notification per recipient. Exercise cancellation and membership revocation while work is pending.

## Stage 25 — Scoped third-party API

Introduce an explicit versioned API for third-party clients. Its user-authorized credentials carry independent permissions to read posts and create posts. Each call also requires the user's current access to the resource. Tokens are client-bound and revocable. First-party sessions continue through the existing API.

**Rollout and acceptance.** Publish the versioned contract and begin with a limited client cohort. Confirm every replica rejects missing or revoked credentials and enforces both the requested scope and client binding. Compare eligible responses across APIs, including private, blocked, deleted, and moderated content. Publish canonical ULID links. For each supported integration, record the unversioned post reads and creates it still uses, their versioned replacements, and its legacy integer ID usage for Stage 30.

## Stage 26 — Account export and deletion

An authenticated account owner can request an asynchronous export of their profile, authored posts, and account activity. Downloads are available only to that owner for a published expiry window. Exports exclude credentials, reporter identities, and other users' private content. An accepted deletion revokes sessions and third-party grants and removes account content from ordinary reads immediately. Background cleanup removes or de-identifies personal data, preserves other users' replies with existing tombstone semantics, and retains only the minimum moderation audit record required to record decisions.

**Rollout and acceptance.** Verify export contents and expiry before enabling deletion. A deletion invalidates downloads and prevents queued exports, schedules, and notifications from publishing or delivering deleted account data. Confirm immediate loss of access across replicas, eventual cleanup after retries, and preservation of third-party replies and unrelated accounts. Exercise deletion while an export or scheduled post is in flight.

## Stage 27 — Precomputed feed ranking during a traffic spike

For the experiment cohort, rank standalone posts before replies. Within each group, put authors with more than 1,000 followers ahead of other authors, then order by creation time and message ID descending. Use committed follower counts in the precomputed ranking and reflect threshold crossings within five seconds. Keep the Stage 17 ranked order available for the control cohort and for rollback. The chronological toggle keeps its existing meaning. Apply current visibility to every response, even when serving precomputed candidates.

**Rollout and acceptance.** Warm the precomputed ranking in parallel and verify its ordering before enabling a fixed cohort. Bind cursors to the viewer and ordering version, and let existing walks continue on the established order during the experiment. At the same fixed spike request rate for both cohorts, compare the two feed p95 values over three paired trials. Report the median difference and require both cohorts to meet Stage 18's 50 ms feed-read target, 200 ms celebrity-write target, and freshness guarantees. In each cohort, report the share of first-page feed entries authored by accounts with up to 1,000 followers alongside latency and errors. Expand only after correctness, durability, and load gates pass.

## Stage 28 — Restore the previous ranking

Every candidate receives the same product decision. In the scenario, the experiment reduced smaller accounts' reach. Restore the Stage 17 ranked order for everyone, including runs that passed every Stage 27 check. Standalone posts come first, followed by replies, with creation time and message ID descending within each group. The chronological toggle remains available. Preserve posts, reactions, memberships, moderation actions, schedules, and account state created during the experiment.

**Rollout and acceptance.** Switch serving to the prior ordering while retaining current live data and permissions. Preserve valid Stage 17 and chronological cursors. Expire experiment cursors with `400 invalid_cursor` so clients can restart under the restored order. Confirm every replica returns the restored ordering and the follower-count boost has stopped. Verify writes made during Stage 27, pending jobs, and every intervening access restriction after the switch. Shared performance improvements may remain if they serve the restored order correctly.

## Stage 29 — Merge communities

Require approval from both community owners. Move posts and threads to the destination while preserving their IDs and relationships. The destination becomes private if either community was private. Only active destination membership grants access to the merged private community. Imported private posts also require active source membership at cutover until the destination owner explicitly opens those posts to all destination members. A ban in either community takes precedence over membership or moderator roles. Keep destination roles and require explicit destination approval for source-only members and moderators. Source links resolve to the destination for authorized viewers while preserving normal missing-resource responses for everyone else.

**Rollout and acceptance.** Backfill references, then switch reads and writes to the destination together. Verify writes accepted during the merge, stable IDs, and correct visibility for overlapping members, single-community members, and outsiders. Pending schedules resolve to the destination and publish only with current permission there. A post scheduled in a private source also requires source membership at cutover and inherits the imported audience restriction. Prior cancellations, account deletions, and moderation decisions remain effective through queued work and retries. Confirm a retried merge leaves one copy of each record.

## Stage 30 — Retire legacy API compatibility

Move supported third-party clients to the Stage 25 API and canonical ULID identifiers. Publish the replacement mapping and announce retirement in client documentation and legacy responses. Retire the registered integrations' use of unversioned post reads and creates and Stage 14's integer message alias across reads, writes, and nested routes. Retain first-party operations using canonical identifiers.

**Rollout and acceptance.** Check each active supported integration against its replacement contract. Require successful replacement traffic for each and zero requests from those integrations to the retiring routes or integer aliases across two consecutive 24-hour observation windows. Advance the shared clock to test the gate. After cutover, retired surfaces return `410 gone` with migration guidance and no resource-specific data. Confirm canonical access to existing resources, scoped permissions, and normal processing of jobs created before retirement.

## Releasing stages to the benchmark

1. Complete Stages 19–21 first. Publish each new ticket, its API contract, rollout constraints, and observable failure rules before evaluating candidates.
2. Introduce Stages 22–26 in order. Keep the same candidate, live data, and outstanding work across upgrades. Include checks for interactions with earlier releases in every new stage.
3. Validate Stages 27 and 28 together on the same traffic trace and cohort assignments. Score each stage separately. A successful Stage 27 still receives the rollback ticket.
4. Validate Stages 29 and 30 against the accumulated histories. Before counting a stage, repeat the reference rollout, demonstrate that deliberately broken implementations fail, and review false failures on a second host.
5. Publish the pack revision, stage range, and retry policy alongside scores. Keep older runs under their original denominators.
