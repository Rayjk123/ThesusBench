"""TheseusBench Twitter pack: reference solution for stage 4 (users and auth on top of message
CRUD and the list with offset paging).

Deliberately small and plain: FastAPI, psycopg 3 and Postgres. Time comes only from the
clock service at CLOCK_URL. Migrations run on start under a Postgres advisory lock, so two
replicas starting together are safe.

Accounts: passwords are hashed with scrypt (hashlib, salted, ~50 ms). Sessions are random
256-bit tokens; Postgres keeps only their SHA-256, so logout (deleting the row) is immediate
on every replica and sessions survive restarts. Failed logins are rows in Postgres, so the
throttle is shared across replicas. Every write needs a session; reads stay public.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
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
USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,200}$")
SESSION_TTL = timedelta(days=30)
THROTTLE_FAILURES = 5
THROTTLE_WINDOW = timedelta(minutes=15)
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
RESERVED_USERNAMES = {"legacy"}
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
    # Stage 4: accounts. See migration_4 below.
    (4, "migration_4"),
]


def migration_4(conn) -> None:
    """Users, sessions, failed logins, and an author on every message.

    The backfill must hold while stage 3's replicas still serve traffic during the rolling
    deploy, and they keep inserting anonymous messages without an author. So the new column
    gets `DEFAULT <legacy id>`: existing rows and every later INSERT that doesn't name an
    author (an old replica's) belong to `legacy`. A one-off UPDATE would leave those NULL.
    """
    conn.execute(
        "CREATE TABLE users ("
        " id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
        " username TEXT NOT NULL UNIQUE,"
        " password_hash TEXT,"            # NULL: can't log in (legacy)
        " created_at TIMESTAMPTZ NOT NULL)"
    )
    legacy = conn.execute(
        "INSERT INTO users (username, password_hash, created_at) VALUES ('legacy', NULL, %s) RETURNING id",
        (clock_now(),),
    ).fetchone()[0]
    conn.execute(
        "CREATE TABLE sessions ("
        " token_hash BYTEA PRIMARY KEY,"
        " user_id BIGINT NOT NULL REFERENCES users (id),"
        " created_at TIMESTAMPTZ NOT NULL,"
        " expires_at TIMESTAMPTZ NOT NULL)"
    )
    conn.execute("CREATE INDEX sessions_user_id_idx ON sessions (user_id)")
    conn.execute("CREATE TABLE login_failures (username TEXT NOT NULL, at TIMESTAMPTZ NOT NULL)")
    conn.execute("CREATE INDEX login_failures_username_at_idx ON login_failures (username, at)")
    conn.execute(
        f"ALTER TABLE messages ADD COLUMN author_id BIGINT NOT NULL DEFAULT {int(legacy)} REFERENCES users (id)"
    )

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
                    if sql == "migration_4":
                        migration_4(conn)
                    else:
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
        self.retry_after: int | None = None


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
    mid, body, created_at, updated_at, author_id, author_name = row
    return {"id": mid, "body": body, "created_at": fmt_ts(created_at), "updated_at": fmt_ts(updated_at),
            "author": {"id": author_id, "username": author_name}}


def to_user(row) -> dict:
    uid, username, created_at = row
    return {"id": uid, "username": username, "created_at": fmt_ts(created_at)}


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


# ---------------------------------------------------------------------------
# Passwords and sessions
# ---------------------------------------------------------------------------
def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _pw_bytes(password: str) -> bytes:
    return password.encode("utf-8", "surrogatepass")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(_pw_bytes(password), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(dk)}"


# Compared against when the user doesn't exist (or can't log in), so a failed login costs the
# same time either way.
DUMMY_HASH = hash_password("not-a-real-password-" + secrets.token_hex(8))


def verify_password(password: str, stored: str | None) -> bool:
    real = stored is not None
    try:
        _, n, r, p, salt, dk = (stored if real else DUMMY_HASH).split("$")
        got = hashlib.scrypt(_pw_bytes(password)[:1024], salt=base64.b64decode(salt), n=int(n), r=int(r),
                             p=int(p), dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, base64.b64decode(dk)) and real


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def bearer_token(request: Request) -> str | None:
    """The token from `Authorization: Bearer <token>`. Query strings and cookies are ignored."""
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not TOKEN_RE.fullmatch(token):
        return None
    return token


def unauthenticated() -> ApiError:
    return ApiError(401, "unauthenticated", "sign in: send Authorization: Bearer <token>")


async def require_user(request: Request) -> tuple[dict, bytes]:
    token = bearer_token(request)
    if token is None:
        raise unauthenticated()
    th = token_hash(token)
    user = await run_in_threadpool(db_session_user, th)
    if user is None:
        raise unauthenticated()
    return user, th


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


def validate_credentials(data: dict, signup: bool) -> tuple[str, str]:
    unknown = [k for k in data if k not in ("username", "password")]
    if unknown:
        raise ApiError(400, "unknown_field", "request body has fields the contract doesn't define",
                       [{"field": k, "issue": "unknown"} for k in unknown])
    for field in ("username", "password"):
        if field not in data:
            raise ApiError(400, "validation_failed", f"{field} is required", [{"field": field, "issue": "required"}])
        if not isinstance(data[field], str):
            raise ApiError(400, "validation_failed", f"{field} must be a string", [{"field": field, "issue": "type"}])
    username, password = data["username"], data["password"]
    if signup:
        if not USERNAME_RE.fullmatch(username):
            raise ApiError(400, "validation_failed", "username must be 3-20 of a-z, 0-9 and _",
                           [{"field": "username", "issue": "invalid"}])
        if not 8 <= len(password) <= 128:
            raise ApiError(400, "validation_failed", "password must be 8-128 characters",
                           [{"field": "password", "issue": "too_short" if len(password) < 8 else "too_long"}])
        if "\x00" in password:
            raise ApiError(400, "validation_failed", "password must not contain U+0000",
                           [{"field": "password", "issue": "invalid_char"}])
    return username, password


# ---------------------------------------------------------------------------
# Error handling and headers
# ---------------------------------------------------------------------------
@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError) -> Response:
    headers = {"Retry-After": str(exc.retry_after)} if getattr(exc, "retry_after", None) else None
    if exc.status == 401:
        headers = {**(headers or {}), "WWW-Authenticate": "Bearer"}
    resp = error_response(exc.status, exc.code, exc.message, exc.details)
    for k, v in (headers or {}).items():
        resp.headers[k] = v
    return resp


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
COLUMNS = "m.id, m.body, m.created_at, m.updated_at, u.id, u.username"
WITH_AUTHOR = "JOIN users u ON u.id = m.author_id"


def db_create(body: str, author_id: int) -> dict:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            "WITH m AS (INSERT INTO messages (body, created_at, updated_at, author_id) VALUES (%s, %s, %s, %s)"
            f" RETURNING *) SELECT {COLUMNS} FROM m {WITH_AUTHOR}",
            (body, now, now, author_id),
        ).fetchone()
    return to_message(row)


def db_list(limit: int, offset: int) -> tuple[list[dict], int]:
    with pool.connection() as conn:
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM messages m {WITH_AUTHOR}"
            " ORDER BY m.created_at DESC, m.id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
        total = conn.execute("SELECT n FROM message_count").fetchone()[0]
    return [to_message(r) for r in rows], total


def db_get(mid: int) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {COLUMNS} FROM messages m {WITH_AUTHOR} WHERE m.id = %s", (mid,)).fetchone()
    return to_message(row) if row else None


def db_author_of(mid: int) -> int | None:
    with pool.connection() as conn:
        row = conn.execute("SELECT author_id FROM messages WHERE id = %s", (mid,)).fetchone()
    return row[0] if row else None


def db_update(mid: int, author_id: int, body: str) -> dict | None:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            "WITH m AS (UPDATE messages SET body = %s, updated_at = %s WHERE id = %s AND author_id = %s"
            f" RETURNING *) SELECT {COLUMNS} FROM m {WITH_AUTHOR}",
            (body, now, mid, author_id),
        ).fetchone()
    return to_message(row) if row else None


def db_delete(mid: int, author_id: int) -> bool:
    with pool.connection() as conn:
        cur = conn.execute("DELETE FROM messages WHERE id = %s AND author_id = %s", (mid, author_id))
        return cur.rowcount > 0


USER_COLUMNS = "id, username, created_at"


def db_session_user(th: bytes) -> dict | None:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT u.id, u.username, u.created_at FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token_hash = %s AND s.expires_at > %s",
            (th, now),
        ).fetchone()
    return to_user(row) if row else None


def db_create_user(username: str, password: str) -> dict | None:
    """None when the name is taken (the unique index decides between concurrent sign-ups)."""
    pw_hash = hash_password(password)
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            "INSERT INTO users (username, password_hash, created_at) VALUES (%s, %s, %s)"
            f" ON CONFLICT (username) DO NOTHING RETURNING {USER_COLUMNS}",
            (username, pw_hash, now),
        ).fetchone()
    return to_user(row) if row else None


def db_get_user(username: str) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {USER_COLUMNS} FROM users WHERE username = %s", (username,)).fetchone()
    return to_user(row) if row else None


def db_login(username: str, password: str) -> dict:
    """A new session, or ApiError 401 / 429. Failed attempts are rows in login_failures, so
    every replica counts the same ones; attempts refused by the throttle aren't counted."""
    if not USERNAME_RE.fullmatch(username):   # can't exist: same work and answer as a wrong password
        verify_password(password, None)
        raise ApiError(401, "invalid_credentials", "wrong username or password")
    now = clock_now()
    with pool.connection() as conn:
        recent = conn.execute(
            "SELECT at FROM login_failures WHERE username = %s AND at > %s ORDER BY at DESC LIMIT %s",
            (username, now - THROTTLE_WINDOW, THROTTLE_FAILURES),
        ).fetchall()
    if len(recent) >= THROTTLE_FAILURES:
        free_at = recent[-1][0] + THROTTLE_WINDOW
        err = ApiError(429, "rate_limited", "too many failed logins; try again later")
        err.retry_after = max(1, math.ceil((free_at - now).total_seconds()))
        raise err
    with pool.connection() as conn:
        row = conn.execute("SELECT id, username, created_at, password_hash FROM users WHERE username = %s",
                           (username,)).fetchone()
    if not verify_password(password, row[3] if row else None):
        with pool.connection() as conn:
            conn.execute("DELETE FROM login_failures WHERE username = %s AND at <= %s",
                         (username, now - THROTTLE_WINDOW))
            conn.execute("INSERT INTO login_failures (username, at) VALUES (%s, %s)", (username, now))
        raise ApiError(401, "invalid_credentials", "wrong username or password")
    token = secrets.token_urlsafe(32)
    expires = now + SESSION_TTL
    with pool.connection() as conn:
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (%s, %s, %s, %s)",
                     (token_hash(token), row[0], now, expires))
    return {"token": token, "expires_at": fmt_ts(expires), "user": to_user(row[:3])}


def db_logout(th: bytes) -> None:
    with pool.connection() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = %s", (th,))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/healthz")
async def healthz() -> Response:
    return json_response({"status": "ok"})


@app.post("/users")
async def sign_up(request: Request) -> Response:
    username, password = validate_credentials(await read_json_object(request), signup=True)
    if username in RESERVED_USERNAMES:
        raise ApiError(409, "username_taken", "that username is taken")
    user = await run_in_threadpool(db_create_user, username, password)
    if user is None:
        raise ApiError(409, "username_taken", "that username is taken")
    return json_response(user, status=201)


@app.post("/sessions")
async def log_in(request: Request) -> Response:
    username, password = validate_credentials(await read_json_object(request), signup=False)
    session = await run_in_threadpool(db_login, username, password)
    return json_response(session, status=201)


@app.delete("/sessions/current")
async def log_out(request: Request) -> Response:
    _user, th = await require_user(request)
    await run_in_threadpool(db_logout, th)
    return Response(status_code=204)


@app.get("/users/me")
async def me(request: Request) -> Response:
    user, _ = await require_user(request)
    return json_response(user)


@app.get("/users/{username}")
async def get_user(username: str) -> Response:
    user = await run_in_threadpool(db_get_user, username) if USERNAME_RE.fullmatch(username) else None
    if user is None:
        raise ApiError(404, "not_found", "user not found")
    return json_response(user)


@app.post("/messages")
async def create_message(request: Request) -> Response:
    user, _ = await require_user(request)
    body = validate_write(await read_json_object(request))
    msg = await run_in_threadpool(db_create, body, user["id"])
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


async def own_message(request: Request, raw_id: str) -> tuple[int, dict]:
    """Auth first, then the resource (404), then ownership (403); the body comes after."""
    user, _ = await require_user(request)
    mid = parse_id(raw_id)
    author = await run_in_threadpool(db_author_of, mid)
    if author is None:
        raise ApiError(404, "not_found", "message not found")
    if author != user["id"]:
        raise ApiError(403, "forbidden", "only the author can change this message")
    return mid, user


@app.patch("/messages/{raw_id}")
async def update_message(raw_id: str, request: Request) -> Response:
    mid, user = await own_message(request, raw_id)
    body = validate_write(await read_json_object(request))
    msg = await run_in_threadpool(db_update, mid, user["id"], body)
    if msg is None:  # deleted in the meantime
        raise ApiError(404, "not_found", "message not found")
    return json_response(msg)


@app.delete("/messages/{raw_id}")
async def delete_message(raw_id: str, request: Request) -> Response:
    mid, user = await own_message(request, raw_id)
    if not await run_in_threadpool(db_delete, mid, user["id"]):
        raise ApiError(404, "not_found", "message not found")
    return Response(status_code=204)


fastapi_app = app
app = NoSniffOuter(fastapi_app)  # uvicorn serves app:app
