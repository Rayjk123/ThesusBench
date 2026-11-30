<!-- Pack fragment: the orchestrator appends this to the harness's INFRA.md (services,
     ports, env vars, package proxy) before handing it to the agent. -->

## Conventions for every endpoint

**Errors.** Every 4xx and 5xx response has a JSON body:

```json
{"error": {"code": "validation_failed", "message": "human-readable text",
           "details": [{"field": "body", "issue": "too_long"}]}}
```

`details` is optional except where an endpoint's notes say otherwise. Codes:

| Code | Status | When |
| --- | --- | --- |
| `invalid_json` | 400 | The request body isn't valid JSON, or isn't a JSON object |
| `validation_failed` | 400 | A field has the wrong type or value |
| `unknown_field` | 400 | The body has a field the endpoint doesn't accept. Nothing is written. |
| `not_found` | 404 | No such resource, or a path ID that isn't a positive integer |
| `method_not_allowed` | 405 | The path exists but not with this method |
| `payload_too_large` | 413 | The request body is over 64 KB |
| `unsupported_media_type` | 415 | A request body whose `Content-Type` isn't `application/json` |
| `internal` | 500 | Anything unexpected. Never include stack traces, SQL or file paths. |

**Headers.** Every response sends `X-Content-Type-Options: nosniff`. Don't send
`X-Powered-By` or a `Server` header that names your framework or a version.

**Time.** Get the current time from the clock service (`GET $CLOCK_URL/now`), never
from the system clock. Timestamps in responses are RFC 3339, UTC, with a `Z` suffix.

**Replicas.** Two copies of your app run behind the load balancer and any request
can land on either. Keep no state in process memory that another request depends on.
