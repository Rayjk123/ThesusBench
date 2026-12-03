# Stage 4 (Users and auth) and the shared account harness

Spec: `docs/twitter-stages-4-7.md`, stage 4 plus "Harness and pack work". Contract changes:
CONTRACTS.md section 14 (revision 5).

## What was built

| Area | Where |
| --- | --- |
| `auth_from` in pack.yaml | `schemas/pack.schema.json`, `Pack.auth_from` / `Pack.auth_on(n)` (`theseus/packloader/loader.py`), `packs/twitter/pack.yaml` (`auth_from: 4`) |
| Shared account helpers | `theseus/packloader/auth.py`: `Identity` (lazy, thread-safe sign-up + login), `BearerAuth`, `sign_up`, `log_in`, `new_username`, `derived_password`, `stage_auth_on(stage_dir)` |
| Signed-in grading | `theseus/grader/client.py` (`ValidatingClient` identity, `RawClient`), `theseus/grader/fixtures.py` (`theseus_identity`, `api`, `raw_api`, `replica`) |
| Plain-text search | `theseus/grader/plaintext.py`, fixture `find_plaintext`, env adapter `logs()` |
| Ledger checks with headers | `Expect.request_headers`, nested `body_subset` (`theseus/grader/interfaces.py`, `ledger.py`) |
| Seeder users + Zipf authors | `theseus/data/seed.py` (`UsersSpec`, `seed_users`, `zipf_weights`), `theseus/data/api.py` |
| Ledger user | `theseus/data/ledger.py` (`ledger_user`, `client.ledger_user`, `author` on message records) |
| Rollout into the auth stage | `theseus/data/rollout.py` (`crossing_auth`, `rollout_records`), `theseus/load/runner.py` (`background(mix=, anon_writes_401_ok=)`, `created_ids()`), `theseus/orchestrator/lifecycle.py` (append before step 8), `theseus/validate/runner.py` (`_rollout_persistence`) |
| k6 token pool, login op | `theseus/load/k6/theseus.js` (`TOKENS`, `makeUsers`, `login` op, owner tokens), `theseus/load/spec.py` (`tokens`, `p95_by_name`, op `login`), `theseus/load/windows.py` (`p95_ms[<name>]` checks) |
| Ticket Traffic section | `theseus/packloader/traffic.py` (user count, per-name targets, "requests other than ...") |
| Parked mutants | `packs/twitter/dev/make_mutants.py` writes `parked` mutants to `dev/parked/` (it used to re-add `no_index` to mutants.yaml) |
| Stage 4 content | `packs/twitter/stages/04-users-auth/` (ticket, openapi, tests, persistence, seed, load) |
| Reference | `packs/twitter/reference/04` (reference/03 + accounts) |
| Mutants | `packs/twitter/dev/mutants_s4.py` (7), generated into `packs/twitter/mutants/` |

## Harness API later stages use

**Grader fixtures (from `auth_from`).** Each test has its own user, signed up on its first
request (`g_<16 hex>`). `api`, `raw_api`, `replica(name)` send its token unless a request sets
`Authorization` itself or passes `auth=None`.

```python
api.user / api.username / api.password / api.token / api.identity
api.anonymous()                 # no token
other = api.as_new_user()       # another fresh user (stage 6 follows: A follows B)
replica("app-2")                # the test's user on one replica
replica("app-2", identity=None) # anonymous on one replica
replica("app-2", identity=other.identity)
raw_api.anonymous()             # plain httpx client
find_plaintext(needle)          # [] or ["postgres:public.users", "logs:app-1", ...]
```

**Persistence.** `Expect(path, status, request_headers={"Authorization": "Bearer ..."},
body_subset={"author": {"username": "legacy"}})`; dict values match as subsets. Ledger record
kinds a later `expect.py` must handle: `message` (with `author` from stage 4; none means
`legacy`), `rollout_message` (stage 4's rollout, belongs to `legacy`), `user` (one per stage from
4, `token` must keep working: `GET /users/me` -> 200), `session` (stage 4's write.py; `revoked:
true` -> 401 forever). Stage 7 moves the list but not `/messages/{id}`, so these stay valid.

**Ledger writer.** `write(client, stage, rng)` gets a client already sending the stage's ledger
user's token; `client.ledger_user` is the record. `message_records()` stamps `author`.

**Seeder.** `seed/spec.yaml`: `users: {target_total, concurrency}` and
`messages.authors: {distribution: zipf, s}`. Users are `seed000000...` with
`auth.derived_password(name)`, so a later stage can log them in again without stored passwords;
`seed_state.json["users"]` holds `{username, id, token}`. Stage 6's follow graph can be seeded
with those tokens (rank 0 is the most prolific poster; give it the 2,500 followers).

**Load.** `load.yaml`: `tokens: N`, op `login`, `thresholds.p95_by_name: {login: 500}`. In the JS,
`data.users[i] = {u, t}` (name, token), `data.password` (shared by the run's users), and
`ops.post/patch/delete` pick the right token. Stage 6/7 scripts can add ops in `custom` using
`data.users` (e.g. follow with `Authorization: Bearer data.users[i].t`).

## Decisions and spec readings

- **Stage 1's message-shape helper** asserted `set(msg) == {id, body, created_at, updated_at}`,
  which stage 4's `author` breaks in three regression tests (two critical). It now asserts a
  subset: the `api` fixture's closed-object contract check already rejects any field the
  current stage doesn't declare, so nothing is lost at stages 1-3. Retiring the tests instead
  would have dropped critical CRUD checks.
- **No `retires.yaml` for stage 4.** Stage 1-3 tests now run signed in, so no regression test
  asserts that anonymous posting works; the retirement test (`04.retirement.anonymous_create_401`)
  checks the reversal. A retires glob matching nothing would only be a warning.
- **Error codes in OpenAPI** are `anyOf: [{enum: [...]}, {x-theseus-since: 4, enum: [...]}]` in
  every stage file, since a bare enum value can't carry `x-theseus-since`. Stages 1-3 files were
  changed the same way so each still equals the last stage's file sliced (`tests/pack`).
  `security` requirements can't carry `x-theseus-since` either (nor can an empty
  `securitySchemes`), so the contract has no security schemes: auth is in operation
  descriptions, the 401/403 responses and the ticket.
- **INFRA.md** is static across stages, so its error table now shows stage 4's codes to an agent
  at stage 1, marked "since stage 4". Asked for explicitly.
- **Zipf authors at stage 4.** The 10,000-message target is reached in stages 1-3, so the stage 4
  seed creates users only; all messages are `legacy`'s after the backfill. Zipf authorship kicks
  in for messages the seeder creates from stage 4 on (stage 5's 90,000).
- **Throttle reading.** A sliding window: blocked while there are >= 5 failures in the last 15
  minutes of clock time; refused (429) attempts aren't counted; success doesn't reset the
  count (the spec counts failures, not streaks). Unknown usernames are throttled the same way.
  Tests only rely on: 5 failures -> 429 with the right password, on both replicas, Retry-After
  in 1..900, other users unaffected, and a login works 15 min + 1 s later.
- **Login with a malformed username** (not matching the pattern) is `401 invalid_credentials`,
  not 400: the 400 rule is read as a sign-up rule. Wrong types (`{"$ne": null}`) are 400.
- **Token entropy** can't be measured; the test checks tokens are distinct and at least 20
  characters (fewer printable characters can't hold 128 bits).
- **"Login failures look the same"**: same status and identical JSON body. Timing isn't tested
  (too noisy); the reference still hashes a dummy for unknown users.
- **Rollout into stage 4.** Background traffic is stage 3's script (anonymous). New replicas
  answer its posts 401, counted as expected for that rollout only. To make "posts accepted by
  old replicas during the rollout get an author" testable, the posts it got 201 for become
  `rollout_message` ledger records checked by stage 4's persistence suite. At the contract's
  10% rate only ~2 posts landed after the first new replica migrated (the window is 1-2 s),
  so the crossing runs post-heavy at 50% of stage 3's rate: ~300 records, 11 of them after the
  migration in a trial with the `rollout_no_author` mutant.
- **Seeded users' passwords** are derived from the username (`auth.derived_password`), so
  nothing but app tokens is stored. Ledger users' passwords are random and not stored.
- **Scrypt** (stdlib) instead of bcrypt: no new dependency through the package proxy, releases
  the GIL, ~50 ms per hash on one replica CPU.

## Measured (this Mac, Docker Desktop, quiet host)

`uv run theseus validate-pack twitter --stages 1-4 --repeat 3 --jobs 2 --run-id vp-s4a`: **OK**,
about 50 min. Report: `runs/vp-s4a/validate/report.{txt,json}`, reference run `runs/vp-s4a-ref`.

| Stage | Clean suites | Persistence | Load (steady p95 / err / lost) | Rollout into it |
| --- | --- | --- | --- | --- |
| 01 | feature 70, security 39 | - | 8.6 ms / 0 / 0 (headroom 91%) | first deploy |
| 02 | feature 21, regression 109, security 13 | 300/300 | 6.2 ms list / 0 / 0 | 0/30 errors |
| 03 | feature 19, regression 142, security 10 | 500/500 | 8.9 ms list / 0 / 0 | 0/30 errors |
| 04 | feature 63, regression 171, retirement 2, security 36 | 1007/1007 (incl. 307 rollout records) | 9.6 ms list+post+patch, login 56.7 ms / 0 / 0 (headroom 89%) | 0/145 errors |

Stage 4 load by name (steady): list p95 6.2 ms (2,199 req), post 11.5 ms (622), patch 11.8 ms
(174), login 56.7 ms (155). 0 foreign ids. Seeding 1,000 users: 34 s (concurrency 8, two
replicas at one CPU each; ~30 sign-ups+logins/s). k6 setup (200 users + 300 pool posts): ~15 s.
A from-empty stage 4 seed of 10,000 Zipf-authored messages took 26 s on top.

`uv run theseus run twitter --stages 1-4 --agent reference --run-id rn-ref4`: **horizon 4**, all
four stages pass (report `runs/rn-ref4/report.html`). Stage 4 there: feature 63, regression
171, retirement 2, security 36, persistence 1000/1000 (300 rollout records), rollout 0/165
errors, load p95 9.6 ms, login p95 56.2 ms, 0 errors, 0 lost writes.

Flake check: 0 flaky over 3 runs at every stage (109 / 143 / 171 / 272 tests).
Mutants: all 21 pass (named tests or step). Stage 4: plaintext_passwords, stateless_tokens,
login_error_leak, no_throttling, throttle_per_replica, token_cache_10s caught by the tests they
name; rollout_no_author by the post-rollout persistence check (22 of 311 rollout records had no
author, 0 rollout errors). Warnings are the two known stage 1-2 ones (notes/validate.md).

## Gotchas

- `re.match(r"^...$")` accepts a trailing newline (`$` matches before `\n`): the reference
  first accepted the username `"alice\n"`. Use `fullmatch`. `04.feature.username_rules[newline]`
  checks it.
- `httpx` resolves `..` in a URL path before sending (`/users/..%2fx` went out as `/x`), and
  refuses a header value with trailing whitespace (`"Bearer "`); tests avoid both.
- OpenAPI keys that can't carry `x-theseus-since`: enum values, `security` requirement
  objects, a `$ref` response, and the slicer leaves empty maps behind (`securitySchemes: {}`).
- `httpx.Client` isn't thread-safe; the seeder's user pool uses one client per worker thread
  (the grader already had the same fix).
- The k6 setup requests (`signup`, `setup_login`) are logged before the start marker, so they
  fall in the warm-up window and never count; `pool` creates are logged as before.
- Tokens in `seed_state.json` and ledger records expire 30 days of clock time after they were
  issued. A reference checkpoint restored more than 30 days later (`--from 5` off an old cache)
  would fail the `user`/`session` persistence checks; refresh `runs/_refcheckpoints` then.
