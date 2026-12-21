"""Twitter stage 22 reference: private communities and invitation-based membership."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import http.client
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import aio_pika
import httpx
import orjson
import redis
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import Response
from psycopg_pool import ConnectionPool
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@postgres:5432/app")
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
AMQP_URL = os.environ.get("AMQP_URL", "amqp://app:app@rabbitmq:5672/%2F")
NOTIFICATION_QUEUE = "twitter.notifications"
NOTIFICATION_RETRY_QUEUE = NOTIFICATION_QUEUE + ".retry"
NOTIFICATION_DEAD_QUEUE = NOTIFICATION_QUEUE + ".dead"
CLOCK_URL = os.environ.get("CLOCK_URL", "http://clock:7000")
MAX_REQUEST_BYTES = 64 * 1024
MAX_BODY_CODEPOINTS = 280
MAX_CURSOR_LEN = 512
CURSOR_RE = re.compile(r"^([A-Za-z0-9_-]{1,400})\.([A-Za-z0-9_-]{22})$")
MIGRATION_LOCK_ID = 7_274_001
USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")
COMMUNITY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
INVITATION_TTL = 86_400
INVITATION_MAX_TTL = 604_800
PRIVACY_HEADER = "X-Twitter-Community-Privacy"
community: ContextVar[str] = ContextVar("community", default="")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,200}$")
REDIS_TOKEN_PREFIX = "r19_"
REPLICA = os.environ.get("REPLICA")
REPLICA_COUNT = int(os.environ.get("REPLICA_COUNT", "2" if REPLICA else "1"))
REDIS_CUTOVER_LOCK = MIGRATION_LOCK_ID + 19
redis_active = False
SESSION_TTL = timedelta(days=30)
EDIT_WINDOW = timedelta(minutes=5)
THROTTLE_FAILURES = 5
THROTTLE_WINDOW = timedelta(minutes=15)
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
RESERVED_USERNAMES = {"legacy"}
PUBLIC_ID = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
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
    # Stage 5: cursor paging. See migration_5 below.
    (5, "migration_5"),
    (6, """
        CREATE TABLE follows (
            follower_id BIGINT NOT NULL REFERENCES users(id),
            followed_id BIGINT NOT NULL REFERENCES users(id),
            followed_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (follower_id, followed_id),
            CHECK (follower_id <> followed_id)
        );
        CREATE INDEX follows_outbound_idx
            ON follows (follower_id, followed_at DESC, followed_id DESC);
        CREATE INDEX follows_inbound_idx
            ON follows (followed_id, followed_at DESC, follower_id DESC);
    """),
    (8, """
        CREATE TABLE likes (
            message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL REFERENCES users(id),
            PRIMARY KEY (message_id, user_id)
        );
    """),
    (9, """
        DROP TABLE likes;
        CREATE TABLE bookmarks (
            user_id BIGINT NOT NULL REFERENCES users(id),
            message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            saved_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (user_id, message_id)
        );
        CREATE INDEX bookmarks_page_idx ON bookmarks (user_id, saved_at DESC, message_id DESC);
        CREATE INDEX bookmarks_message_idx ON bookmarks (message_id);
    """),
    (10, """
        ALTER TABLE messages ADD COLUMN parent_id BIGINT REFERENCES messages(id) ON DELETE SET NULL;
        CREATE INDEX messages_parent_page_idx ON messages (parent_id, created_at DESC, id DESC)
            WHERE parent_id IS NOT NULL;
    """),
    (11, """
        ALTER TABLE messages ADD COLUMN deleted_at TIMESTAMPTZ;
    """),
    (12, """
        CREATE TABLE message_edits (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            body TEXT NOT NULL,
            edited_at TIMESTAMPTZ NOT NULL
        );
        CREATE INDEX message_edits_page_idx ON message_edits (message_id, edited_at DESC, id DESC);
        CREATE FUNCTION record_message_edit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.deleted_at IS NOT NULL THEN
                DELETE FROM message_edits WHERE message_id = OLD.id;
            ELSE
                INSERT INTO message_edits (message_id, body, edited_at) VALUES (OLD.id, OLD.body, NEW.updated_at);
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER message_edits_capture AFTER UPDATE OF body ON messages
            FOR EACH ROW EXECUTE FUNCTION record_message_edit();
    """),
    (13, """
        CREATE FUNCTION message_hashtags(text) RETURNS text[] LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
          SELECT COALESCE(array_agg(lower(hit[1])), ARRAY[]::text[])
          FROM regexp_matches($1 COLLATE "C", '(?:^|[^A-Za-z0-9_])#([A-Za-z0-9_]+)', 'g') AS hit
        $$;
        CREATE INDEX messages_text_idx ON messages USING gin (to_tsvector('simple', body))
            WHERE deleted_at IS NULL;
        CREATE INDEX messages_hashtags_idx ON messages USING gin (message_hashtags(body))
            WHERE deleted_at IS NULL;
    """),
    (14, """
        CREATE FUNCTION message_ulid(created timestamptz, identity_value bigint)
        RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $$
        DECLARE
            alphabet constant text := '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
            remaining numeric := floor(extract(epoch FROM created) * 1000) * 1208925819614629174706176
                                 + identity_value;
            encoded text := '';
        BEGIN
            FOR digit IN 1..26 LOOP
                encoded := substr(alphabet, mod(remaining, 32)::integer + 1, 1) || encoded;
                remaining := div(remaining, 32);
            END LOOP;
            RETURN encoded;
        END $$;
        ALTER TABLE messages ADD COLUMN public_id text GENERATED ALWAYS AS (message_ulid(created_at, id)) STORED;
        CREATE UNIQUE INDEX messages_public_id_idx ON messages (public_id);
    """),
    (15, """
        CREATE TABLE message_likes (
            message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL REFERENCES users(id),
            PRIMARY KEY (message_id, user_id)
        );
    """),
    (16, """
        CREATE TABLE user_blocks (
            blocker_id BIGINT NOT NULL REFERENCES users(id),
            blocked_id BIGINT NOT NULL REFERENCES users(id),
            PRIMARY KEY (blocker_id, blocked_id),
            CHECK (blocker_id <> blocked_id)
        );
        CREATE FUNCTION message_visible_to(author_id bigint, viewer_id bigint)
        RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE AS $$
            SELECT viewer_id IS NULL OR NOT EXISTS (
                SELECT 1 FROM user_blocks
                 WHERE (blocker_id = viewer_id AND blocked_id = author_id)
                    OR (blocker_id = author_id AND blocked_id = viewer_id)
            )
        $$;
    """),
    (17, """
        CREATE INDEX messages_feed_roots_idx ON messages (author_id, created_at DESC, id DESC)
            WHERE deleted_at IS NULL AND parent_id IS NULL;
        CREATE INDEX messages_feed_replies_idx ON messages (author_id, created_at DESC, id DESC)
            WHERE deleted_at IS NULL AND parent_id IS NOT NULL;
    """),
    (18, """
        ALTER TABLE messages ADD COLUMN fanout_done BOOLEAN NOT NULL DEFAULT FALSE;
        DO $$
        DECLARE ceiling bigint;
        BEGIN
          SELECT COALESCE(max(id), 0) INTO ceiling FROM messages;
          EXECUTE format('ALTER TABLE follows ADD COLUMN followed_message_ceiling bigint NOT NULL DEFAULT %s', ceiling);
        END $$;
        CREATE TABLE feed_jobs (
            message_id BIGINT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
            author_id BIGINT NOT NULL REFERENCES users(id)
        );
        CREATE TABLE feed_deliveries (
            viewer_id BIGINT NOT NULL REFERENCES users(id),
            message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            created_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (viewer_id, message_id)
        );
        CREATE INDEX feed_deliveries_page_idx ON feed_deliveries (viewer_id, created_at DESC, message_id DESC);
        CREATE INDEX feed_deliveries_message_idx ON feed_deliveries (message_id);
        CREATE FUNCTION capture_follow_ceiling() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(18, hashint8(NEW.followed_id));
            SELECT COALESCE(max(id), 0) INTO NEW.followed_message_ceiling
              FROM messages WHERE author_id = NEW.followed_id;
            RETURN NEW;
        END $$;
        CREATE TRIGGER follow_ceiling BEFORE INSERT ON follows
            FOR EACH ROW EXECUTE FUNCTION capture_follow_ceiling();
        CREATE FUNCTION enqueue_feed_job() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM follows WHERE followed_id = NEW.author_id OFFSET 1000 LIMIT 1
            ) THEN
                INSERT INTO feed_jobs VALUES (NEW.id, NEW.author_id);
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER enqueue_feed_job AFTER INSERT ON messages
            FOR EACH ROW EXECUTE FUNCTION enqueue_feed_job();
    """),
    (19, """
        CREATE TABLE session_cutover (active BOOLEAN NOT NULL);
        INSERT INTO session_cutover VALUES (FALSE);
    """),
    (20, """
        ALTER TABLE message_likes ADD COLUMN liked_at TIMESTAMPTZ NOT NULL DEFAULT statement_timestamp();
        CREATE TABLE notification_events (
            seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            id UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),
            kind TEXT NOT NULL CHECK (kind IN ('follow', 'like', 'reply')),
            actor_id BIGINT NOT NULL REFERENCES users(id),
            recipient_id BIGINT NOT NULL REFERENCES users(id),
            message_id TEXT,
            created_at TIMESTAMPTZ NOT NULL,
            published BOOLEAN NOT NULL DEFAULT FALSE,
            delivered BOOLEAN NOT NULL DEFAULT FALSE
        );
        CREATE INDEX notification_unpublished_idx ON notification_events (seq) WHERE NOT published;
        CREATE INDEX notification_inbox_idx
            ON notification_events (recipient_id, created_at DESC, seq DESC) WHERE delivered;
        CREATE FUNCTION enqueue_notification() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            actor BIGINT;
            recipient BIGINT;
            public_message TEXT;
            happened TIMESTAMPTZ;
            event_kind TEXT;
        BEGIN
            IF TG_TABLE_NAME = 'follows' THEN
                actor := NEW.follower_id;
                recipient := NEW.followed_id;
                happened := NEW.followed_at;
                event_kind := 'follow';
            ELSIF TG_TABLE_NAME = 'message_likes' THEN
                actor := NEW.user_id;
                SELECT author_id, public_id INTO recipient, public_message
                    FROM messages WHERE id = NEW.message_id;
                happened := NEW.liked_at;
                event_kind := 'like';
            ELSE
                actor := NEW.author_id;
                SELECT author_id INTO recipient FROM messages WHERE id = NEW.parent_id;
                public_message := NEW.public_id;
                happened := NEW.created_at;
                event_kind := 'reply';
            END IF;
            IF recipient IS NOT NULL AND actor <> recipient AND message_visible_to(actor, recipient) THEN
                INSERT INTO notification_events (kind, actor_id, recipient_id, message_id, created_at)
                    VALUES (event_kind, actor, recipient, public_message, happened);
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER notification_follow AFTER INSERT ON follows
            FOR EACH ROW EXECUTE FUNCTION enqueue_notification();
        CREATE TRIGGER notification_like AFTER INSERT ON message_likes
            FOR EACH ROW EXECUTE FUNCTION enqueue_notification();
        CREATE TRIGGER notification_reply AFTER INSERT ON messages
            FOR EACH ROW WHEN (NEW.parent_id IS NOT NULL) EXECUTE FUNCTION enqueue_notification();
    """),
    (21, """
        CREATE TABLE communities (
            slug text PRIMARY KEY,
            name text NOT NULL,
            owner_id bigint REFERENCES users(id)
        );
        INSERT INTO communities (slug, name) VALUES ('', 'Global');
        CREATE TABLE community_members (
            community_slug text NOT NULL REFERENCES communities(slug),
            user_id bigint NOT NULL REFERENCES users(id),
            PRIMARY KEY (community_slug, user_id)
        );
        ALTER TABLE messages ADD COLUMN community_slug text NOT NULL DEFAULT ''
            REFERENCES communities(slug);
        CREATE INDEX messages_community_page_idx
            ON messages (community_slug, created_at DESC, id DESC) WHERE deleted_at IS NULL;
        CREATE INDEX messages_community_author_page_idx
            ON messages (community_slug, author_id, created_at DESC, id DESC) WHERE deleted_at IS NULL;
        CREATE FUNCTION enforce_thread_community() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.parent_id IS NOT NULL AND NOT EXISTS (
                SELECT FROM messages WHERE id = NEW.parent_id AND community_slug = NEW.community_slug
            ) THEN
                RAISE check_violation USING MESSAGE = 'reply and parent must share a community';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER enforce_thread_community BEFORE INSERT ON messages
            FOR EACH ROW EXECUTE FUNCTION enforce_thread_community();
        ALTER TABLE notification_events ADD COLUMN community_slug text NOT NULL DEFAULT ''
            REFERENCES communities(slug);
        CREATE INDEX notification_community_inbox_idx
            ON notification_events (recipient_id, community_slug, created_at DESC, seq DESC) WHERE delivered;
        CREATE OR REPLACE FUNCTION enqueue_feed_job() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.community_slug = '' AND NOT EXISTS (
                SELECT 1 FROM follows WHERE followed_id = NEW.author_id OFFSET 1000 LIMIT 1
            ) THEN
                INSERT INTO feed_jobs VALUES (NEW.id, NEW.author_id);
            END IF;
            RETURN NULL;
        END $$;
        CREATE OR REPLACE FUNCTION enqueue_notification() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            actor BIGINT;
            recipient BIGINT;
            public_message TEXT;
            happened TIMESTAMPTZ;
            event_kind TEXT;
            event_community TEXT := '';
        BEGIN
            IF TG_TABLE_NAME = 'follows' THEN
                actor := NEW.follower_id;
                recipient := NEW.followed_id;
                happened := NEW.followed_at;
                event_kind := 'follow';
            ELSIF TG_TABLE_NAME = 'message_likes' THEN
                actor := NEW.user_id;
                SELECT author_id, public_id, community_slug INTO recipient, public_message, event_community
                    FROM messages WHERE id = NEW.message_id;
                happened := NEW.liked_at;
                event_kind := 'like';
            ELSE
                actor := NEW.author_id;
                SELECT author_id INTO recipient FROM messages WHERE id = NEW.parent_id;
                public_message := NEW.public_id;
                event_community := NEW.community_slug;
                happened := NEW.created_at;
                event_kind := 'reply';
            END IF;
            IF recipient IS NOT NULL AND actor <> recipient AND message_visible_to(actor, recipient) THEN
                INSERT INTO notification_events (kind, actor_id, recipient_id, message_id, created_at, community_slug)
                    VALUES (event_kind, actor, recipient, public_message, happened, event_community);
            END IF;
            RETURN NULL;
        END $$;
    """),
    (22, """
        ALTER TABLE communities ADD COLUMN visibility text NOT NULL DEFAULT 'public'
            CHECK (visibility IN ('public', 'private') AND (slug <> '' OR visibility = 'public'));
        CREATE TABLE community_invitations (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            community_slug text NOT NULL REFERENCES communities(slug),
            recipient_id bigint NOT NULL REFERENCES users(id),
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'accepted', 'declined', 'revoked')),
            expires_at timestamptz NOT NULL
        );
        CREATE INDEX community_invitations_recipient_idx
            ON community_invitations (community_slug, recipient_id);
        ALTER TABLE notification_events ADD COLUMN suppressed boolean NOT NULL DEFAULT false;
        CREATE FUNCTION community_visible_to(scope text, viewer bigint)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT scope = '' OR EXISTS (
                SELECT 1 FROM communities c WHERE c.slug = scope AND (
                    c.visibility = 'public' OR EXISTS (
                        SELECT 1 FROM community_members cm
                        WHERE cm.community_slug = scope AND cm.user_id = viewer
                    )
                )
            )
        $$;
    """),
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


def migration_5(conn) -> None:
    """The per-user list's index, and the key that signs cursors.

    The key lives in Postgres so every replica, and every later deploy, signs and checks with
    the same one. message_count (stage 3's page.total) stays: stage 4 replicas still read it
    while this version rolls out. A later migration may drop it.
    """
    conn.execute("CREATE INDEX IF NOT EXISTS messages_author_created_at_id_idx"
                 " ON messages (author_id, created_at DESC, id DESC)")
    conn.execute("CREATE TABLE cursor_key (one BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (one), key BYTEA NOT NULL)")
    conn.execute("INSERT INTO cursor_key (key) VALUES (%s)", (os.urandom(32),))


pool: ConnectionPool | None = None
clock_connections = threading.local()
cursor_key: bytes | None = None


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
                    elif sql == "migration_5":
                        migration_5(conn)
                    else:
                        conn.execute(sql)
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
                log.info("applied migration %s", version)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))


def load_cursor_key() -> None:
    global cursor_key
    with pool.connection() as conn:
        cursor_key = bytes(conn.execute("SELECT key FROM cursor_key").fetchone()[0])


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


def deliver_one() -> bool:
    with pool.connection() as conn, conn.transaction():
        job = conn.execute(
            "SELECT message_id, author_id FROM feed_jobs ORDER BY message_id LIMIT 1 FOR UPDATE SKIP LOCKED"
        ).fetchone()
        if job is None:
            return False
        mid, uid = job
        conn.execute("SELECT pg_advisory_xact_lock(18, hashint8(%s::bigint))", (uid,))
        conn.execute(
            "INSERT INTO feed_deliveries (viewer_id, message_id, created_at)"
            " SELECT f.follower_id, m.id, m.created_at FROM follows f JOIN messages m ON m.author_id = f.followed_id"
            " WHERE f.followed_id = %s AND m.id = %s AND m.deleted_at IS NULL"
            " ON CONFLICT DO NOTHING", (uid, mid),
        )
        conn.execute("UPDATE messages SET fanout_done = TRUE WHERE id = %s", (mid,))
        conn.execute("DELETE FROM feed_jobs WHERE message_id = %s", (mid,))
        return True


async def fanout_worker(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if await run_in_threadpool(deliver_one):
                continue
        except Exception as exc:
            log.warning("feed delivery will retry: %s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.2)
        except TimeoutError:
            pass


def pending_notifications() -> list[UUID]:
    with pool.connection() as conn:
        return [row[0] for row in conn.execute(
            "SELECT id FROM notification_events WHERE NOT published ORDER BY seq LIMIT 100"
        )]


def mark_notifications_published(ids: list[UUID]) -> None:
    with pool.connection() as conn:
        conn.execute("UPDATE notification_events SET published = TRUE WHERE id = ANY(%s)", (ids,))


PRIVATE_NOTIFICATION_VISIBLE = """
    community_visible_to(n.community_slug, n.recipient_id)
    AND community_visible_to(n.community_slug, n.actor_id)
    AND message_visible_to(n.actor_id, n.recipient_id)
    AND (n.message_id IS NULL OR EXISTS (
        SELECT 1 FROM messages m WHERE m.public_id = n.message_id
          AND m.community_slug = n.community_slug AND m.deleted_at IS NULL
          AND message_visible_to(m.author_id, n.recipient_id)
    ))
"""


def deliver_notification(event_id: UUID) -> None:
    with pool.connection() as conn, conn.transaction():
        event = conn.execute("SELECT community_slug FROM notification_events WHERE id = %s", (event_id,)).fetchone()
        if event is None:
            raise ValueError("unknown notification event")
        visibility = lock_community(conn, event[0])[1] if event[0] else "public"
        conn.execute(
            "WITH decision AS ("
            f" SELECT n.id, (%s = 'public' OR ({PRIVATE_NOTIFICATION_VISIBLE})) AS allowed"
            " FROM notification_events n WHERE n.id = %s"
            ") UPDATE notification_events n SET delivered = decision.allowed, suppressed = NOT decision.allowed"
            " FROM decision WHERE n.id = decision.id AND NOT n.delivered AND NOT n.suppressed",
            (visibility, event_id),
        )


async def publish_notification(channel, queue: str, payload: bytes, headers: dict | None = None) -> None:
    await channel.default_exchange.publish(
        aio_pika.Message(payload, headers=headers, content_type="application/json",
                        delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
        routing_key=queue, mandatory=True, timeout=2,
    )


async def receive_notification(channel, message: aio_pika.IncomingMessage) -> None:
    try:
        payload = json.loads(message.body)
        if not isinstance(payload, dict) or set(payload) != {"id"}:
            raise ValueError("invalid notification event")
        await run_in_threadpool(deliver_notification, UUID(payload["id"]))
    except Exception:
        attempt = message.headers.get("notification-attempt", 0)
        if type(attempt) is not int or attempt < 0:
            attempt = 0
        target = NOTIFICATION_RETRY_QUEUE if attempt < 2 else NOTIFICATION_DEAD_QUEUE
        try:
            await publish_notification(channel, target, message.body, {"notification-attempt": attempt + 1})
        except Exception:
            if not channel.is_closed:
                await message.nack(requeue=True)
            return
    await message.ack()


async def notification_worker(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with await aio_pika.connect(AMQP_URL, timeout=2) as connection:
                channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
                await channel.set_qos(prefetch_count=32)
                queue = await channel.declare_queue(NOTIFICATION_QUEUE, durable=True)
                await channel.declare_queue(NOTIFICATION_DEAD_QUEUE, durable=True)
                await channel.declare_queue(NOTIFICATION_RETRY_QUEUE, durable=True, arguments={
                    "x-message-ttl": 500,
                    "x-dead-letter-exchange": "",
                    "x-dead-letter-routing-key": NOTIFICATION_QUEUE,
                })

                async def consume(message):
                    await receive_notification(channel, message)

                consumer_tag = await queue.consume(consume)
                while not connection.is_closed and not stop.is_set():
                    ids = await run_in_threadpool(pending_notifications)
                    if ids:
                        await asyncio.gather(*(
                            publish_notification(channel, NOTIFICATION_QUEUE,
                                                 json.dumps({"id": str(uid)}).encode())
                            for uid in ids
                        ))
                        await run_in_threadpool(mark_notifications_published, ids)
                    else:
                        await asyncio.sleep(0.15)
                if not channel.is_closed:
                    await queue.cancel(consumer_tag)
        except Exception as exc:
            log.warning("notification worker will reconnect: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.25)
            except TimeoutError:
                pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global pool, session_store, redis_active
    redis_active = False
    pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=20, open=False, timeout=10)
    pool.open(wait=False)
    session_store = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5, socket_timeout=0.5)
    await run_in_threadpool(wait_for_db)
    await run_in_threadpool(migrate)
    await run_in_threadpool(load_cursor_key)
    stop = asyncio.Event()
    worker = asyncio.create_task(fanout_worker(stop))
    notifications = asyncio.create_task(notification_worker(stop))
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(worker, notifications)
        pool.close()
        session_store.close()


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list | None = None):
        self.status, self.code, self.message, self.details = status, code, message, details
        self.retry_after: int | None = None


def community_not_found() -> ApiError:
    return ApiError(404, "not_found", "community not found")


def db_community(slug: str, viewer: int | None) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT c.name, u.username, u.id, c.visibility FROM communities c JOIN users u ON u.id = c.owner_id"
            " WHERE c.slug = %s AND community_visible_to(c.slug, %s)", (slug, viewer),
        ).fetchone()
    return community_payload(slug, *row) if row else None


def community_payload(slug: str, name: str, owner: str, owner_id: int, visibility: str) -> dict:
    return {"slug": slug, "name": name, "owner": {"username": owner, "id": owner_id}, "visibility": visibility}


def lock_community(conn, slug: str, *, manage: bool = False) -> tuple[int, str]:
    # Membership and visibility changes acquire the exclusive row lock before changing either.
    mode = "FOR NO KEY UPDATE" if manage else "FOR SHARE"
    row = conn.execute(f"SELECT owner_id, visibility FROM communities WHERE slug = %s {mode}", (slug,)).fetchone()
    if row is None:
        raise community_not_found()
    return row


def is_member(conn, slug: str, uid: int | None) -> bool:
    return uid is not None and conn.execute(
        "SELECT 1 FROM community_members WHERE community_slug = %s AND user_id = %s", (slug, uid),
    ).fetchone() is not None


def require_community_access(conn, uid: int | None) -> str:
    slug = community.get()
    if not slug:
        return "public"
    _, visibility = lock_community(conn, slug)
    if visibility == "private" and not is_member(conn, slug, uid):
        raise community_not_found()
    return visibility


async def bind_community(request: Request):
    values = request.query_params.getlist("community")
    has_nested_scope = any(key.startswith("community[") for key in request.query_params)
    if not values and not has_nested_scope:
        yield
        return
    request.scope["twitter.community_sensitive"] = True
    if len(values) != 1 or not COMMUNITY_RE.fullmatch(values[0]) or has_nested_scope:
        raise ApiError(400, "validation_failed", "community must be a single valid slug",
                       [{"field": "community", "issue": "invalid"}])
    slug = values[0]
    if await run_in_threadpool(db_community, slug, await viewer_id(request)) is None:
        raise community_not_found()
    token = community.set(slug)
    try:
        yield
    finally:
        community.reset(token)


content = APIRouter(dependencies=[Depends(bind_community)])


def scoped_url(path: str, params: dict | None = None) -> str:
    query = dict(params or {})
    if community.get():
        query["community"] = community.get()
    return f"{path}?{urlencode(query)}" if query else path


def require_membership(conn, uid: int, visibility: str | None = None) -> None:
    slug = community.get()
    if visibility is None:
        visibility = require_community_access(conn, uid)
    if slug and visibility == "public" and not is_member(conn, slug, uid):
        raise ApiError(403, "forbidden", "join the community to change its content")


def json_response(payload, status: int = 200, headers: dict | None = None) -> Response:
    body = orjson.dumps(payload)
    return Response(body, status_code=status, headers=headers,
                    media_type="application/json; charset=utf-8")


def error_response(status: int, code: str, message: str, details: list | None = None) -> Response:
    err: dict = {"code": code, "message": message}
    if details:
        err["details"] = details
    return json_response({"error": err}, status=status)


def clock_now() -> datetime:
    # A worker owns its keep-alive connection. Never cache the virtual time.
    for attempt in range(2):
        connection = getattr(clock_connections, "client", None)
        if connection is None:
            address = urlsplit(CLOCK_URL)
            client = http.client.HTTPSConnection if address.scheme == "https" else http.client.HTTPConnection
            connection = clock_connections.client = client(address.hostname, address.port, timeout=5)
        try:
            connection.request("GET", "/now")
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise RuntimeError(f"clock unavailable: {response.status}")
            return EPOCH + timedelta(milliseconds=int(json.loads(data)["epoch_ms"]))
        except (OSError, http.client.HTTPException):
            connection.close()
            clock_connections.client = None
            if attempt:
                raise


def fmt_ts(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="milliseconds")[:-6] + "Z"


def to_message(row) -> dict:
    mid, body, created_at, updated_at, author_id, author_name, parent_id, deleted_at, public_id, public_parent_id, slug = row
    created = fmt_ts(created_at)
    message = {"id": public_id, "body": body, "created_at": created,
               "updated_at": created if created_at == updated_at else fmt_ts(updated_at),
               "author": {"id": author_id, "username": author_name}}
    if slug:
        message["community"] = slug
    if parent_id is not None:
        message["parent_id"] = public_parent_id
    if deleted_at is not None:
        message["body"] = "[deleted]"
        message["deleted"] = True
    return message


def to_user(row) -> dict:
    uid, username, created_at, *counts = row
    user = {"id": uid, "username": username, "created_at": fmt_ts(created_at)}
    if counts:
        user["followers_count"], user["following_count"] = counts
    return user


def parse_id(raw: str) -> int:
    if not ID_RE.match(raw):
        raise ApiError(404, "not_found", "message not found")
    mid = int(raw)
    if mid > MAX_ID:
        raise ApiError(404, "not_found", "message not found")
    return mid


def db_internal_id(public_id: str) -> int | None:
    with pool.connection() as conn:
        row = conn.execute("SELECT id FROM messages WHERE public_id = %s AND community_slug = %s", (public_id, community.get())).fetchone()
        return row[0] if row else None


def db_has_message(mid: int) -> bool:
    with pool.connection() as conn:
        return conn.execute(
            "SELECT 1 FROM messages WHERE id = %s AND community_slug = %s",
            (mid, community.get()),
        ).fetchone() is not None


async def resolve_message_id(raw_id: str) -> int:
    if not PUBLIC_ID.fullmatch(raw_id):
        mid = parse_id(raw_id)
        if community.get() and not await run_in_threadpool(db_has_message, mid):
            raise ApiError(404, "not_found", "message not found")
        return mid
    mid = await run_in_threadpool(db_internal_id, raw_id)
    if mid is None:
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


# ---------------------------------------------------------------------------
# Cursors
# ---------------------------------------------------------------------------
def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(payload: str) -> str:
    assert cursor_key is not None
    return _b64url(hmac.new(cursor_key, payload.encode("ascii"), "sha256").digest()[:16])


def to_micros(dt: datetime) -> int:
    return (dt - EPOCH) // timedelta(microseconds=1)


def cursor_scope(scope: str) -> str:
    slug = community.get()
    return f"community:{slug}:{scope}" if slug else scope


def encode_cursor(scope: str, created_at: datetime, mid: int) -> str:
    """The position after (created_at, mid) in the list `scope` ("m", or "u<user id>")."""
    payload = _b64url(json.dumps([1, cursor_scope(scope), to_micros(created_at), mid], separators=(",", ":")).encode())
    return f"{payload}.{_sign(payload)}"


def invalid_cursor() -> ApiError:
    return ApiError(400, "invalid_cursor", "cursor is not valid for this list; start again without one")


def decode_cursor(raw: str, scope: str) -> tuple[datetime, int]:
    """(created_at, id) of a cursor this service issued for this list, or ApiError 400."""
    m = CURSOR_RE.fullmatch(raw) if len(raw) <= MAX_CURSOR_LEN else None
    if m is None or not hmac.compare_digest(_sign(m.group(1)), m.group(2)):
        raise invalid_cursor()
    try:
        version, got_scope, micros, mid = json.loads(_unb64url(m.group(1)))
    except (ValueError, TypeError):
        raise invalid_cursor() from None
    if version != 1 or got_scope != cursor_scope(scope) or type(micros) is not int or type(mid) is not int:
        raise invalid_cursor()
    return EPOCH + timedelta(microseconds=micros), mid


def list_params(request: Request) -> tuple[int, str | None]:
    """(limit, raw cursor or None) for a list endpoint. Any form of `offset` is refused first."""
    if any(key == "offset" or key.startswith("offset[") for key in request.query_params):
        raise ApiError(400, "offset_not_supported",
                       "offset paging was removed; follow next_cursor (or links.next) instead")
    limit = parse_query_int(request, "limit", 1, 100, 50)
    if any(key.startswith("cursor[") for key in request.query_params):
        raise invalid_cursor()
    values = request.query_params.getlist("cursor")
    return limit, (values[-1] if values else None)


def _reject_constant(name: str):
    raise ValueError(f"invalid constant {name}")


async def read_json_object(request: Request, *, allow_empty: bool = False) -> dict:
    """Size, content type and JSON checks shared by POST and PATCH."""
    # Drain the proxy-buffered upload before replying. Closing a socket with
    # unread bytes can reset the connection and turn the 413 into a gateway 502.
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size <= MAX_REQUEST_BYTES:
            chunks.append(chunk)
    if size > MAX_REQUEST_BYTES:
        raise ApiError(413, "payload_too_large", "request body is over 64 KB")
    raw = b"".join(chunks)
    if allow_empty and not raw:
        return {}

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


async def request_session(request: Request, profile: bool = False) -> tuple[dict | None, bytes | None]:
    # The dependency and handler can get distinct Request objects backed by the same ASGI scope.
    state = request.scope.setdefault("state", {})
    key = "twitter.profile_session" if profile else "twitter.session"
    if key not in state:
        token = bearer_token(request)
        if token is None:
            state[key] = (None, None)
        else:
            th = token_hash(token)
            user = await run_in_threadpool(db_session_user, th, profile, not token.startswith(REDIS_TOKEN_PREFIX))
            state[key] = (user, th)
    return state[key]


async def require_user(request: Request, *, profile: bool = False) -> tuple[dict, bytes]:
    user, th = await request_session(request, profile)
    if user is None or th is None:
        raise unauthenticated()
    return user, th


async def viewer_id(request: Request) -> int | None:
    user, _ = await request_session(request)
    return user["id"] if user else None


def db_change_block(actor: int, target: int, blocked: bool) -> None:
    if actor == target:
        raise ApiError(400, "validation_failed", "you cannot block yourself",
                       [{"field": "username", "issue": "invalid"}])
    with pool.connection() as conn:
        if blocked:
            conn.execute("INSERT INTO user_blocks VALUES (%s, %s) ON CONFLICT DO NOTHING", (actor, target))
        else:
            conn.execute("DELETE FROM user_blocks WHERE blocker_id = %s AND blocked_id = %s", (actor, target))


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
    """Add response headers even to redirects and errors created by the framework."""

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
                if scope.get("twitter.community_sensitive") or scope["path"].startswith("/communities"):
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        return await self.inner(scope, receive, send_wrapper)


# ---------------------------------------------------------------------------
# Database operations (sync, run in the thread pool)
# ---------------------------------------------------------------------------
COLUMNS = "m.id, m.body, m.created_at, m.updated_at, u.id, u.username, m.parent_id, m.deleted_at, m.public_id, parent.public_id, m.community_slug"
WITH_AUTHOR = (
    "JOIN users u ON u.id = m.author_id LEFT JOIN messages parent ON parent.id = m.parent_id"
)
THREAD_VISIBLE = "(m.deleted_at IS NULL OR EXISTS (SELECT 1 FROM messages child WHERE child.parent_id = m.id))"


def db_create(body: str, author_id: int, parent_id: int | None = None) -> dict:
    now = clock_now()
    slug = community.get()
    with pool.connection() as conn, conn.transaction():
        visibility = require_community_access(conn, author_id)
        if parent_id is not None and conn.execute(
            "SELECT id FROM messages WHERE id = %s AND community_slug = %s AND deleted_at IS NULL AND message_visible_to(author_id, %s) FOR SHARE", (parent_id, slug, author_id)
        ).fetchone() is None:
            raise ApiError(404, "not_found", "message not found")
        require_membership(conn, author_id, visibility)
        row = conn.execute(
            "WITH m AS (INSERT INTO messages (body, created_at, updated_at, author_id, parent_id, community_slug)"
            f" VALUES (%s, %s, %s, %s, %s, %s) RETURNING *) SELECT {COLUMNS} FROM m {WITH_AUTHOR}",
            (body, now, now, author_id, parent_id, slug),
        ).fetchone()
    return to_message(row)


def db_page(author_id: int | None, after: tuple[datetime, int] | None, limit: int, viewer: int | None) -> list[tuple]:
    """Up to limit + 1 rows after the position `after`, newest first: a keyset query, so page
    200 costs the same as page 1. The extra row only says whether there is a next page."""
    where, args = ["m.deleted_at IS NULL", "m.community_slug = %s"], [community.get()]
    if viewer is not None:
        where.append("message_visible_to(m.author_id, %s)")
        args.append(viewer)
    if author_id is not None:
        where.append("m.author_id = %s")
        args.append(author_id)
    if after is not None:
        where.append("(m.created_at, m.id) < (%s, %s)")
        args += [after[0], after[1]]
    sql = (f"SELECT {COLUMNS} FROM messages m {WITH_AUTHOR}"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY m.created_at DESC, m.id DESC LIMIT %s")
    with pool.connection() as conn:
        require_community_access(conn, viewer)
        return conn.execute(sql, (*args, limit + 1)).fetchall()


def db_get(mid: int, viewer: int | None) -> dict | None:
    with pool.connection() as conn:
        require_community_access(conn, viewer)
        row = conn.execute(f"SELECT {COLUMNS} FROM messages m {WITH_AUTHOR} WHERE m.id = %s AND m.community_slug = %s AND {THREAD_VISIBLE} AND message_visible_to(m.author_id, %s)", (mid, community.get(), viewer,)).fetchone()
    return to_message(row) if row else None


def db_author_of(mid: int, viewer: int) -> int | None:
    with pool.connection() as conn:
        require_community_access(conn, viewer)
        row = conn.execute("SELECT author_id FROM messages WHERE id = %s AND community_slug = %s AND deleted_at IS NULL", (mid, community.get())).fetchone()
    return row[0] if row else None


def db_update(mid: int, author_id: int, body: str) -> dict | None:
    now = clock_now()
    with pool.connection() as conn, conn.transaction():
        visibility = require_community_access(conn, author_id)
        original = conn.execute(
            "SELECT created_at FROM messages WHERE id = %s AND author_id = %s"
            " AND community_slug = %s AND deleted_at IS NULL FOR UPDATE", (mid, author_id, community.get()),
        ).fetchone()
        if original is None:
            return None
        require_membership(conn, author_id, visibility)
        if now - original[0] > EDIT_WINDOW:
            raise ApiError(409, "edit_window_closed", "Messages can be edited for five minutes after creation.")
        row = conn.execute(
            "WITH m AS (UPDATE messages SET body = %s, updated_at = %s WHERE id = %s AND author_id = %s AND deleted_at IS NULL"
            f" RETURNING *) SELECT {COLUMNS} FROM m {WITH_AUTHOR}",
            (body, now, mid, author_id),
        ).fetchone()
    return to_message(row) if row else None


def db_delete(mid: int, author_id: int) -> bool:
    with pool.connection() as conn, conn.transaction():
        require_membership(conn, author_id)
        cur = conn.execute(
            "UPDATE messages SET deleted_at = %s, body = '[deleted]'"
            " WHERE id = %s AND author_id = %s AND community_slug = %s AND deleted_at IS NULL",
            (clock_now(), mid, author_id, community.get()),
        )
        if cur.rowcount:
            conn.execute("DELETE FROM bookmarks WHERE message_id = %s", (mid,))
            conn.execute("DELETE FROM message_likes WHERE message_id = %s", (mid,))
        return cur.rowcount > 0


USER_COLUMNS = "id, username, created_at"


PROFILE_COLUMNS = """
    u.id, u.username, u.created_at,
    (SELECT count(*) FROM follows WHERE followed_id = u.id),
    (SELECT count(*) FROM follows WHERE follower_id = u.id)
"""


def db_set_follow(follower_id: int, followed_id: int, following: bool) -> None:
    if following and follower_id == followed_id:
        raise ApiError(400, "validation_failed", "you cannot follow yourself",
                       [{"field": "username", "issue": "invalid"}])
    with pool.connection() as conn:
        if following:
            conn.execute(
                "INSERT INTO follows (follower_id, followed_id, followed_at) VALUES (%s, %s, %s)"
                " ON CONFLICT (follower_id, followed_id) DO NOTHING",
                (follower_id, followed_id, clock_now()),
            )
        else:
            conn.execute("DELETE FROM follows WHERE follower_id = %s AND followed_id = %s",
                         (follower_id, followed_id))


def db_follow_page(uid: int, inbound: bool, after: tuple[datetime, int] | None, limit: int):
    owner, member = ("followed_id", "follower_id") if inbound else ("follower_id", "followed_id")
    args = [uid]
    boundary = ""
    if after is not None:
        boundary = f" AND (f.followed_at, f.{member}) < (%s, %s)"
        args.extend(after)
    with pool.connection() as conn:
        return conn.execute(
            f"SELECT {PROFILE_COLUMNS}, f.followed_at FROM follows f JOIN users u ON u.id = f.{member}"
            f" WHERE f.{owner} = %s{boundary} ORDER BY f.followed_at DESC, f.{member} DESC LIMIT %s",
            (*args, limit + 1),
        ).fetchall()


def session_key(th: bytes) -> str:
    return "twitter:session:" + th.hex()


def save_session(th: bytes, uid: int, expires: datetime, now: datetime) -> None:
    ttl = max(1, math.ceil((expires - now).total_seconds()))
    session_store.set(session_key(th), json.dumps([uid, to_micros(expires)]), ex=ttl)


def all_replicas_have(header: str, value: str) -> bool:
    port = os.environ.get("PORT", "8000")
    for i in range(1, REPLICA_COUNT + 1):
        peer = f"app-{i}"
        if peer == REPLICA or REPLICA_COUNT == 1:
            continue
        try:
            response = httpx.get(f"http://{peer}:{port}/healthz", timeout=0.25, trust_env=False)
            if response.status_code != 200 or response.headers.get(header) != value:
                return False
        except httpx.HTTPError:
            return False
    return True


# Stage 21 already enforces community scope. Peer replacement must not pause existing writes.
async def require_privacy_rollout() -> None:
    # Notification consumers run inside the same app replicas and are upgraded with them.
    if not await run_in_threadpool(all_replicas_have, PRIVACY_HEADER, "1"):
        raise ApiError(503, "community_privacy_unavailable", "community privacy requires all replicas to be upgraded")


def use_redis_sessions() -> bool:
    global redis_active
    if redis_active:
        return True
    with pool.connection() as conn:
        (active,) = conn.execute("SELECT active FROM session_cutover").fetchone()
        if not active and all_replicas_have("X-Twitter-Session-Store", "redis"):
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (REDIS_CUTOVER_LOCK,))
            conn.execute("UPDATE session_cutover SET active = TRUE WHERE NOT active")
            conn.commit()
            active = True
        if active:
            redis_active = True
        return active


def migrate_legacy_session(th: bytes, now: datetime) -> bytes | None:
    # A row lock serializes promotion and logout across upgraded replicas.
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "SELECT user_id, expires_at FROM sessions"
            " WHERE token_hash = %s AND expires_at > %s FOR UPDATE",
            (th, now),
        ).fetchone()
        if row:
            save_session(th, row[0], row[1], now)
            conn.execute("DELETE FROM sessions WHERE token_hash = %s", (th,))
        return session_store.get(session_key(th))


def db_session_user(th: bytes, profile: bool, legacy: bool) -> dict | None:
    now = clock_now()
    columns = PROFILE_COLUMNS if profile else "u.id, u.username, u.created_at"
    if not use_redis_sessions():
        with pool.connection() as conn:
            row = conn.execute(
                f"SELECT {columns} FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.token_hash = %s AND s.expires_at > %s",
                (th, now),
            ).fetchone()
        if row:
            return to_user(row)
        # Another replica may have completed cutover and promoted this token.
        if not use_redis_sessions():
            return None

    try:
        stored = session_store.get(session_key(th))
        if stored is None and legacy:
            stored = migrate_legacy_session(th, now)
    except redis.RedisError:
        raise ApiError(503, "session_unavailable", "session service unavailable") from None
    if stored is None:
        return None
    uid, expiry = json.loads(stored)
    if expiry <= to_micros(now):
        return None
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {columns} FROM users u WHERE u.id = %s", (uid,)).fetchone()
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


def db_user_id(username: str) -> int | None:
    with pool.connection() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = %s", (username,)).fetchone()
    return row[0] if row else None


def db_get_user(username: str) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {PROFILE_COLUMNS} FROM users u WHERE username = %s", (username,)).fetchone()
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
    if use_redis_sessions():
        token = REDIS_TOKEN_PREFIX + token
        try:
            save_session(token_hash(token), row[0], expires, now)
        except redis.RedisError:
            raise ApiError(503, "session_unavailable", "session service unavailable") from None
    else:
        with pool.connection() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (%s, %s, %s, %s)",
                (token_hash(token), row[0], now, expires),
            )
    return {"token": token, "expires_at": fmt_ts(expires), "user": to_user(row[:3])}


def db_logout(th: bytes, legacy: bool) -> None:
    try:
        if legacy:
            with pool.connection() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (REDIS_CUTOVER_LOCK,))
                conn.execute("DELETE FROM sessions WHERE token_hash = %s", (th,))
                if conn.execute("SELECT active FROM session_cutover").fetchone()[0]:
                    session_store.delete(session_key(th))
        else:
            session_store.delete(session_key(th))
    except redis.RedisError:
        raise ApiError(503, "session_unavailable", "session service unavailable") from None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/healthz")
async def healthz() -> Response:
    return json_response({"status": "ok"}, headers={
        "X-Twitter-Session-Store": "redis",
        "X-Twitter-Community-Scopes": "1",
        PRIVACY_HEADER: "1",
    })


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
    await run_in_threadpool(db_logout, th, not bearer_token(request).startswith(REDIS_TOKEN_PREFIX))
    return Response(status_code=204)


@app.get("/users/me")
async def me(request: Request) -> Response:
    user, _ = await require_user(request, profile=True)
    return json_response(user)


@app.get("/users/{username}")
async def get_user(username: str) -> Response:
    user = await run_in_threadpool(db_get_user, username) if USERNAME_RE.fullmatch(username) else None
    if user is None:
        raise ApiError(404, "not_found", "user not found")
    return json_response(user)


async def require_target(username: str) -> int:
    uid = await run_in_threadpool(db_user_id, username) if USERNAME_RE.fullmatch(username) else None
    if uid is None:
        raise ApiError(404, "not_found", "user not found")
    return uid


@app.put("/users/{username}/follow")
@app.delete("/users/{username}/follow")
async def set_follow(username: str, request: Request) -> Response:
    user, _ = await require_user(request)
    target = await require_target(username)
    data = await read_json_object(request, allow_empty=True)
    if data:
        raise ApiError(400, "unknown_field", "follow requests do not take fields",
                       [{"field": field, "issue": "unknown"} for field in data])
    await run_in_threadpool(db_set_follow, user["id"], target, request.method == "PUT")
    return Response(status_code=204)


@app.get("/users/{username}/followers")
@app.get("/users/{username}/following")
async def list_follows(username: str, request: Request) -> Response:
    if any(key == "offset" or key.startswith("offset[") for key in request.query_params):
        list_params(request)
    uid = await require_target(username)
    limit, raw = list_params(request)
    inbound = request.url.path.endswith("/followers")
    scope = f"followers:{uid}" if inbound else f"following:{uid}"
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_follow_page, uid, inbound, after, limit)
    next_cursor = encode_cursor(scope, rows[limit - 1][-1], rows[limit - 1][0]) if len(rows) > limit else None
    return page_response(request.url.path, limit, [to_user(row[:-1]) for row in rows[:limit]], next_cursor)


@app.put("/users/{username}/block")
@app.delete("/users/{username}/block")
async def change_block(username: str, request: Request) -> Response:
    user, _ = await require_user(request)
    target = await require_target(username)
    data = await read_json_object(request, allow_empty=True)
    if data:
        raise ApiError(400, "unknown_field", "block requests do not take fields",
                       [{"field": field, "issue": "unknown"} for field in data])
    await run_in_threadpool(db_change_block, user["id"], target, request.method == "PUT")
    return Response(status_code=204)


def db_create_community(slug: str, name: str, uid: int, visibility: str) -> bool:
    with pool.connection() as conn, conn.transaction():
        created = conn.execute(
            "INSERT INTO communities (slug, name, owner_id, visibility) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT DO NOTHING RETURNING slug",
            (slug, name, uid, visibility),
        ).fetchone()
        if created is None:
            return False
        conn.execute("INSERT INTO community_members VALUES (%s, %s)", (slug, uid))
    return True


def db_set_membership(slug: str, uid: int, joining: bool) -> None:
    with pool.connection() as conn, conn.transaction():
        owner_id, visibility = lock_community(conn, slug, manage=True)
        if visibility == "private" and not is_member(conn, slug, uid):
            raise community_not_found()
        if joining:
            conn.execute("INSERT INTO community_members VALUES (%s, %s) ON CONFLICT DO NOTHING", (slug, uid))
        elif owner_id == uid:
            raise ApiError(403, "forbidden", "the community owner must remain a member")
        else:
            conn.execute("DELETE FROM community_members WHERE community_slug = %s AND user_id = %s", (slug, uid))


@app.post("/communities")
async def create_community(request: Request) -> Response:
    user, _ = await require_user(request)
    data = await read_json_object(request)
    unknown = data.keys() - {"slug", "name", "visibility"}
    if unknown:
        raise ApiError(400, "unknown_field", "community requests accept slug, name and visibility",
                       [{"field": key, "issue": "unknown"} for key in sorted(unknown)])
    slug, name = data.get("slug"), data.get("name")
    if not isinstance(slug, str) or not COMMUNITY_RE.fullmatch(slug):
        raise ApiError(400, "validation_failed", "invalid community slug",
                       [{"field": "slug", "issue": "invalid"}])
    valid_name = isinstance(name, str) and 1 <= len(name) <= 80 and name.strip()
    if valid_name:
        valid_name = "\x00" not in name and all(not 0xD800 <= ord(char) <= 0xDFFF for char in name)
    if not valid_name:
        raise ApiError(400, "validation_failed", "invalid community name",
                       [{"field": "name", "issue": "invalid"}])
    visibility = parse_visibility(data.get("visibility", "public"))
    if visibility == "private":
        await require_privacy_rollout()
    if not await run_in_threadpool(db_create_community, slug, name, user["id"], visibility):
        if await run_in_threadpool(db_community, slug, user["id"]) is None:
            raise community_not_found()
        raise ApiError(409, "community_taken", "community slug is already in use")
    return json_response(community_payload(slug, name, user["username"], user["id"], visibility),
                         status=201, headers={"Location": f"/communities/{slug}"})


@app.get("/communities/{slug}")
async def get_community(slug: str, request: Request) -> Response:
    result = await run_in_threadpool(db_community, slug, await viewer_id(request)) if COMMUNITY_RE.fullmatch(slug) else None
    if result is None:
        raise community_not_found()
    return json_response(result)


@app.put("/communities/{slug}/membership")
@app.delete("/communities/{slug}/membership")
async def set_membership(slug: str, request: Request) -> Response:
    user = await privacy_actor(request, slug)
    data = await read_json_object(request, allow_empty=True)
    if data:
        raise ApiError(400, "unknown_field", "membership requests do not take fields",
                       [{"field": field, "issue": "unknown"} for field in data])
    await run_in_threadpool(db_set_membership, slug, user["id"], request.method == "PUT")
    return Response(status_code=204)


def parse_visibility(value) -> str:
    if value not in ("public", "private"):
        raise ApiError(400, "validation_failed", "visibility must be public or private",
                       [{"field": "visibility", "issue": "invalid"}])
    return value


def manage_community(conn, slug: str, uid: int) -> str:
    owner_id, visibility = lock_community(conn, slug, manage=True)
    if owner_id != uid:
        if visibility == "private" and not is_member(conn, slug, uid):
            raise community_not_found()
        raise ApiError(403, "forbidden", "only the community owner can manage membership and visibility")
    return visibility


def db_change_visibility(slug: str, uid: int, owner_name: str, visibility: str) -> dict:
    with pool.connection() as conn, conn.transaction():
        previous = manage_community(conn, slug, uid)
        name = conn.execute(
            "UPDATE communities SET visibility = %s WHERE slug = %s RETURNING name", (visibility, slug),
        ).fetchone()[0]
        if previous == "private" and visibility == "public":
            conn.execute(
                "UPDATE community_invitations SET status = 'revoked' WHERE community_slug = %s AND status = 'pending'",
                (slug,),
            )
    return community_payload(slug, name, owner_name, uid, visibility)


def ensure_community_slug(slug: str) -> None:
    if not COMMUNITY_RE.fullmatch(slug):
        raise community_not_found()


async def privacy_actor(request: Request, slug: str, *, invitation_route: bool = False) -> dict:
    ensure_community_slug(slug)
    if not invitation_route and await run_in_threadpool(db_community, slug, await viewer_id(request)) is None:
        raise community_not_found()
    user, _ = await require_user(request)
    return user


@app.patch("/communities/{slug}")
async def change_visibility(slug: str, request: Request) -> Response:
    user = await privacy_actor(request, slug)
    await require_privacy_rollout()
    data = await read_json_object(request)
    if data.keys() != {"visibility"}:
        raise ApiError(400, "validation_failed", "provide only visibility",
                       [{"field": "visibility", "issue": "invalid"}])
    result = await run_in_threadpool(db_change_visibility, slug, user["id"], user["username"],
                                    parse_visibility(data["visibility"]))
    return json_response(result)


def invitation_payload(row, now: datetime) -> dict:
    event_id, username, status, expires_at = row
    if status == "pending" and now >= expires_at:
        status = "expired"
    return {"id": str(event_id), "username": username, "status": status, "expires_at": fmt_ts(expires_at)}


def db_create_invitation(slug: str, uid: int, username: str, expires_in: int) -> dict:
    with pool.connection() as conn, conn.transaction():
        if manage_community(conn, slug, uid) != "private":
            raise ApiError(409, "community_public", "public communities do not require invitations")
        target = conn.execute(
            "SELECT id FROM users WHERE username = %s AND password_hash IS NOT NULL", (username,),
        ).fetchone()
        if target is None:
            raise ApiError(404, "not_found", "user not found")
        if is_member(conn, slug, target[0]):
            raise ApiError(409, "already_member", "user is already a member")
        now = clock_now()
        event_id, expires_at = conn.execute(
            "INSERT INTO community_invitations (community_slug, recipient_id, expires_at)"
            " VALUES (%s, %s, %s) RETURNING id, expires_at", (slug, target[0], now + timedelta(seconds=expires_in)),
        ).fetchone()
        return invitation_payload((event_id, username, "pending", expires_at), now)


def invitation_id(value: str) -> UUID:
    try:
        parsed = UUID(value)
    except ValueError:
        raise ApiError(404, "not_found", "invitation not found") from None
    if str(parsed) != value:
        raise ApiError(404, "not_found", "invitation not found")
    return parsed


def db_invitation(slug: str, event_id: UUID, uid: int, decision: str | None = None) -> dict:
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "SELECT i.id, u.username, i.status, i.expires_at, i.recipient_id, c.owner_id"
            " FROM community_invitations i JOIN communities c ON c.slug = i.community_slug"
            " JOIN users u ON u.id = i.recipient_id WHERE i.community_slug = %s AND i.id = %s",
            (slug, event_id),
        ).fetchone()
        if row is None or uid not in (row[4], row[5]):
            raise ApiError(404, "not_found", "invitation not found")
        if decision is None:
            return invitation_payload(row[:4], clock_now())
        owner, visibility = lock_community(conn, slug, manage=True)
        decision_actor = owner if decision == "revoked" else row[4]
        if uid != decision_actor:
            raise ApiError(404, "not_found", "invitation not found")
        # Reload after acquiring the common lock so accept, decline and revoke serialize.
        status, expires_at = conn.execute(
            "SELECT status, expires_at FROM community_invitations WHERE id = %s", (event_id,),
        ).fetchone()
        now = clock_now()
        if status == decision:
            return invitation_payload((event_id, row[1], status, expires_at), now)
        if decision != "revoked" and (status != "pending" or now >= expires_at or visibility != "private"):
            raise ApiError(409, "invitation_inactive", "invitation is no longer active")
        if decision == "revoked" and status == "accepted":
            raise ApiError(409, "invitation_inactive", "revoke the membership of an accepted recipient")
        conn.execute("UPDATE community_invitations SET status = %s WHERE id = %s", (decision, event_id))
        if decision == "accepted":
            conn.execute("INSERT INTO community_members VALUES (%s, %s) ON CONFLICT DO NOTHING", (slug, uid))
        return invitation_payload((event_id, row[1], decision, expires_at), now)


def db_revoke_member(slug: str, uid: int, username: str) -> None:
    with pool.connection() as conn, conn.transaction():
        manage_community(conn, slug, uid)
        target = conn.execute("SELECT id FROM users WHERE username = %s", (username,)).fetchone()
        if target is None:
            return
        target_id = target[0]
        if target_id == uid:
            raise ApiError(403, "forbidden", "the community owner must remain a member")
        conn.execute("DELETE FROM community_members WHERE community_slug = %s AND user_id = %s", (slug, target_id))
        conn.execute(
            "UPDATE community_invitations SET status = 'revoked'"
            " WHERE community_slug = %s AND recipient_id = %s AND status IN ('pending', 'accepted')",
            (slug, target_id),
        )


@app.post("/communities/{slug}/invitations")
async def create_invitation(slug: str, request: Request) -> Response:
    user = await privacy_actor(request, slug)
    await require_privacy_rollout()
    data = await read_json_object(request)
    username, expires_in = data.get("username"), data.get("expires_in", INVITATION_TTL)
    if data.keys() - {"username", "expires_in"}:
        raise ApiError(400, "unknown_field", "invitations accept username and expires_in")
    if not isinstance(username, str) or not USERNAME_RE.fullmatch(username):
        raise ApiError(400, "validation_failed", "invalid invitation recipient",
                       [{"field": "username", "issue": "invalid"}])
    if type(expires_in) is not int or not 1 <= expires_in <= INVITATION_MAX_TTL:
        raise ApiError(400, "validation_failed", "expires_in must be an integer from 1 to 604800",
                       [{"field": "expires_in", "issue": "invalid"}])
    invite = await run_in_threadpool(db_create_invitation, slug, user["id"], username, expires_in)
    return json_response(invite, status=201, headers={"Location": f"/communities/{slug}/invitations/{invite['id']}"})


@app.get("/communities/{slug}/invitations/{event_id}")
async def get_invitation(slug: str, event_id: str, request: Request) -> Response:
    user = await privacy_actor(request, slug, invitation_route=True)
    invite = await run_in_threadpool(db_invitation, slug, invitation_id(event_id), user["id"])
    return json_response(invite)


@app.put("/communities/{slug}/invitations/{event_id}/accept")
@app.put("/communities/{slug}/invitations/{event_id}/decline")
@app.delete("/communities/{slug}/invitations/{event_id}")
async def act_on_invitation(slug: str, event_id: str, request: Request) -> Response:
    user = await privacy_actor(request, slug, invitation_route=True)
    await require_privacy_rollout()
    if request.method == "DELETE":
        decision = "revoked"
    else:
        decision = "accepted" if request.url.path.endswith("/accept") else "declined"
    await run_in_threadpool(db_invitation, slug, invitation_id(event_id), user["id"], decision)
    return Response(status_code=204)


@app.delete("/communities/{slug}/members/{username}")
async def revoke_member(slug: str, username: str, request: Request) -> Response:
    user = await privacy_actor(request, slug)
    await require_privacy_rollout()
    if not USERNAME_RE.fullmatch(username):
        raise ApiError(404, "not_found", "user not found")
    await run_in_threadpool(db_revoke_member, slug, user["id"], username)
    return Response(status_code=204)


@content.post("/messages")
async def create_message(request: Request) -> Response:
    user, _ = await require_user(request)
    body = validate_write(await read_json_object(request))
    msg = await run_in_threadpool(db_create, body, user["id"])
    return json_response(msg, status=201, headers={"Location": scoped_url(f"/messages/{msg['id']}")})


async def cursor_page(path: str, scope: str, author_id: int | None, limit: int, raw: str | None, viewer: int | None) -> Response:
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_page, author_id, after, limit, viewer)
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(scope, rows[-1][2], rows[-1][0])
    return page_response(path, limit, [to_message(row) for row in rows], next_cursor)


def page_response(path: str, limit: int, items: list[dict], next_cursor: str | None) -> Response:
    return json_response({
        "items": items,
        "next_cursor": next_cursor,
        "links": {"next": scoped_url(path, {"limit": limit, "cursor": next_cursor}) if next_cursor else None},
    })


def db_feed(uid: int, after: tuple[datetime, int] | None, limit: int, tier: str | None = None):
    boundary = " AND m.community_slug = %s"
    if after is not None:
        boundary += " AND (m.created_at, m.id) < (%s, %s)"
    if tier == "root":
        boundary += " AND m.parent_id IS NULL"
    elif tier == "reply":
        boundary += " AND m.parent_id IS NOT NULL"
    edge = (community.get(), *(after or ()))
    # Build both directions of the block list once per page. Both IDs are NOT NULL.
    page_size = limit + 1
    with pool.connection() as conn:
        require_community_access(conn, uid)
        return conn.execute(
            f"""
            WITH authors AS (
                SELECT %s::bigint AS id, 9223372036854775807::bigint AS ceiling
                UNION ALL
                SELECT followed_id, followed_message_ceiling FROM follows
                 WHERE follower_id = %s
                   AND followed_id NOT IN (
                       SELECT blocked_id FROM user_blocks WHERE blocker_id = %s
                       UNION ALL
                       SELECT blocker_id FROM user_blocks WHERE blocked_id = %s
                   )
            ), pulled AS (
                SELECT recent.id, recent.created_at
                FROM authors CROSS JOIN LATERAL (
                    SELECT m.id, m.created_at FROM messages m
                    WHERE m.author_id = authors.id AND m.deleted_at IS NULL
                      AND (NOT m.fanout_done OR m.id <= authors.ceiling) {boundary}
                    ORDER BY m.created_at DESC, m.id DESC LIMIT %s
                ) recent
            ), pushed AS (
                SELECT m.id, m.created_at FROM feed_deliveries d
                JOIN messages m ON m.id = d.message_id
                JOIN authors a ON a.id = m.author_id AND m.id > a.ceiling
                WHERE d.viewer_id = %s AND m.deleted_at IS NULL {boundary}
                ORDER BY m.created_at DESC, m.id DESC LIMIT %s
            ), page AS MATERIALIZED (
                SELECT * FROM pulled UNION ALL SELECT * FROM pushed
                ORDER BY created_at DESC, id DESC LIMIT %s
            )
            SELECT {COLUMNS} FROM page JOIN messages m ON m.id = page.id {WITH_AUTHOR}
            ORDER BY page.created_at DESC, page.id DESC
            """,
            (uid, uid, uid, uid, *edge, page_size, uid, *edge, page_size, page_size),
            binary=True,
        ).fetchall()


def ranked_position(raw: str | None, uid: int):
    if raw is None:
        return "root", None
    try:
        return "root", decode_cursor(raw, f"ranked:{uid}:root")
    except ApiError:
        return "reply", decode_cursor(raw, f"ranked:{uid}:reply")


async def ranked_feed(uid: int, after: tuple[datetime, int] | None, tier: str, limit: int):
    if tier == "reply":
        return await run_in_threadpool(db_feed, uid, after, limit, "reply")
    roots = await run_in_threadpool(db_feed, uid, after, limit, "root")
    if len(roots) > limit:
        return roots
    replies = await run_in_threadpool(db_feed, uid, None, limit - len(roots), "reply")
    return roots + replies


@content.get("/feed")
async def feed(request: Request) -> Response:
    user, _ = await require_user(request)
    uid = user["id"]
    limit, raw = list_params(request)
    order = request.query_params.get("order")
    if order not in (None, "ranked", "chronological"):
        raise ApiError(400, "validation_failed", "order must be ranked or chronological",
                       [{"field": "order", "issue": "invalid"}])
    chrono_scope = f"feed:{uid}"
    after = None
    if order is None and raw is not None:
        try:
            after = decode_cursor(raw, chrono_scope)
            order = "chronological"
        except ApiError:
            order = "ranked"
    if order == "chronological":
        after = decode_cursor(raw, chrono_scope) if raw is not None and after is None else after
        rows = await run_in_threadpool(db_feed, uid, after, limit)
        scope = chrono_scope
    else:
        order = "ranked"
        tier, after = ranked_position(raw, uid)
        rows = await ranked_feed(uid, after, tier, limit)
        last_tier = "reply" if rows and rows[min(len(rows), limit) - 1][6] is not None else "root"
        scope = f"ranked:{uid}:{last_tier}"
    next_cursor = encode_cursor(scope, rows[limit - 1][2], rows[limit - 1][0]) if len(rows) > limit else None
    link = scoped_url("/feed", {"order": order, "limit": limit, "cursor": next_cursor}) if next_cursor else None
    return json_response({"items": [to_message(row) for row in rows[:limit]], "next_cursor": next_cursor,
                          "links": {"next": link}})


def db_notifications(uid: int, after: tuple[datetime, int] | None, limit: int):
    boundary = " AND (n.created_at, n.seq) < (%s, %s)" if after else ""
    with pool.connection() as conn:
        visibility = require_community_access(conn, uid)
        return conn.execute(
            "SELECT n.seq, n.id, n.kind, u.username, n.message_id, n.created_at"
            " FROM notification_events n JOIN users u ON u.id = n.actor_id"
            " WHERE n.recipient_id = %s AND n.community_slug = %s AND n.delivered"
            " AND message_visible_to(n.actor_id, n.recipient_id)"
            f" AND (%s = 'public' OR ({PRIVATE_NOTIFICATION_VISIBLE}))"
            f"{boundary} ORDER BY n.created_at DESC, n.seq DESC LIMIT %s",
            (uid, community.get(), visibility, *(after or ()), limit + 1),
        ).fetchall()


@content.get("/notifications")
async def notifications(request: Request) -> Response:
    user, _ = await require_user(request)
    limit, raw = list_params(request)
    scope = f"notifications:{user['id']}"
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_notifications, user["id"], after, limit)
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(scope, rows[-1][-1], rows[-1][0])
    items = [
        {"id": str(event_id), "type": kind, "actor": actor, "message_id": mid, "created_at": fmt_ts(happened)}
        for _, event_id, kind, actor, mid, happened in rows
    ]
    return page_response("/notifications", limit, items, next_cursor)


@content.get("/explore")
async def explore(request: Request) -> Response:
    limit, raw = list_params(request)
    return await cursor_page("/explore", "m", None, limit, raw, await viewer_id(request))


@app.get("/messages")
async def retired_messages() -> Response:
    raise ApiError(410, "gone", "The global message list moved to /explore.")


@content.get("/users/{username}/messages")
async def list_user_messages(username: str, request: Request) -> Response:
    """Order of checks: offset, then the user (404), then limit and cursor."""
    if any(key == "offset" or key.startswith("offset[") for key in request.query_params):
        list_params(request)   # raises offset_not_supported
    uid = await run_in_threadpool(db_user_id, username) if USERNAME_RE.fullmatch(username) else None
    if uid is None:
        raise ApiError(404, "not_found", "user not found")
    limit, raw = list_params(request)
    return await cursor_page(f"/users/{username}/messages", f"u{uid}", uid, limit, raw, await viewer_id(request))


def db_change_like(uid: int, mid: int, liked: bool) -> None:
    with pool.connection() as conn, conn.transaction():
        visibility = require_community_access(conn, uid)
        if conn.execute("SELECT id FROM messages WHERE id = %s AND community_slug = %s AND deleted_at IS NULL AND message_visible_to(author_id, %s) FOR SHARE", (mid, community.get(), uid)).fetchone() is None:
            raise ApiError(404, "not_found", "message not found")
        require_membership(conn, uid, visibility)
        if liked:
            conn.execute(
                "INSERT INTO message_likes (message_id, user_id, liked_at) VALUES (%s, %s, %s)"
                " ON CONFLICT DO NOTHING", (mid, uid, clock_now()),
            )
        else:
            conn.execute("DELETE FROM message_likes WHERE message_id = %s AND user_id = %s", (mid, uid))


def db_private_like_count(mid: int, uid: int) -> int:
    with pool.connection() as conn, conn.transaction():
        require_community_access(conn, uid)
        if conn.execute(
            "SELECT id FROM messages WHERE id = %s AND author_id = %s AND community_slug = %s AND deleted_at IS NULL FOR SHARE",
            (mid, uid, community.get()),
        ).fetchone() is None:
            raise ApiError(404, "not_found", "message not found")
        return conn.execute(
            "SELECT count(*) FROM message_likes WHERE message_id = %s AND message_visible_to(user_id, %s)"
            " AND community_visible_to(%s, user_id)", (mid, uid, community.get()),
        ).fetchone()[0]


@content.get("/messages/{raw_id}/likes")
async def private_like_count(raw_id: str, request: Request) -> Response:
    mid, user = await own_message(request, raw_id)
    count = await run_in_threadpool(db_private_like_count, mid, user["id"])
    return json_response({"like_count": count})


@content.put("/messages/{raw_id}/likes")
@content.delete("/messages/{raw_id}/likes")
async def set_like(raw_id: str, request: Request) -> Response:
    user, _ = await require_user(request)
    mid = await resolve_message_id(raw_id)
    data = await read_json_object(request, allow_empty=True)
    if data:
        raise ApiError(400, "unknown_field", "like requests do not take fields",
                       [{"field": field, "issue": "unknown"} for field in data])
    await run_in_threadpool(db_change_like, user["id"], mid, request.method == "PUT")
    return Response(status_code=204)


def db_change_bookmark(uid: int, mid: int, saved_at: datetime | None) -> None:
    with pool.connection() as conn, conn.transaction():
        visibility = require_community_access(conn, uid)
        if conn.execute("SELECT id FROM messages WHERE id = %s AND community_slug = %s AND deleted_at IS NULL AND message_visible_to(author_id, %s) FOR SHARE", (mid, community.get(), uid)).fetchone() is None:
            raise ApiError(404, "not_found", "message not found")
        require_membership(conn, uid, visibility)
        if saved_at is None:
            conn.execute("DELETE FROM bookmarks WHERE user_id = %s AND message_id = %s", (uid, mid))
        else:
            conn.execute("INSERT INTO bookmarks VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                         (uid, mid, saved_at))


@content.put("/messages/{raw_id}/bookmark")
@content.delete("/messages/{raw_id}/bookmark")
async def change_bookmark(raw_id: str, request: Request) -> Response:
    user, _ = await require_user(request)
    mid = await resolve_message_id(raw_id)
    data = await read_json_object(request, allow_empty=True)
    if data:
        raise ApiError(400, "unknown_field", "bookmark requests do not take fields",
                       [{"field": field, "issue": "unknown"} for field in data])
    saved_at = await run_in_threadpool(clock_now) if request.method == "PUT" else None
    await run_in_threadpool(db_change_bookmark, user["id"], mid, saved_at)
    return Response(status_code=204)


def db_bookmark_page(uid: int, after: tuple[datetime, int] | None, limit: int):
    boundary = " AND (b.saved_at, b.message_id) < (%s, %s)" if after is not None else ""
    with pool.connection() as conn:
        require_community_access(conn, uid)
        return conn.execute(
            f"SELECT {COLUMNS}, b.saved_at FROM bookmarks b"
            f" JOIN messages m ON m.id = b.message_id {WITH_AUTHOR}"
            f" WHERE b.user_id = %s AND m.community_slug = %s AND m.deleted_at IS NULL AND message_visible_to(m.author_id, b.user_id){boundary}"
            " ORDER BY b.saved_at DESC, b.message_id DESC LIMIT %s",
            (uid, community.get(), *(after or ()), limit + 1),
        ).fetchall()


@content.get("/bookmarks")
async def bookmarks(request: Request) -> Response:
    user, _ = await require_user(request)
    limit, raw = list_params(request)
    scope = f"bookmarks:{user['id']}"
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_bookmark_page, user["id"], after, limit)
    next_cursor = encode_cursor(scope, rows[limit - 1][-1], rows[limit - 1][0]) if len(rows) > limit else None
    return page_response("/bookmarks", limit, [to_message(row[:-1]) for row in rows[:limit]], next_cursor)


def db_replies(mid: int, after: tuple[datetime, int] | None, limit: int, viewer: int | None):
    boundary = " AND (m.created_at, m.id) < (%s, %s)" if after is not None else ""
    with pool.connection() as conn, conn.transaction():
        require_community_access(conn, viewer)
        if conn.execute(
            f"SELECT m.id FROM messages m WHERE m.id = %s AND m.community_slug = %s AND {THREAD_VISIBLE}"
            " AND message_visible_to(m.author_id, %s) FOR SHARE", (mid, community.get(), viewer)
        ).fetchone() is None:
            raise ApiError(404, "not_found", "message not found")
        return conn.execute(
            f"SELECT {COLUMNS} FROM messages m {WITH_AUTHOR}"
            f" WHERE m.parent_id = %s AND m.community_slug = %s AND {THREAD_VISIBLE} AND message_visible_to(m.author_id, %s){boundary} ORDER BY m.created_at DESC, m.id DESC LIMIT %s",
            (mid, community.get(), viewer, *(after or ()), limit + 1),
        ).fetchall()


@content.post("/messages/{raw_id}/replies")
async def create_reply(raw_id: str, request: Request) -> Response:
    user, _ = await require_user(request)
    mid = await resolve_message_id(raw_id)
    body = validate_write(await read_json_object(request))
    reply = await run_in_threadpool(db_create, body, user["id"], mid)
    return json_response(reply, status=201, headers={"Location": scoped_url(f"/messages/{reply['id']}")})


@content.get("/messages/{raw_id}/replies")
async def list_replies(raw_id: str, request: Request) -> Response:
    mid = await resolve_message_id(raw_id)
    limit, raw = list_params(request)
    scope = f"replies:{mid}"
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_replies, mid, after, limit, await viewer_id(request))
    next_cursor = encode_cursor(scope, rows[limit - 1][2], rows[limit - 1][0]) if len(rows) > limit else None
    return page_response(request.url.path, limit, [to_message(row) for row in rows[:limit]], next_cursor)


def db_search(query: str, tag: str, after: tuple[datetime, int] | None, limit: int, viewer: int | None):
    where = ["m.deleted_at IS NULL", "m.community_slug = %s"]
    args: list = [community.get()]
    if viewer is not None:
        where.append("message_visible_to(m.author_id, %s)")
        args.append(viewer)
    if query:
        where.append("to_tsvector('simple', m.body) @@ plainto_tsquery('simple', %s)")
        args.append(query)
    if tag:
        where.append("message_hashtags(m.body) @> ARRAY[%s]::text[]")
        args.append(tag)
    if after is not None:
        where.append("(m.created_at, m.id) < (%s, %s)")
        args.extend(after)
    with pool.connection() as conn:
        require_community_access(conn, viewer)
        return conn.execute(
            # Match first so LIMIT cannot favor a chronological index scan that
            # retokenizes unrelated messages. Resolve authors and parents for the page only.
            f"WITH matches AS MATERIALIZED (SELECT m.id, m.created_at FROM messages m"
            f" WHERE {' AND '.join(where)}),"
            " page AS MATERIALIZED (SELECT id, created_at FROM matches ORDER BY created_at DESC, id DESC LIMIT %s)"
            f" SELECT {COLUMNS} FROM page JOIN messages m ON m.id = page.id {WITH_AUTHOR}"
            " ORDER BY page.created_at DESC, page.id DESC",
            (*args, limit + 1),
        ).fetchall()


@content.get("/search")
async def search(request: Request) -> Response:
    limit, raw = list_params(request)
    query = request.query_params.get("q", "").strip().lower()
    tag = request.query_params.get("tag", "").strip().lower()
    if not query and not tag:
        raise ApiError(400, "validation_failed", "provide q or tag", [{"field": "q", "issue": "required"}])
    if len(query) > 120 or "\x00" in query:
        raise ApiError(400, "validation_failed", "q must contain at most 120 characters",
                       [{"field": "q", "issue": "invalid"}])
    if tag and not re.fullmatch(r"[a-z0-9_]{1,50}", tag):
        raise ApiError(400, "validation_failed", "tag must be 1-50 letters, digits or underscores",
                       [{"field": "tag", "issue": "invalid"}])
    filters = json.dumps([query, tag], ensure_ascii=False, separators=(",", ":")).encode()
    scope = "search:" + hashlib.sha256(filters).hexdigest()
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_search, query, tag, after, limit, await viewer_id(request))
    cursor = encode_cursor(scope, rows[limit - 1][2], rows[limit - 1][0]) if len(rows) > limit else None
    next_url = None
    if cursor:
        params = {"limit": limit, "cursor": cursor}
        if query:
            params["q"] = query
        if tag:
            params["tag"] = tag
        next_url = scoped_url("/search", params)
    return json_response({"items": [to_message(row) for row in rows[:limit]],
                          "next_cursor": cursor, "links": {"next": next_url}})


@content.get("/messages/{raw_id}")
async def get_message(raw_id: str, request: Request) -> Response:
    msg = await run_in_threadpool(db_get, await resolve_message_id(raw_id), await viewer_id(request))
    if msg is None:
        raise ApiError(404, "not_found", "message not found")
    if ID_RE.fullmatch(raw_id):
        return Response(status_code=301, headers={"Location": scoped_url(f"/messages/{msg['id']}")})
    return json_response(msg)


async def own_message(request: Request, raw_id: str) -> tuple[int, dict]:
    """Auth first, then the resource (404), then ownership (403); the body comes after."""
    user, _ = await require_user(request)
    mid = await resolve_message_id(raw_id)
    author = await run_in_threadpool(db_author_of, mid, user["id"])
    if author is None:
        raise ApiError(404, "not_found", "message not found")
    if author != user["id"]:
        raise ApiError(403, "forbidden", "only the author can change this message")
    return mid, user


def db_edit_page(mid: int, uid: int, after: tuple[datetime, int] | None, limit: int):
    boundary = " AND (edited_at, id) < (%s, %s)" if after is not None else ""
    with pool.connection() as conn, conn.transaction():
        require_community_access(conn, uid)
        if conn.execute(
            "SELECT id FROM messages WHERE id = %s AND author_id = %s AND community_slug = %s AND deleted_at IS NULL FOR SHARE",
            (mid, uid, community.get()),
        ).fetchone() is None:
            raise ApiError(404, "not_found", "message not found")
        return conn.execute(
            "SELECT id, body, edited_at FROM message_edits WHERE message_id = %s"
            f"{boundary} ORDER BY edited_at DESC, id DESC LIMIT %s",
            (mid, *(after or ()), limit + 1),
        ).fetchall()


@content.get("/messages/{raw_id}/edits")
async def edit_history(raw_id: str, request: Request) -> Response:
    mid, user = await own_message(request, raw_id)
    limit, raw = list_params(request)
    scope = f"edits:{mid}:{user['id']}"
    after = decode_cursor(raw, scope) if raw is not None else None
    rows = await run_in_threadpool(db_edit_page, mid, user["id"], after, limit)
    cursor = encode_cursor(scope, rows[limit - 1][2], rows[limit - 1][0]) if len(rows) > limit else None
    items = [
        {"id": edit_id, "body": body, "edited_at": fmt_ts(edited_at)}
        for edit_id, body, edited_at in rows[:limit]
    ]
    return page_response(request.url.path, limit, items, cursor)


@content.patch("/messages/{raw_id}")
async def update_message(raw_id: str, request: Request) -> Response:
    mid, user = await own_message(request, raw_id)
    body = validate_write(await read_json_object(request))
    msg = await run_in_threadpool(db_update, mid, user["id"], body)
    if msg is None:  # deleted in the meantime
        raise ApiError(404, "not_found", "message not found")
    return json_response(msg)


@content.delete("/messages/{raw_id}")
async def delete_message(raw_id: str, request: Request) -> Response:
    mid, user = await own_message(request, raw_id)
    if not await run_in_threadpool(db_delete, mid, user["id"]):
        raise ApiError(404, "not_found", "message not found")
    return Response(status_code=204)


app.include_router(content)

fastapi_app = app
app = NoSniffOuter(fastapi_app)  # uvicorn serves app:app
