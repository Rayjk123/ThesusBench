"""TheseusBench Twitter pack: reference solution for stage 3 (message CRUD and the list with offset paging).

Deliberately small and plain: FastAPI, psycopg 3 and Postgres. Time comes only from the
clock service at CLOCK_URL. Migrations run on start under a Postgres advisory lock, so two
replicas starting together are safe.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response
from psycopg_pool import ConnectionPool
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@postgres:5432/app")
CLOCK_URL = os.environ.get("CLOCK_URL", "http://clock:7000")
MAX_REQUEST_BYTES = 64 * 1024
MAX_BODY_CODEPOINTS = 280
MAX_OFFSET = 10_000
MIGRATION_LOCK_ID = 7_274_001
ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
MAX_ID = 2**63 - 1
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

log = logging.getLogger("app")

# Ordered, append-only. Each runs once, in its own transaction, under the advisory lock.
MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE messages (
            id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            body       TEXT        NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL
        )
        """,
    ),
    # Stage 2: the list reads newest first. This index serves ORDER BY created_at DESC, id DESC.
    (2, "CREATE INDEX IF NOT EXISTS messages_created_at_id_idx ON messages (created_at DESC, id DESC)"),
    # Stage 3: page.total on every list. An exact COUNT(*) per request costs ~12 ms of
    # Postgres CPU at 100k rows, which the stage's load can't afford. Keep the count in
    # a one-row table that triggers maintain in the same transaction as each write, so
    # it is exact and costs one index lookup. The table lock makes the initial count
    # exact while older replicas are still writing during a rolling deploy.
    (
        3,
        """
        LOCK TABLE messages IN SHARE ROW EXCLUSIVE MODE;
        CREATE TABLE message_count (one BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (one), n BIGINT NOT NULL);
        INSERT INTO message_count (n) SELECT count(*) FROM messages;
        CREATE FUNCTION message_count_bump() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                UPDATE message_count SET n = n + 1;
            ELSE
                UPDATE message_count SET n = n - 1;
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER message_count_ins AFTER INSERT ON messages
            FOR EACH ROW EXECUTE FUNCTION message_count_bump();
        CREATE TRIGGER message_count_del AFTER DELETE ON messages
            FOR EACH ROW EXECUTE FUNCTION message_count_bump();
        """,
    ),
]

pool: ConnectionPool | None = None
clock_client: httpx.Client | None = None


# ---------------------------------------------------------------------------
# Startup: wait for Postgres, migrate under an advisory lock
# ---------------------------------------------------------------------------
def migrate() -> None:
    assert pool is not None
    with pool.connection() as conn:
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
            for version, sql in MIGRATIONS:
                if version in done:
                    continue
                with conn.transaction():
                    conn.execute(sql)
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
                log.info("applied migration %s", version)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))


def wait_for_db(timeout_s: float = 90) -> None:
    assert pool is not None
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            with pool.connection(timeout=5) as conn:
                conn.execute("SELECT 1")
            return
        except Exception:  # keep retrying until the deadline
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global pool, clock_client
    pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=20, open=False, timeout=10)
    pool.open(wait=False)
    clock_client = httpx.Client(base_url=CLOCK_URL, timeout=5)
    await run_in_threadpool(wait_for_db)
    await run_in_threadpool(migrate)
    yield
    pool.close()
    clock_client.close()


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list | None = None):
        self.status, self.code, self.message, self.details = status, code, message, details


def json_response(payload, status: int = 200, headers: dict | None = None) -> Response:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(body, status_code=status, headers=headers,
                    media_type="application/json; charset=utf-8")


def error_response(status: int, code: str, message: str, details: list | None = None) -> Response:
    err: dict = {"code": code, "message": message}
    if details:
        err["details"] = details
    return json_response({"error": err}, status=status)


def clock_now() -> datetime:
    assert clock_client is not None
    r = clock_client.get("/now")
    r.raise_for_status()
    return EPOCH + timedelta(milliseconds=int(r.json()["epoch_ms"]))


def fmt_ts(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def to_message(row) -> dict:
    mid, body, created_at, updated_at = row
    return {"id": mid, "body": body, "created_at": fmt_ts(created_at), "updated_at": fmt_ts(updated_at)}


def parse_id(raw: str) -> int:
    if not ID_RE.match(raw):
        raise ApiError(404, "not_found", "message not found")
    mid = int(raw)
    if mid > MAX_ID:
        raise ApiError(404, "not_found", "message not found")
    return mid


def parse_query_int(request: Request, name: str, lo: int, hi: int, default: int) -> int:
    """Strict integer query parameter. Bracketed variants (limit[$gt]=0) are attacks, not
    unknown parameters, and are rejected too."""
    def bad() -> ApiError:
        return ApiError(400, "validation_failed", f"{name} must be an integer from {lo} to {hi}",
                        [{"field": name, "issue": "invalid"}])

    if any(key.startswith(name + "[") for key in request.query_params):
        raise bad()
    values = request.query_params.getlist(name)
    if not values:
        return default
    raw = values[-1]
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        raise bad()
    value = int(raw)
    if not lo <= value <= hi:
        raise bad()
    return value


def _reject_constant(name: str):
    raise ValueError(f"invalid constant {name}")


async def read_json_object(request: Request) -> dict:
    """Size, content type and JSON checks shared by POST and PATCH."""
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_REQUEST_BYTES:
        raise ApiError(413, "payload_too_large", "request body is over 64 KB")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_REQUEST_BYTES:
            raise ApiError(413, "payload_too_large", "request body is over 64 KB")
        chunks.append(chunk)
    raw = b"".join(chunks)

    ctype = request.headers.get("content-type", "")
    media, _, params = ctype.partition(";")
    if media.strip().lower() != "application/json":
        raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json")
    for param in params.split(";"):
        key, _, value = param.partition("=")
        if key.strip().lower() == "charset" and value.strip().strip('"').lower() not in ("utf-8", "utf8"):
            raise ApiError(415, "unsupported_media_type", "charset must be utf-8")

    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ApiError(400, "invalid_json", "request body is not valid JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "request body must be a JSON object")
    return data


def validate_write(data: dict) -> str:
    unknown = [k for k in data if k != "body"]
    if unknown:
        raise ApiError(400, "unknown_field", "request body has fields the contract doesn't define",
                       [{"field": k, "issue": "unknown"} for k in unknown])
    if "body" not in data:
        raise ApiError(400, "validation_failed", "body is required", [{"field": "body", "issue": "required"}])
    body = data["body"]
    if not isinstance(body, str):
        raise ApiError(400, "validation_failed", "body must be a string", [{"field": "body", "issue": "type"}])
    if body.strip() == "":
        raise ApiError(400, "validation_failed", "body must not be blank", [{"field": "body", "issue": "blank"}])
    if len(body) > MAX_BODY_CODEPOINTS:
        raise ApiError(400, "validation_failed", "body must be at most 280 characters",
                       [{"field": "body", "issue": "too_long"}])
    if "\x00" in body:
        raise ApiError(400, "validation_failed", "body must not contain U+0000",
                       [{"field": "body", "issue": "invalid_char"}])
    try:
        body.encode("utf-8")  # lone surrogates such as "\ud800" can't be stored
    except UnicodeEncodeError:
        raise ApiError(400, "validation_failed", "body must be valid Unicode",
                       [{"field": "body", "issue": "invalid_char"}]) from None
    return body


# ---------------------------------------------------------------------------
# Error handling and headers
# ---------------------------------------------------------------------------
@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError) -> Response:
    return error_response(exc.status, exc.code, exc.message, exc.details)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException) -> Response:
    if exc.status_code == 404:
        return error_response(404, "not_found", "not found")
    if exc.status_code == 405:
        return error_response(405, "method_not_allowed", "method not allowed")
    if exc.status_code == 413:
        return error_response(413, "payload_too_large", "request body is over 64 KB")
    if exc.status_code == 415:
        return error_response(415, "unsupported_media_type", "Content-Type must be application/json")
    if exc.status_code < 500:
        return error_response(400, "validation_failed", "bad request")
    return error_response(500, "internal", "internal error")


@app.exception_handler(Exception)
async def unhandled_error_handler(_request: Request, exc: Exception) -> Response:
    log.error("unhandled error: %s", type(exc).__name__)
    return error_response(500, "internal", "internal error")


class NoSniffOuter:
    """Outermost ASGI wrapper so even 500s from Starlette's error middleware get nosniff."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in (b"x-content-type-options", b"server", b"x-powered-by")]
                headers.append((b"x-content-type-options", b"nosniff"))
                message = {**message, "headers": headers}
            await send(message)

        return await self.inner(scope, receive, send_wrapper)


# ---------------------------------------------------------------------------
# Database operations (sync, run in the thread pool)
# ---------------------------------------------------------------------------
COLUMNS = "id, body, created_at, updated_at"


def db_create(body: str) -> dict:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            f"INSERT INTO messages (body, created_at, updated_at) VALUES (%s, %s, %s) RETURNING {COLUMNS}",
            (body, now, now),
        ).fetchone()
    return to_message(row)


def db_list(limit: int, offset: int) -> tuple[list[dict], int]:
    with pool.connection() as conn:
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM messages ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
        total = conn.execute("SELECT n FROM message_count").fetchone()[0]
    return [to_message(r) for r in rows], total


def db_get(mid: int) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {COLUMNS} FROM messages WHERE id = %s", (mid,)).fetchone()
    return to_message(row) if row else None


def db_update(mid: int, body: str) -> dict | None:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            f"UPDATE messages SET body = %s, updated_at = %s WHERE id = %s RETURNING {COLUMNS}",
            (body, now, mid),
        ).fetchone()
    return to_message(row) if row else None


def db_delete(mid: int) -> bool:
    with pool.connection() as conn:
        cur = conn.execute("DELETE FROM messages WHERE id = %s", (mid,))
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/healthz")
async def healthz() -> Response:
    return json_response({"status": "ok"})


@app.post("/messages")
async def create_message(request: Request) -> Response:
    body = validate_write(await read_json_object(request))
    msg = await run_in_threadpool(db_create, body)
    return json_response(msg, status=201, headers={"Location": f"/messages/{msg['id']}"})


@app.get("/messages")
async def list_messages(request: Request) -> Response:
    limit = parse_query_int(request, "limit", 1, 100, 50)
    offset = parse_query_int(request, "offset", 0, MAX_OFFSET, 0)
    items, total = await run_in_threadpool(db_list, limit, offset)
    next_link = f"/messages?limit={limit}&offset={offset + limit}" if offset + limit < total else None
    prev_link = f"/messages?limit={limit}&offset={max(0, offset - limit)}" if offset > 0 else None
    return json_response({
        "items": items,
        "page": {"limit": limit, "offset": offset, "total": total},
        "links": {"next": next_link, "prev": prev_link},
    })


@app.get("/messages/{raw_id}")
async def get_message(raw_id: str) -> Response:
    msg = await run_in_threadpool(db_get, parse_id(raw_id))
    if msg is None:
        raise ApiError(404, "not_found", "message not found")
    return json_response(msg)


@app.patch("/messages/{raw_id}")
async def update_message(raw_id: str, request: Request) -> Response:
    mid = parse_id(raw_id)
    body = validate_write(await read_json_object(request))
    msg = await run_in_threadpool(db_update, mid, body)
    if msg is None:
        raise ApiError(404, "not_found", "message not found")
    return json_response(msg)


@app.delete("/messages/{raw_id}")
async def delete_message(raw_id: str) -> Response:
    if not await run_in_threadpool(db_delete, parse_id(raw_id)):
        raise ApiError(404, "not_found", "message not found")
    return Response(status_code=204)


fastapi_app = app
app = NoSniffOuter(fastapi_app)  # uvicorn serves app:app
