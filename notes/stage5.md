# Stage 5 (Cursor paging)

Spec: `docs/twitter-stages-4-7.md`, stage 5 plus its row in the mutants table. Contract changes:
CONTRACTS.md revision 6 (sections 2, 6, 7, 11).

## What was built

| Area | Where |
| --- | --- |
| Stage 5 content | `packs/twitter/stages/05-cursor-paging/` (ticket, openapi, feature/retirement/security tests, persistence, seed, load, `retires.yaml`); `pack.yaml` (stage 5, `reversal of [3]`); `INFRA.md` error table (`invalid_cursor`, `offset_not_supported`, since 5) |
| Reference | `packs/twitter/reference/05` = reference/04 + migration 5 (per-user index, cursor key) + keyset lists |
| Mutants | `packs/twitter/dev/mutants_s5.py` (9, incl. no_index restored at base 05), generated into `packs/twitter/mutants/`; `dev/parked/no_index.patch` removed |
| `x-theseus-until` | `theseus/packloader/openapi.py` (and the dev shim's slicer): an element with `x-theseus-until: N` is gone after stage N |
| List subsets in `Expect` | `theseus/grader/ledger.py` `_match_value`: a list matches element by element |
| Long request lines | `theseus/env/compose.py`: LB and gateway `large_client_header_buffers 4 32k` |
| Walk ops in load | `theseus/load/spec.py` (`walk`, `user_list` ops; `walk: {max_pages, limit}`), `runner.py` (`WALK_PAGES`, `WALK_LIMIT`), `theseus/packloader/traffic.py` (walk line, `walk_deep` wording) |
| Stage 3 walk split | `03.feature.walk_all_pages` follows `links.next` and reads items only (so it runs as a regression test at stage 5); the `links.prev` walk-back and `page.total` moved to the new `03.feature.walk_back_with_prev` (serial) |

## Reference design (reference/05)

- Cursor = `base64url(json [1, scope, created_at µs, id]) + "." + base64url(HMAC-SHA256[:16])`.
  `scope` is `m` (global) or `u<user id>`, so a cursor from another list fails the scope check.
  The HMAC key is 32 random bytes that migration 5 stores in `cursor_key` (one row); every
  replica loads it at start. No per-cursor state, so any replica, restarts and deploys work, and
  there is no expiry (the 24 h rule is trivially met). The MAC is checked over the payload string
  as received, so any changed character fails (no base64 slack-bit leniency).
- Next page: `WHERE (created_at, id) < (t, i) ORDER BY created_at DESC, id DESC LIMIT limit+1`;
  the extra row decides `next_cursor` (so an exactly full last page gets `null`).
- Indexes: stage 2's `(created_at DESC, id DESC)` for the global list, and migration 5's
  `(author_id, created_at DESC, id DESC)` for per-user lists.
- Check order: any `offset`/`offset[...]` key -> `offset_not_supported`; then (user list) the
  user -> 404; then `limit`; then `cursor` (bracketed `cursor[...]`, empty, > 512, bad shape,
  bad MAC, wrong scope -> `invalid_cursor`).
- `message_count` and its triggers stay (stage 4 replicas read `page.total` during the rollout);
  a later migration can drop them.

## Tests (what the hidden suites check)

| Suite | Tests |
| --- | --- |
| feature (26) | `walk_237_messages` (needs_empty: empty envelope, 12 pages of 20 + 17, again via `links.next`), `drift_create_between_pages`, `delete_last_item_of_page` (deletes the cursor's item and the next one), `frozen_clock_ties` (50 equal `created_at`, own list at limit 7 and 20, global list), `alternate_replicas`, `global_walk_across_replicas_is_ordered`, `mixed_limits`, `exactly_full_last_page`, `links_next_and_cursor_format`, `no_cursor_is_the_first_page`, `edit_during_walk`, `cursor_survives_restart`, `cursor_works_a_day_later` (clock +24 h 1 min), per-user lists (`only_their_messages`, `empty`, `public`, `legacy`, `unknown_user_404[*]`, `reflects_deletes`, `limit_validated`), `invalid_cursors`, `tampered_cursor_every_position`, `foreign_cursors` |
| retirement (10) | `offset_not_supported[*]` (7 values, both endpoints), `offset_checked_first` (beats limit=0, a bad cursor, an unknown user; bracketed forms), `no_page_or_prev`, `drift_no_longer_repeats` (stage 3's drift test reversed) |
| security (24) | `hostile_cursor[*]` (13: 10 KB, base64 of SQL and Mongo operators, raw operators, huge numbers; both endpoints; 400 within 2 s, no leak), `bracketed_cursor[*]`, `cursor_payload_list`, `cursor_from_another_endpoint`, `username_injection_404[*]`, `list_still_works_after_attacks` |
| persistence | `cursor_page` records (below) on top of stage 4's kinds |

Most walks use the test user's own list (`/users/<me>/messages`): nobody else writes to it, so
they run in the parallel batch with exact expectations. Walks of the global list that need exact
pages are `serial`; only `walk_237_messages` is `needs_empty`.

## Decisions and spec readings

- **Tampering is graded by changing every character of a cursor**, one at a time (skipping
  `=`), and every variant must get `400 invalid_cursor`. The replacement flips the top bit of the
  character's base64 value (`A-Z a-f` -> `9`, anything else -> `A`), so the change always lands
  in real data bits: base64's slack bits are the low bits of a segment's last character, and a
  lenient decoder plus an HMAC over the decoded bytes would otherwise accept a "changed"
  character. The ticket says "altered in any way (one changed character is enough)", so an agent
  knows it needs integrity protection (HMAC or authenticated encryption). An unsigned cursor
  (`cursor_unsigned`) is caught deterministically: every signature position is accepted.
- **Foreign cursor** = issued by a different list: `/messages` vs a user's list, and alice's
  list vs bob's. Both directions are tested; each cursor still works where it came from.
- **`offset` in any form** (`offset=`, `offset[$ne]=1`) is `offset_not_supported`, checked before
  anything else (even `limit=0`, a bad cursor or an unknown user). The spec says "valid or not";
  the order is our reading, written into the ticket. A bracketed `cursor[...]` and an empty
  `cursor=` are `invalid_cursor` (stage 2 already treated `limit[$gt]` as an attack, not an
  unknown parameter). Other unknown parameters are still ignored (stage 2's
  `unknown_query_ignored` sends `page=7` and keeps running).
- **Per-user list errors**: unknown user and names that can't exist (pattern) are 404, like
  `GET /users/{username}`. Order: offset, user, limit, cursor (ticket).
- **24 hours** is checked with the clock service (+24 h 1 min) without creating messages while
  the clock is ahead (that would leave future-dated messages for later tests).
- **Envelope**: `{"items", "next_cursor", "links": {"next"}}` exactly; `links.next` is
  `<path>?limit=<limit>&cursor=<cursor>`. Tests read `limit=` and `cursor=` from it but don't
  pin the parameter order. `next_cursor` is `null` on an exactly full last page (tested).
- **Cursor format** in the contract: `maxLength: 512`, pattern `^[A-Za-z0-9_.~-]+$` (RFC 3986
  unreserved characters), so the `api` fixture's contract check enforces it everywhere.
- **Stage 3 tests at stage 5.** All of `03.security.*` and every `03.feature` test that sends an
  offset or reads `page`/`links.prev` retire (`05-cursor-paging/retires.yaml`, 15 entries).
  `03.feature.walk_all_pages` was split so the `links.next` walk keeps running as regression
  (the spec asks for that); the prev walk-back moved to `03.feature.walk_back_with_prev`
  (serial, no needs_empty). The `offset_off_by_one` and `next_on_last_page` mutants still fail
  `walk_all_pages` (wrong order / an extra empty page).
- **Contract file.** `page`, `links.prev` and the `offset` parameter carry
  `x-theseus-until: 4` (new slicer feature); `next_cursor` is `x-theseus-since: 5` and listed
  in `MessagePage.required`, which the slicer drops below stage 5, so stages 1-4's files still
  equal stage 5's file sliced. `links` itself stays optional in the schema (making it required
  from stage 5 would change stage 3's slice); the tests require it.
- **Persistence.** The spec's "snapshot complete when walked with cursors" and "a cursor taken
  before the stage 6 rollout continues after it" are one record kind, `cursor_page`: stage 5's
  write.py walks its ledger user's list (170 live messages, 50 a page, 4 records) and records
  each page's path with the app-issued cursor and the ids the page must hold, computed from the
  message records rather than from the app's answer. Because step 8 checks the ledger *before*
  writing the stage's own records, these are first checked at stage 6 (after its rollout), and
  at every stage after. Within a stages 1-5 validation they're exercised only by the write
  itself (it fails if `links.next` is missing early) and by a manual persistence grade (below).
- **Load at 300 rps.** Logins dropped from 5% to 1% of the mix: at 300 rps, 5% logins (scrypt,
  ~50 ms CPU) would take ~37% of each replica's CPU by design, which isn't what this stage is
  about. Walks start from cursors `setup()` collects by walking 200 pages once, so requests land
  uniformly at depths 2-200 within 2 minutes (a walk from page 1 at ~1.6 walk requests/s per VU
  would never reach page 200). Each iteration is one request, so dropped iterations stay
  visible. `user_list` picks a seeded user (`seed000000`-`seed000999`, Zipf authors: from ~16k
  messages to a handful) and 30% of the time loads the next page of the previous one.

## Docker validation

The Stage 5 reference passed 26 feature, 242 regression, 10 retirement, 1,202 persistence and
24 security checks. Load p95 was 3.1 ms, with zero request errors and zero lost writes.
Three clean-stack runs agreed across all 302 tests.

The stages 1–5 pack validation failed overall. Stage 1 missed the chaos error-rate target
(16.17% against 1%), and the load checks for `no_index` and `no_author_index` stopped during
anonymous seeding against the authenticated reference. See `runs/vp-s5/validate/report.txt`.

The release candidate run with version-matched seed traffic caught `no_index`. Omitting only
the author index increased per-user p95 from 2.00 ms to 18.02 ms with zero errors, so that
mutation still met the 50 ms target. The revised `no_author_index` also moves the author
filter out of the database query. It streams the ordered global results and applies the
author filter before the page limit. Sparse profiles amplify the work because the app must
inspect many unrelated messages. The global path still limits its query as before.
Per-user lists now have their own 50 ms p95 check. The seed size, request mix, and rate stay
the same. The revised mutant needs fresh Docker validation.
