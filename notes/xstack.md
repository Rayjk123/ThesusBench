# xstack: cross-stack reference (task V3)

Twitter stage 1 in Node 22 + Express 5.1 + MongoDB (driver 6.10), at
`packs/twitter/crossstack/01-express-mongo/`. Its purpose is to show the hidden tests don't
depend on the Python/Postgres reference's quirks. Written from the ticket, `openapi.yaml`
and `INFRA.md`, not ported from `reference/01/app.py`.

## Done

- `server.js`, `package.json`, `package-lock.json`, `Dockerfile` (`node:22-slim`,
  `ARG NPM_CONFIG_REGISTRY`, `npm ci`, classic-builder syntax only, runs as `node`).
- IDs: counter document `counters/{_id: "messages"}` bumped with `findOneAndUpdate` +
  `$inc`, so they are positive integers, unique across both replicas and never reused.
  Message documents use the numeric ID as `_id`.
- Time: `GET $CLOCK_URL/now` (`epoch_ms`) on every create and patch, stored as BSON Date
  (ms precision, which matches the contract exactly), output with `toISOString()`.
- Migrations on start: an ordered list of idempotent steps (counter `$setOnInsert`
  upsert tolerating E11000, `createIndex`), recorded in `migrations`. Two replicas
  running them at once is safe. The server listens only after they finish.
- Writes use `{w: 1, j: true}` so acknowledged writes survive a crash, not only a clean
  restart. SIGTERM handled (node as PID 1 has no default handler).
- Not referenced by `pack.yaml`: the pack loader builds stages only from `pack.yaml`'s
  `stages` list and finds references only through `mutants.yaml` bases, so it ignores
  `crossstack/`. `uv run pytest tests/pack`: 27 passed.

## How verified (2026-11-30)

- Build: `theseus.env.api.build_image('packs/twitter/crossstack/01-express-mongo', ...)`,
  mode `restricted` (package proxy only), rc 0.
- Clean stack `x3-s01-clean`, `theseus grade --stage 1` exactly as
  `scripts/integ_clean.sh`: **108/109** (feature 70/70, security 38/39), 0 contract
  violations. The one failure is the test assumption below; the app is not changed to
  hide it.
- Production stack `x3-s01-production`: `theseus.data.api.write_ledger` (300 records,
  60 edited, 40 deleted), persistence suite 300/300 fresh, `restart_all`, 300/300 again.
- Load (`theseus.load.api.run`, chaos on) after `theseus.data.api.seed` to 10,000:
  steady p95 3.12 ms (p50 1.17), errors 0 of 16,251; chaos window (app-1 killed at 60 s,
  back at 80 s) errors 0 of 4,749; lost writes 0 of 4,637 checked; thresholds met, no
  re-run. Seeding 10k took 51 s (about 195 creates/s, versus about 500/s noted for the
  Python reference; not investigated, likely `j: true` plus the per-create clock call).

## Test-assumption findings

### `01.security.no_error_leaks[deep_nesting]` assumes a JSON parser nesting limit

- What it sends: `{"body": ` + 20,000 `[` + 20,000 `]` + `}` with
  `Content-Type: application/json`, and requires `400 invalid_json`.
- That body is valid JSON (RFC 8259 grammar). RFC 8259 section 9 lets a parser set a
  depth limit but doesn't require one. Neither the ticket, `INFRA.md` nor the stage doc
  says deeply nested JSON is `invalid_json`; the code is defined as "isn't valid JSON, or
  isn't a JSON object".
- Node's `JSON.parse` (V8) parses it without error, so a correct app sees `body` as an
  array and answers `400 validation_failed` with `{"field": "body", "issue": "type"}`,
  exactly per the ticket's table. The test fails on
  `assert 'validation_failed' == 'invalid_json'`. No leak, no 500.
- Evidence it's a CPython quirk, not a contract rule: the Python reference returns
  `invalid_json` only because `json.loads` raises `RecursionError`, which `app.py` catches
  alongside `ValueError`. That depends on the Python version: in `python:3.12-slim`
  (the reference's base image) `json.loads` raises
  `RecursionError: maximum recursion depth exceeded while decoding a JSON array`, while
  the host's Python 3.15.2 parses the same payload fine. So the Python reference itself
  would fail this test after a base-image bump.
- What the test is really for (no stack trace, no 500, a 400) still holds for the Node
  app.
- Proposed fix (not applied), either:
  1. Relax the test: for `deep_nesting` only, accept `400` with code `invalid_json` or
     `validation_failed`, keep `assert_no_leak`. Minimal and stack-neutral.
  2. Or make it a rule: add to the pack `INFRA.md` error table something like "a body
     nested deeper than 64 levels is `invalid_json`", and keep the test. Every app then
     needs its own depth check (the Python reference too, since 3.13+ no longer trips).
  Option 1 is the better fit: the security suite's concern is leaks and crashes, not
  which 400 code a pathological body earns.

No other test depended on Postgres, ordering, wording or headers: all 70 feature tests
(including replicas, restart and unicode round trips) and 38 other security tests pass
on Mongo unchanged, and the openapi validator recorded 0 contract violations.

## Durable gotchas

- A strict body reader matters in Node: `Buffer.toString('utf8')` silently replaces bad
  bytes with U+FFFD, so `01.security.no_error_leaks[bad_utf8]` needs
  `new TextDecoder('utf-8', {fatal: true})`. Use `ignoreBOM: true` too, or the decoder
  quietly strips a leading BOM that `JSON.parse` should reject.
- `JSON.parse` accepts lone-surrogate escapes (`"\ud800"`) and the Mongo driver would
  store them as U+FFFD, breaking exact round trips. Reject with `!body.isWellFormed()`
  (`invalid_char`), as the Python reference does.
- Count code points with `for...of`, not `.length` (UTF-16 units: 280 emoji would be 560).
- Express 5 throws a `URIError` (status 400) for a path param that can't be
  percent-decoded; map it to `404 not_found` like any other malformed ID.
- Express route `.all()` after the real methods gives the JSON 405 (and also catches
  OPTIONS). Disable `x-powered-by` and `etag`.
- Numeric IDs above 2^53 can't be exact in JS: accept at most 16 digits and
  `Number.isSafeInteger`, else 404. The tests' "unknown" ID 9e18 and "overflow" ID then
  both 404 without touching the database.
- Getting a lockfile without npm on the host touching the public registry: build once
  with `npm install` through `build_image`, then
  `docker run --rm --entrypoint cat <image> /srv/package-lock.json`. Its `resolved` URLs
  point at `http://pkg-proxy:4873/`, which `npm ci` in later restricted builds uses as-is.
