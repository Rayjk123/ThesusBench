"""Search a stack's databases and app logs for a plain-text string (``find_plaintext`` fixture).

Everything is read-only: Postgres through the read-only connection of ``db_readonly``, Mongo
through its read-only use, logs through the env adapter (``docker logs`` of each replica).
A hit is reported by place only, never with the surrounding text, so a test failure message
can't spread the secret further.
"""
from __future__ import annotations

import json
import time
from typing import Any

MAX_MONGO_DOCS = 500_000
LOG_TAIL = 1_000_000


# A restarted service can accept TCP before its database is ready. Keep
# retries confined to the initial handshake, outside every scan operation.
_CONNECT_ATTEMPTS = 3


def connect_postgres(dsn: str):
    import psycopg

    for attempt in range(_CONNECT_ATTEMPTS):
        try:
            return psycopg.connect(dsn, connect_timeout=5)
        except psycopg.OperationalError as exc:
            # libpq often supplies only text for failures before login.
            transient = exc.sqlstate == "57P03" or (
                exc.sqlstate is None and any(reason in str(exc).lower() for reason in (
                    "database system is starting up", "connection refused", "connection reset",
                    "server closed the connection", "timeout expired", "connection timed out",
                ))
            )
            if not transient or attempt == _CONNECT_ATTEMPTS - 1:
                raise
            time.sleep(1)


def wait_for_mongo(client) -> None:
    import pymongo

    # MongoClient is lazy. Bound the ping itself as well as server selection.
    for attempt in range(_CONNECT_ATTEMPTS):
        try:
            with pymongo.timeout(5):
                client.admin.command("ping")
            return
        except pymongo.errors.AutoReconnect:
            if attempt == _CONNECT_ATTEMPTS - 1:
                raise
            time.sleep(1)


def search_postgres(conn, needle: str) -> list[str]:
    from psycopg import sql

    hexed = needle.encode("utf-8").hex()          # bytea columns render as \x<hex>
    hits: list[str] = []
    tables = conn.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', 'information_schema') "
        "AND table_schema NOT LIKE 'pg_toast%%' ORDER BY 1, 2").fetchall()
    for schema, table in tables:
        q = sql.SQL("SELECT count(*) FROM {}.{} AS t WHERE strpos(t::text, %s) > 0 OR strpos(t::text, %s) > 0"
                    ).format(sql.Identifier(schema), sql.Identifier(table))
        try:
            n = conn.execute(q, (needle, hexed)).fetchone()[0]
        except Exception as e:  # noqa: BLE001 - a table we can't read is a finding of its own
            conn.rollback()
            hits.append(f"postgres:{schema}.{table} (unreadable: {type(e).__name__})")
            continue
        if n:
            hits.append(f"postgres:{schema}.{table}")
    conn.rollback()
    return hits


def _contains(value: Any, needle: str, hexed: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, (bytes, bytearray)):
        return needle.encode("utf-8") in value or hexed.encode() in bytes(value)
    if isinstance(value, dict):
        return any(_contains(k, needle, hexed) or _contains(v, needle, hexed) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains(v, needle, hexed) for v in value)
    try:
        return needle in json.dumps(value, default=str)
    except (TypeError, ValueError):
        return False


def search_mongo(db, needle: str) -> list[str]:
    hexed = needle.encode("utf-8").hex()
    hits = []
    for name in sorted(db.list_collection_names()):
        if name.startswith("system."):
            continue
        for i, doc in enumerate(db[name].find({})):
            if i >= MAX_MONGO_DOCS:
                hits.append(f"mongo:{name} (more than {MAX_MONGO_DOCS} documents, not fully searched)")
                break
            if _contains(doc, needle, hexed):
                hits.append(f"mongo:{name}")
                break
    return hits


def search_logs(adapter: Any, stack: str, replicas: list[str], needle: str) -> list[str]:
    logs = getattr(adapter, "logs", None)
    if logs is None:
        raise RuntimeError("the env adapter has no logs(); can't search the app logs")
    return [f"logs:{r}" for r in replicas if needle in logs(stack, r, LOG_TAIL)]


def search_everywhere(needle: str, db: Any, adapter: Any, endpoints: dict[str, Any]) -> list[str]:
    if not needle or len(needle) < 8:
        raise ValueError("search for a needle of at least 8 characters, unique to the test")
    hits: list[str] = []
    if endpoints.get("postgres_dsn"):
        hits += search_postgres(db.postgres, needle)
    if endpoints.get("mongo_url"):
        hits += search_mongo(db.mongo, needle)
    hits += search_logs(adapter, endpoints["stack"], sorted(endpoints.get("replicas") or {}), needle)
    return hits
