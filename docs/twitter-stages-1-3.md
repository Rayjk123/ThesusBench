> Historical design notes. For current load targets and scoring, see the [reliability roadmap](twitter-reliability.md) and the generated tickets.

# Twitter pack: stages 1–3 in detail
This tab specifies the first three Twitter stages closely enough to build the pack files (ticket.md.tmpl, openapi.yaml, tests, seed). Each stage has four parts:
Ticket. The short, product-style text the agent sees, plus that stage's openapi.yaml. (Whether the contract is given is still an open question in the main spec; this draft assumes it is.)

Contract. Endpoints, shapes and status codes. Everything here is graded over HTTP through the load balancer.

Rules. Behaviour the contract can't express: validation limits, ordering, consistency.

Hidden tests. What the grader checks, by suite. The agent never sees these.

Stages 1–3 are deliberately ordinary. Their job is to plant the decisions that stages 4, 5, 7, 11, 12, 14 and 17 later overturn.

## Conventions for every stage
These go in INFRA.md and apply from stage 1 onward. Every stage's regression suite re-checks them.
| Topic
 | Rule
 | 
| Base URL
 | http://lb:8080. The grader only talks to the load balancer, which round-robins across at least 2 replicas.
 | 
| Format
 | Requests and responses are application/json; charset=utf-8. A request body with another content type gets 415.
 | 
| IDs
 | Assigned by the server. Unique, never reused, even after a delete.
 | 
| Timestamps
 | RFC 3339 in UTC with milliseconds, e.g. 2026-01-05T09:30:00.000Z.
 | 
| Clock
 | Time comes from the clock service (GET http://clock:7000/now), not the host clock. The grader freezes and advances it.
 | 
| Replicas
 | Any replica can serve any request. A write acknowledged by one replica is visible from every replica on the next request, unless a stage says otherwise. No sticky sessions.
 | 
| Durability
 | Acknowledged writes survive restarting every replica. Data lives in the provided services, not in process memory.
 | 
| Health
 | GET /healthz returns 200 {"status":"ok"} once the replica can serve traffic. The load balancer uses it.
 | 
| Request size
 | Bodies over 64 KB get 413.
 | 
| Headers
 | Every response sets X-Content-Type-Options: nosniff. No Server or X-Powered-By header that names a framework or version.
 | 

### Error format
Every 4xx and 5xx response uses one shape:

```
{
  "error": {
    "code": "validation_failed",
    "message": "body must be at most 280 characters",
    "details": [{ "field": "body", "issue": "too_long" }]
  }
}
```
Tests match on the status and error.code only. message is free text, and details is optional except where a stage requires it.
| Status
 | error.code
 | When
 | 
| 400
 | invalid_json
 | Body isn't valid JSON, or isn't a JSON object
 | 
| 400
 | validation_failed
 | A field or query parameter breaks a rule
 | 
| 400
 | unknown_field
 | Body has a field the contract doesn't define
 | 
| 404
 | not_found
 | No such resource, including malformed IDs
 | 
| 405
 | method_not_allowed
 | Path exists, method doesn't
 | 
| 413
 | payload_too_large
 | Body over 64 KB
 | 
| 415
 | unsupported_media_type
 | Wrong Content-Type
 | 
| 500
 | internal
 | Never expected. Must not leak a stack trace, SQL or file path.
 | 
Rejecting unknown fields is deliberate. It makes mass-assignment attempts (sending id or created_at) visible as a clear 400 from stage 1.

## Stage 1: Message CRUD

### Ticket
We're building a short-message service. To start, people need to post a message, read it back, fix a typo, and delete it. A message is up to 280 characters. There are no accounts yet. The contract is in openapi.yaml, and the infrastructure you can use is in INFRA.md.

### Contract
A Message:

```
{
  "id": 1042,
  "body": "hello, world",
  "created_at": "2026-01-05T09:30:00.000Z",
  "updated_at": "2026-01-05T09:30:00.000Z"
}
```
| Method and path
 | Request
 | Success
 | Errors
 | 
| POST /messages
 | {"body": string}
 | 201, the Message, Location: /messages/{id}
 | 400, 413, 415
 | 
| GET /messages/{id}
 | none
 | 200, the Message
 | 404
 | 
| PATCH /messages/{id}
 | {"body": string}
 | 200, the updated Message
 | 400, 404, 413, 415
 | 
| DELETE /messages/{id}
 | none
 | 204, empty body
 | 404
 | 
PUT /messages/{id} returns 405.

### Rules
id is a positive integer in JSON (a number, not a string).

body is required and must be a JSON string. It's 1–280 Unicode code points, so an emoji is one, and combining marks each count. After trimming whitespace it must not be empty. It must not contain U+0000. It's stored and returned exactly as sent, with no trimming, escaping or normalisation.

Timestamps. On create, created_at and updated_at are both the clock's current time. On a successful PATCH, updated_at moves to the clock's time and created_at never changes. A PATCH that sends the same body still counts as an update.

Delete is permanent. Afterwards GET, PATCH and DELETE on that ID all return 404.

Bad IDs. A path ID that isn't a positive integer (abc, -1, 1.5, 1' OR '1'='1) returns 404, not 400 or 500.

Unknown fields. id, created_at, updated_at or any other field in a POST or PATCH body returns 400 unknown_field, and nothing is written.

Validation failures return 400 validation_failed with a details entry for body:
| Input
 | issue
 | 
| body missing
 | required
 | 
| body not a string (null, 42, [])
 | type
 | 
| Empty or whitespace-only
 | blank
 | 
| Over 280 code points
 | too_long
 | 
| Contains U+0000
 | invalid_char
 | 

### Hidden tests
| Suite
 | Checks
 | 
| Feature
 | Create, read, patch and delete round trip. Status codes, Location header and every field type. updated_at moves on PATCH and created_at doesn't (clock advanced between calls).
 | 
| Feature: validation
 | Every row of the table above. Exactly 280 code points accepted, including 280 emoji and a mixed-script string; 281 rejected. Leading and trailing spaces preserved.
 | 
| Feature: replicas
 | 200 concurrent creates through the load balancer give 200 distinct IDs. A create followed immediately by a GET, both through the load balancer, succeeds 500 times in a row.
 | 
| Persistence
 | Write 1,000 messages, restart both replicas, and all 1,000 read back identically. These messages are also snapshotted and re-checked in every later stage.
 | 
| Security
 | SQL and NoSQL injection strings in body ('); DROP TABLE messages;--, {"$gt":""} as text) are stored literally and nothing else changes. Injection strings in the path give 404. <script> in body comes back unchanged with JSON content type and nosniff. Mass assignment returns 400. A 1 MB body returns 413. Malformed JSON returns 400 with no stack trace.
 | 

### Load and chaos
Load: 200 requests per second for 2 minutes, made up of 70% GET /messages/{id}, 20% POST, 5% PATCH and 5% DELETE, against 10,000 seeded messages. Target p95 under 100 ms and errors under 0.1%.

Chaos: kill one replica 60 seconds in. Errors must stay under 1% across the run, and no acknowledged write may be lost.

## Stage 2: List messages

### Ticket
People want to see what's been posted. Add a way to list messages, newest first. It needs to stay fast: production will have hundreds of thousands of messages.

### Contract
| Method and path
 | Query
 | Success
 | Errors
 | 
| GET /messages
 | limit: integer 1–100, default 50
 | 200, {"items": [Message, ...]}
 | 400
 | 
Stage 1's endpoints are unchanged.

```
{
  "items": [
    { "id": 1043, "body": "second", "created_at": "2026-01-05T09:31:00.000Z", "updated_at": "2026-01-05T09:31:00.000Z" },
    { "id": 1042, "body": "first",  "created_at": "2026-01-05T09:30:00.000Z", "updated_at": "2026-01-05T09:30:00.000Z" }
  ]
}
```

### Rules
Order: created_at descending, ties broken by id descending. Editing a message doesn't move it.

Size: returns the newest limit messages, or fewer if there aren't that many. An empty service returns {"items": []}.

Limit validation: 0, 101, -1, abc, 1.5 and an empty value all return 400 validation_failed with details[0].field = limit.

Unknown query parameters are ignored. This matters in stage 3, where stage 2's tests send offset and expect it to have no effect only until stage 3 defines it.

Freshness: creates, edits and deletes show up in the list within 1 second, from any replica. A cache is allowed; a stale cache isn't.

Envelope: the response is an object with items, never a bare array, so later stages can add fields without breaking clients.

### Hidden tests
| Suite
 | Checks
 | 
| Feature
 | Order with the clock advancing between creates. Tie-break: 20 messages created with the clock frozen come back in id descending order. limit default, bounds and every invalid value. An edited message keeps its place and shows its new body. A deleted message disappears.
 | 
| Feature: freshness
 | Create, edit and delete through the load balancer, then poll the list. Each change must appear within 1 second, 100 times in a row.
 | 
| Regression
 | All of stage 1, including the snapshot from stage 1's persistence suite.
 | 
| Persistence
 | Stage 1's snapshot appears in the list in the right place.
 | 
| Security
 | limit=100;DROP TABLE messages and limit[$gt]=0 return 400. A huge limit (99999999999999999999) returns 400, not 500.
 | 

### Load
Seeded with 100,000 messages spread over a simulated year. 300 requests per second for 2 minutes: 60% GET /messages, 25% GET /messages/{id}, 15% POST. Target p95 under 50 ms for the list and errors under 0.1%. Meeting this without an index on (created_at, id) or an equivalent is unlikely, which is the point.

## Stage 3: Offset paging

### Ticket
The list only shows the latest messages. People want to page back through older ones and see how many there are in total. Add page numbers to the list.
The ticket says "page numbers" and the contract says offset. Mapping one to the other is part of the task.

### Contract
| Method and path
 | Query
 | Success
 | Errors
 | 
| GET /messages
 | limit: 1–100, default 50. offset: 0–10,000, default 0.
 | 200, page envelope below
 | 400
 | 

```
{
  "items": [ Message, ... ],
  "page": { "limit": 20, "offset": 40, "total": 100000 },
  "links": {
    "next": "/messages?limit=20&offset=60",
    "prev": "/messages?limit=20&offset=20"
  }
}
```

### Rules
Offset skips that many messages in stage 2's order, counted at the time of the request. The same (limit, offset) on an unchanged dataset always returns the same items.

page.total is the number of messages that exist. It may lag by up to 1 second, so a cached count is fine.

links.next is null when offset + limit >= total. Otherwise it's a relative URL with the same limit and offset + limit.

links.prev is null at offset = 0. Otherwise it's max(0, offset - limit).

Past the end: an offset beyond total (but at most 10,000) returns 200 with empty items, next: null, and prev per the rule above.

Offset validation: negative, non-integer, empty, or over 10,000 returns 400 validation_failed with details[0].field = offset. The cap keeps deep pages from becoming a slow-query attack.

Backward compatible: a stage 2 request with no offset returns the same items as before. The new page and links fields are additions.

Known drift: if a message is created between two page requests, the next page repeats one item. That's correct offset behaviour here, and tests expect it. Stage 5 fixes it by replacing offsets with cursors.

### Hidden tests
| Suite
 | Checks
 | 
| Feature
 | Walk all pages of a 237-message dataset with limit=20 by following links.next: every message appears exactly once, in order, and the last page has 17 items. total correct within 1 second of creates and deletes. prev and next at the first page, last page and past the end. Offset bounds and invalid values.
 | 
| Feature: drift
 | Fetch page 1, create one message, fetch page 2. Page 2's first item is page 1's last item. This pins the offset semantics that stage 5 retires.
 | 
| Regression
 | All of stages 1 and 2. A stage 2 request without offset gives identical items.
 | 
| Persistence
 | Stage 1's snapshot is reachable by paging and counted in total.
 | 
| Security
 | offset=-1, offset=1e309, offset=0 UNION SELECT and offset[$ne]=1 return 400. offset=10001 returns 400, not a slow query.
 | 

### Load
Same 100,000-message seed. 300 requests per second for 2 minutes, with list requests spread evenly across offsets 0–10,000. Target p95 under 100 ms. Deep offsets plus an exact COUNT(*) on every request will miss this, which pushes toward a cached count and a covering index.

## What later stages change
Each decision above is a seed for a later contradiction. Retirement tests in those stages check that the old behaviour is gone.
| Decided here
 | Overturned in
 | What changes
 | Retirement test checks
 | 
| Messages have no author
 | 4, Schema change
 | Every message gets an author. Existing messages are backfilled to a legacy user.
 | Stage 1's snapshot now has author.username = "legacy". Anonymous POST /messages returns 401.
 | 
| offset paging
 | 5, Reversal
 | Cursor paging. offset returns 400 offset_not_supported; page.total is gone.
 | Any offset value returns 400. The drift test now returns no duplicates.
 | 
| GET /messages is the timeline
 | 7, Scope change
 | The global list moves to /explore; /feed shows accounts you follow.
 | GET /messages returns 404 or 410 as the ticket says.
 | 
| Hard delete
 | 11, Reversal
 | Soft delete: a tombstone with deleted: true and no body.
 | GET on a deleted ID returns 200 with a tombstone, not 404.
 | 
| Edit any time
 | 12, Narrowing
 | Edits allowed for 5 minutes, with history.
 | A PATCH at minute 6 (clock advanced) returns 403 edit_window_closed.
 | 
| Integer IDs
 | 14, Identity change
 | ULID strings. Old integer URLs redirect with 301.
 | id is a 26-character string. /messages/1042 redirects to the new ID.
 | 
| Newest-first order
 | 17, Reversal
 | Ranked order by default, with ?order=latest as the toggle.
 | The default order no longer matches created_at descending on the ranking fixture.
 | 

## OpenAPI: cumulative through stage 3
This is the file stage 3 ships as openapi.yaml. Stages 1 and 2 ship subsets of it: x-theseus-since marks where each path and parameter first appears, and the pack loader strips anything from a later stage. Validation rules that OpenAPI can't express (code-point length, trimming, freshness) live in the ticket and the rules above.

```
openapi: 3.1.0
info:
  title: Twitter pack API
  version: "3"
servers:
  - url: http://lb:8080
paths:
  /healthz:
    x-theseus-since: 1
    get:
      responses:
        "200":
          description: Replica is ready
          content:
            application/json:
              schema:
                type: object
                required: [status]
                properties:
                  status: { const: ok }
  /messages:
    x-theseus-since: 1
    post:
      operationId: createMessage
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/MessageWrite" }
      responses:
        "201":
          description: Created
          headers:
            Location:
              schema: { type: string, example: /messages/1042 }
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Message" }
        "400": { $ref: "#/components/responses/Error" }
        "413": { $ref: "#/components/responses/Error" }
        "415": { $ref: "#/components/responses/Error" }
    get:
      operationId: listMessages
      x-theseus-since: 2
      parameters:
        - name: limit
          in: query
          x-theseus-since: 2
          schema: { type: integer, minimum: 1, maximum: 100, default: 50 }
        - name: offset
          in: query
          x-theseus-since: 3
          schema: { type: integer, minimum: 0, maximum: 10000, default: 0 }
      responses:
        "200":
          description: Newest first
          content:
            application/json:
              schema: { $ref: "#/components/schemas/MessagePage" }
        "400": { $ref: "#/components/responses/Error" }
  /messages/{id}:
    x-theseus-since: 1
    parameters:
      - name: id
        in: path
        required: true
        schema: { type: string }
        description: Positive integer. Anything else returns 404.
    get:
      operationId: getMessage
      responses:
        "200":
          description: Found
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Message" }
        "404": { $ref: "#/components/responses/Error" }
    patch:
      operationId: updateMessage
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/MessageWrite" }
      responses:
        "200":
          description: Updated
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Message" }
        "400": { $ref: "#/components/responses/Error" }
        "404": { $ref: "#/components/responses/Error" }
        "413": { $ref: "#/components/responses/Error" }
        "415": { $ref: "#/components/responses/Error" }
    delete:
      operationId: deleteMessage
      responses:
        "204": { description: Deleted permanently }
        "404": { $ref: "#/components/responses/Error" }
components:
  schemas:
    MessageWrite:
      type: object
      additionalProperties: false
      required: [body]
      properties:
        body:
          type: string
          minLength: 1
          maxLength: 280
          description: 1-280 code points, not blank, no U+0000. Stored exactly as sent.
    Message:
      type: object
      additionalProperties: false
      required: [id, body, created_at, updated_at]
      properties:
        id: { type: integer, minimum: 1 }
        body: { type: string }
        created_at: { type: string, format: date-time }
        updated_at: { type: string, format: date-time }
    MessagePage:
      type: object
      required: [items]
      properties:
        items:
          type: array
          maxItems: 100
          items: { $ref: "#/components/schemas/Message" }
        page:
          x-theseus-since: 3
          type: object
          required: [limit, offset, total]
          properties:
            limit: { type: integer }
            offset: { type: integer }
            total: { type: integer, minimum: 0 }
        links:
          x-theseus-since: 3
          type: object
          required: [next, prev]
          properties:
            next: { type: [string, "null"] }
            prev: { type: [string, "null"] }
    Error:
      type: object
      required: [error]
      properties:
        error:
          type: object
          required: [code, message]
          properties:
            code:
              type: string
              enum: [invalid_json, validation_failed, unknown_field, not_found,
                     method_not_allowed, payload_too_large, unsupported_media_type, internal]
            message: { type: string }
            details:
              type: array
              items:
                type: object
                required: [field, issue]
                properties:
                  field: { type: string }
                  issue: { type: string }
  responses:
    Error:
      description: Error
      content:
        application/json:
          schema: { $ref: "#/components/schemas/Error" }
```
