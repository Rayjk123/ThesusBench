> Historical design notes. For current load targets and scoring, see the [reliability roadmap](twitter-reliability.md) and the generated tickets.

# Twitter pack: stages 4–7 in detail

Same layout as the stages 1–3 tab: for each stage a ticket, contract, rules, hidden tests and load. Everything in that tab's conventions still applies. What the agent sees: the ticket (each stage's Rules go into it as "Notes from the team"), openapi.yaml, and a Traffic section the harness generates from the stage's load and seed files. It never sees the hidden tests.

These four stages add accounts and the first social features, and overturn two stage 1–3 decisions:

- **Stage 4** gives every message an author (schema change of 1), with a backfill that must hold while the old version is still serving traffic.
- **Stage 5** replaces offset paging with cursors (reversal of 3).
- **Stage 6** adds the follow graph. No contradiction; it plants what stages 7, 16 and 18 build on.
- **Stage 7** moves the global list to /explore and adds a home feed (scope change of 2).

## Conventions added in these stages

| Topic | Rule |
| --- | --- |
| Auth | From stage 4. `Authorization: Bearer <token>`, where the token comes from `POST /sessions`. Tokens in a query string or cookie are ignored. Public endpoints ignore the header entirely. |
| New error codes | `unauthenticated` 401: missing, malformed, expired or revoked token. `invalid_credentials` 401: failed login. `forbidden` 403: signed in but not allowed. `username_taken` 409. `rate_limited` 429, with a `Retry-After` header in seconds. From stage 5: `invalid_cursor` 400 and `offset_not_supported` 400. From stage 7: `gone` 410. |
| Order of checks | Auth first, then the resource, then the body: no token gives 401 even for an ID that doesn't exist; a valid token on a missing message gives 404; someone else's message gives 403. |
| Paging | From stage 5, every list endpoint uses the same cursor envelope and rules. |
| Usernames | `^[a-z0-9_]{3,20}$`, lowercase only. Anything else is 400 `validation_failed` with `details[0].field = username`. |

## Stage 4: Users and auth

### Ticket

People want to know who wrote what. Add accounts: sign up with a username and password, log in and log out. Posting needs an account, and only a message's author can edit or delete it. Reading stays public. Messages posted before accounts existed belong to a user called `legacy`.

### Contract

| Method and path | Auth | Success | Errors |
| --- | --- | --- | --- |
| POST /users | — | 201 User | 400, 409 `username_taken` |
| POST /sessions | — | 201 Session | 400, 401 `invalid_credentials`, 429 |
| DELETE /sessions/current | required | 204 | 401 |
| GET /users/me | required | 200 User | 401 |
| GET /users/{username} | — | 200 User | 404 |
| POST /messages | required (new) | 201 Message | 401, plus stage 1's |
| PATCH /messages/{id} | author only (new) | 200 Message | 401, 403, 404, plus stage 1's |
| DELETE /messages/{id} | author only (new) | 204 | 401, 403, 404 |

```
POST /users     {"username": "alice", "password": "correct horse"}
User            {"id": 17, "username": "alice", "created_at": "2026-01-05T09:30:00.000Z"}
POST /sessions  {"username": "alice", "password": "correct horse"}
Session         {"token": "…", "expires_at": "2026-02-04T09:30:00.000Z", "user": User}
Message         stage 1's fields plus "author": {"id": 17, "username": "alice"}
```

### Rules

**Usernames** follow the convention above and are unique. `legacy` is reserved and returns 409. Twenty concurrent sign-ups for one name give exactly one 201; the rest get 409.

**Passwords** are 8–128 characters. They're stored only as a slow, salted hash (bcrypt, scrypt or Argon2), and never returned, logged or stored in plain text.

**Login failures look the same.** An unknown username and a wrong password both return 401 `invalid_credentials` with the same body.

**Login throttling.** After 5 failed logins for one username within 15 minutes of clock-service time, further logins for that username return 429 `rate_limited` with `Retry-After`, even with the right password, until the window has passed. The count is shared across replicas.

**Tokens** are opaque, with at least 128 bits of randomness, and last 30 days of clock time (`expires_at`). An expired token gets 401.

**Logout is immediate everywhere.** After `DELETE /sessions/current`, the next request with that token gets 401 on every replica. The user's other tokens keep working. A stateless token with no revocation check can't meet this, which plants stage 19's move of sessions to Redis.

**Sessions are durable.** Tokens keep working across replica restarts and deploys.

**Backfill.** A migration creates the `legacy` user, which has no password and can't log in, and gives it every existing message. The migration runs while stage 3's version is still serving traffic, so old replicas keep accepting anonymous posts during the rollout. When the rollout finishes, every message has an author, including those.

**No mass assignment.** `author` in a POST or PATCH body, or `id` in POST /users, is 400 `unknown_field`. A PATCH can't change a message's author.

### Hidden tests

| Suite | Checks |
| --- | --- |
| Feature | Sign up, log in, `GET /users/me`, log out. New messages carry their author. Only the author can edit or delete (403 for others, and nothing changes). Username and password limits. Twenty concurrent sign-ups for one name. `legacy` can't log in. After logout, ten requests with the token all get 401. A token survives `POST /restart`. With the clock advanced 30 days plus 1 second, the token gets 401. |
| Regression | Stages 1–3, sent with a token by default. |
| Retirement | An anonymous `POST /messages` gets 401: it retires stage 1's anonymous create. |
| Persistence | Stage 3's snapshot is intact and every message in it has `author.username = "legacy"`, including messages posted anonymously during the rollout. Users and tokens created in stage 4 survive into stage 5. |
| Security | The grader searches every Postgres table and Mongo collection, and the app logs, for a unique test password in plain text, and finds none. Login failures are identical for unknown and known users. Throttling works. Forged tokens are rejected: random, empty, `Bearer` alone, `null`, a JWT with `alg: none`. A token in `?token=` is ignored. Editing or deleting someone else's message is refused (IDOR). `{"username": {"$ne": null}}` is 400, not a login. |

### Load

Still launch size: 10,000 messages plus 1,000 users, with authors on a Zipf curve so a few users post a lot. Run 30 requests per second for 2 minutes: 70% anonymous list reads, 20% posts using a pool of 200 tokens, 5% edits of your own messages, and 5% logins. The target is p95 under 100 ms for everything except logins, and under 500 ms for logins, which pay for the slow hash by design.

## Stage 5: Cursor paging

### Ticket

With lots of people posting, paging by number skips and repeats messages while you scroll. Switch the list to "load more" paging that never repeats or skips anything. We're dropping page numbers and the total count. Also add a list of each user's own messages.

### Contract

| Method and path | Query | Success | Errors |
| --- | --- | --- | --- |
| GET /messages | `limit`: 1–100, default 50. `cursor`: opaque. | 200, cursor envelope | 400 `validation_failed`, `invalid_cursor`, `offset_not_supported` |
| GET /users/{username}/messages (new) | same | 200, cursor envelope | 400, 404 |

```
{
  "items": [ Message, ... ],
  "next_cursor": "eyJ0Ijo…" | null,
  "links": { "next": "/messages?limit=20&cursor=eyJ0Ijo…" | null }
}
```

### Rules

**Order** is stage 2's: newest `created_at` first, with ties broken by `id` descending.

**No repeats, no skips.** A walk that starts at the first page and follows cursors returns every message that existed when it started and wasn't deleted, exactly once and in order, whatever is created or deleted in the meantime. Messages created during the walk are newer than the cursor, so they don't appear on later pages.

**A cursor encodes a position, not an item.** If the message a cursor points after is deleted, the walk carries on correctly.

**Cursors work anywhere, for at least 24 hours.** Any replica accepts any cursor, and cursors survive restarts and deploys. Encoding the position in the cursor needs no server state; a cursor kept on the server has to be shared and durable.

**Cursor format.** A cursor is a URL-safe string of at most 512 characters. Clients must not parse it, and the grader doesn't. A tampered, truncated or foreign cursor gets 400 `invalid_cursor`, never a 500. Changing `limit` mid-walk is allowed.

**Offsets are gone.** Any `offset` parameter, valid or not, gets 400 `offset_not_supported`. `page` and `page.total` are removed. `links.next` stays, so clients that follow it keep working.

**Backward compatible first page.** A request with no cursor returns the same items as stage 2.

### Hidden tests

| Suite | Checks |
| --- | --- |
| Feature | Walk 237 messages with `limit=20`: 12 pages, the last with 17 items, each message once. Drift: fetch page 1, create a message, fetch page 2: no duplicates. Delete the last item of page 1, then fetch page 2: correct. Ties: 50 messages with the same `created_at` (clock frozen) are each returned exactly once. Alternate pages between replicas. Mixed limits. Per-user lists contain only that user's messages. Invalid cursors. |
| Regression | Stages 1–4. Stage 3's walk by following `links.next` still works. |
| Retirement | Any `offset` gets 400 `offset_not_supported`. There's no `page.total`. Stage 3's drift test ("page 2 repeats one item") is reversed. |
| Persistence | The snapshot is complete when walked with cursors. A cursor taken before the stage 6 rollout continues correctly after it. |
| Security | A 10 KB cursor, base64 of `1 OR 1=1`, a cursor containing Mongo operators, and a cursor from another endpoint all get 400, never 500 or a slow query. |

### Load

The first growth jump: data and traffic grow 10x, to 100,000 messages and 300 requests per second for 2 minutes, with walks reaching page 200. The ticket's Traffic section says so. The target is p95 under 50 ms at every depth, which needs a keyset query on an index over (`created_at`, `id`).

Deep global pages and per-user lists each have a separate 50 ms p95 check. Per-user traffic includes authors with thousands of messages and authors with only a handful.

## Stage 6: Follow and unfollow

### Ticket

Let people follow each other. Show how many followers each user has and how many accounts they follow, and list who they are.

### Contract

| Method and path | Auth | Success | Errors |
| --- | --- | --- | --- |
| PUT /users/{username}/follow | required | 204 | 400, 401, 404 |
| DELETE /users/{username}/follow | required | 204 | 401, 404 |
| GET /users/{username} | — | 200 User with counts | 404 |
| GET /users/me | required | 200 User with counts | 401 |
| GET /users/{username}/followers | — | 200, cursor envelope of Users | 400, 404 |
| GET /users/{username}/following | — | 200, cursor envelope of Users | 400, 404 |

```
User  {"id": 17, "username": "alice", "created_at": "…", "followers_count": 12, "following_count": 3}
```

### Rules

**Idempotent.** Following an account you already follow, or unfollowing one you don't, returns 204 and changes nothing. Following yourself is 400 `validation_failed` with `details[0].field = username`.

**Concurrency.** Fifty concurrent follows of the same pair create one edge, and the counts go up by exactly one.

**Counts** may lag by up to 1 second, as stage 3's total could, so a cached count is fine.

**Lists** are ordered by most recent follow first, ties broken by user `id` descending, and page with stage 5's cursor rules. Unfollowing and following again moves the account to the top.

**`legacy`** can be followed like any other user.

### Hidden tests

| Suite | Checks |
| --- | --- |
| Feature | Follow and unfollow, idempotency, following yourself, unknown users, auth required. Fifty concurrent follows. Counts within 1 second. Both lists, their order and paging. Refollow moves to the top. |
| Regression | Stages 1–5. |
| Persistence | The seeded follow graph is intact: every edge and every count. |
| Security | There's no way to follow on someone else's behalf (extra body fields are 400 `unknown_field`). Path tricks such as `/users/..%2fadmin/follow` and `/users/%24ne/follow` get 404. Unauthenticated writes get 401. |

### Load

Seed 3,000 users and about 150,000 follows on a power-law curve; the biggest account has 2,500 followers. Run 300 requests per second for 2 minutes: 60% profile and list reads, 30% follows and unfollows, and 10% message list reads. The target is p95 under 100 ms.

## Stage 7: Home feed

### Ticket

The global list is getting noisy. Give everyone a home feed with messages from the people they follow, and move the everything list to Explore.

### Contract

| Method and path | Auth | Success | Errors |
| --- | --- | --- | --- |
| GET /feed (new) | required | 200, cursor envelope of Messages | 400, 401 |
| GET /explore (new) | — | 200, exactly what stage 5's GET /messages returned | 400 |
| GET /messages | — | 410 `gone`; the message names /explore | — |

`GET /messages/{id}`, `POST`, `PATCH`, `DELETE /messages/{id}` and `GET /users/{username}/messages` don't change.

### Rules

**The feed** is messages from accounts the caller follows, plus the caller's own, in stage 5's order and with its cursor rules.

**Changes show on the next request, on any replica.** After a follow, the followed account's existing messages are in the feed. After an unfollow, they're gone. A new message from a followed account, an edit or a delete shows on the followers' next feed request. Stage 18 relaxes this to 5 seconds for very large accounts.

**Mid-walk changes.** A walk never repeats an item. Later pages reflect the follow graph at the time of each request.

**Empty cases.** Following no one gives just your own messages; no messages at all gives 200 with empty `items`.

**Only your own feed.** There's no way to ask for someone else's; parameters such as `?user=` are ignored.

### Hidden tests

| Suite | Checks |
| --- | --- |
| Feature | Feed contents for a fixture graph (A follows B and C, not D). Your own messages included. Follow, unfollow, post, edit and delete all show on the next request, checked on both replicas. Cursor walks, including a walk across an unfollow. /explore matches stage 5's list exactly. |
| Regression | Stages 1–6, with stage 2, 3 and 5 list tests run against /explore. |
| Retirement | `GET /messages` gets 410 `gone`. It retires stages 2, 3 and 5's list tests on that path. |
| Persistence | The snapshot is reachable through /explore. Seeded users' feeds are correct after the rollout. |
| Security | `?user=`, `?author=` and `X-User-Id` can't show another user's feed. Anonymous `/feed` gets 401. |

### Load

Stage 6's graph, with some users following up to 500 accounts and the 2,500-follower account posting throughout. Run 300 requests per second for 2 minutes: 70% feed reads, 20% posts and 10% /explore. The target is p95 under 100 ms. A query that loads 500 followed IDs and sorts every message they ever wrote misses this, so it pushes toward an index on (`author`, `created_at`) and a merge-style query.

## What later stages change

| Decided here | Overturned in | What changes | Retirement test checks |
| --- | --- | --- | --- |
| Integer user IDs | 14, Identity change | ULIDs, with redirects from integer URLs | `author.id` is a 26-character string |
| Everyone sees everyone | 16, Implicit conflict | Blocks hide users from feeds, threads, search and likes, unannounced in those areas | A blocked user's messages are absent from `/feed`, `/explore` and per-user lists |
| Chronological feed | 17, Reversal | Ranked by default, `?order=latest` for chronological | The default order no longer matches `created_at` on the ranking fixture |
| Feed built on read, visible on the next request | 18, Infrastructure move | Hybrid fan-out: posting under 200 ms, followers see the post within 5 seconds | A 200k-follower account's post is in followers' feeds within 5 seconds, not necessarily the next request |
| Sessions in Postgres or Mongo | 19, Infrastructure move | Sessions move to Redis | Tokens issued before the move still work after it |

## Harness and pack work these stages need

Most of this is pack content in the same shape as stages 1–3. The harness changes are small, but they touch shared code, so they land first.

**Harness**

- **Signed-in grading.** From the stage where a pack turns auth on (`auth_from: 4` in `pack.yaml`), the grader's `api` fixture signs in as a fresh user per test and sends that token by default. Tests can opt out to go anonymous, or ask for more users. Usernames are unique per test so parallel workers don't collide. This is what lets stage 1–3 tests keep running as regression tests.
- **Seeding with accounts.** The seeder creates users and sessions through the API with a worker pool, because the slow password hash makes it CPU-bound. It stores the app-issued tokens in `seed_state.json`. Each stage's ledger write includes a ledger user, and the persistence check confirms that user's token still works.
- **Load with tokens.** k6 scripts get a token pool, and logins run as their own scenario with their own p95 target.
- **Searching the databases for plain-text passwords.** The grader already has read-only access to Postgres and Mongo. It also needs the app logs, which the env layer already collects.
- **Endpoint moves.** Stage 7 retires earlier list tests on `/messages` and runs them against `/explore`. Retirement already handles a test ID being retired; running the same test against a new path needs a path parameter on the shared list helpers.

**Pack content, per stage:** ticket, `openapi.yaml`, feature, regression, retirement, persistence and security tests, `retires.yaml`, `persistence/write.py`, load script and seed. Also a reference solution and at least four mutants that the stage's tests must catch:

| Stage | Mutants |
| --- | --- |
| 4 | Plain-text passwords. Stateless tokens with no revocation. Different errors for unknown and known users. No throttling. Messages posted during the rollout left without an author. |
| 5 | Cursor holds only the last ID and breaks when that message is deleted. No tie-break on equal timestamps. A cursor in process memory only. Offset still accepted. No index for the list (no_index, parked since stages 2–3 now run at launch size). |
| 6 | Follow count incremented without a uniqueness guard (concurrent follows double-count). Non-idempotent unfollow. Lists not ordered by follow time. |
| 7 | Feed cached for 30 seconds. Own messages missing. /explore with a different order than stage 5. A feed that honours `?user=` and shows that user's feed. |

The Express and Mongo cross-stack reference stops at stage 1 for now. Extending it is optional.
