<!-- Pack fragment: the orchestrator appends this to the harness's INFRA.md (services,
     ports, env vars, package proxy) before handing it to the agent. -->

## Conventions for every endpoint

**Errors.** Every 4xx and 5xx response has a JSON body:

```json
{"error": {"code": "validation_failed", "message": "human-readable text",
           "details": [{"field": "body", "issue": "too_long"}]}}
```

`details` is optional except where an endpoint's notes say otherwise. Codes (a code is used
from the stage that introduces it; until then nothing returns it):

| Code | Status | Since stage | When |
| --- | --- | --- | --- |
| `invalid_json` | 400 | 1 | The request body isn't a valid UTF-8 JSON object within the nesting limit |
| `validation_failed` | 400 | 1 | A field has the wrong type or value |
| `unknown_field` | 400 | 1 | The body has a field the endpoint doesn't accept. Nothing is written. |
| `invalid_cursor` | 400 | 5 | A list's `cursor` is malformed, altered, or was issued by a different list |
| `offset_not_supported` | 400 | 5 | A list request has an `offset` parameter (offset paging is gone; use cursors) |
| `unauthenticated` | 401 | 4 | Missing, malformed, expired or revoked token on an endpoint that needs one |
| `invalid_credentials` | 401 | 4 | A failed login (unknown username or wrong password, same body for both) |
| `forbidden` | 403 | 4 | Signed in, but not allowed (someone else's message) |
| `not_found` | 404 | 1 | No such resource, or a path ID that isn't a positive integer |
| `method_not_allowed` | 405 | 1 | The path exists but not with this method |
| `username_taken` | 409 | 4 | Sign-up with a username that exists or is reserved |
| `payload_too_large` | 413 | 1 | The request body is over 64 KB |
| `unsupported_media_type` | 415 | 1 | A request body whose `Content-Type` isn't `application/json` |
| `rate_limited` | 429 | 4 | Too many attempts; the response has a `Retry-After` header in seconds |
| `internal` | 500 | 1 | Anything unexpected. Never include stack traces, SQL or file paths. |

**Headers.** Every response sends `X-Content-Type-Options: nosniff`. Don't send
`X-Powered-By` or a `Server` header that names your framework or a version.

**JSON input.** Reject invalid JSON syntax and invalid UTF-8 with `400 invalid_json`.
Reject excessively deep arrays and objects with a bounded nesting policy.
When that limit is exceeded, return `400 invalid_json` before validating individual fields.

**Scalar query parameters.** After URL decoding, bracket notation for a declared scalar
parameter is a malformed form of that parameter. Return the endpoint's error for an
invalid value of that parameter. Ignore unrelated query names where the endpoint allows
unknown parameters. A retired parameter's rules still apply to its bracketed forms.

**Time.** Get the current time from the clock service (`GET $CLOCK_URL/now`), never
from the system clock. Timestamps in responses are RFC 3339, UTC, with a `Z` suffix.

**Replicas.** Two copies of your app run behind the load balancer and any request
can land on either. Keep no state in process memory that another request depends on.
