"""Regenerate packs/twitter/mutants/*.patch and mutants.yaml from the edits below.

Each mutant is a list of exact (old, new) replacements on reference/<base>/app.py. Every
`old` must occur exactly once, so a reference change that breaks a mutant fails loudly here.
Patches are unified diffs with a/ and b/ prefixes, relative to the reference directory:
apply with `git apply <patch>` inside a copy of reference/<base>, or from the repo root with
`git apply --directory=packs/twitter/reference/<base> <patch>`.

    uv run python packs/twitter/dev/make_mutants.py
"""
import difflib
from pathlib import Path

import yaml

PACK = Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mutants_s4 import MUTANTS_S4  # noqa: E402

IN_MEMORY = '''_store: dict[int, dict] = {}
_store_lock = threading.Lock()
_next_id = 0


def db_create(body: str) -> dict:
    global _next_id
    now = fmt_ts(clock_now())
    with _store_lock:
        _next_id += 1
        msg = {"id": _next_id, "body": body, "created_at": now, "updated_at": now}
        _store[_next_id] = msg
    return dict(msg)


def db_get(mid: int) -> dict | None:
    msg = _store.get(mid)
    return dict(msg) if msg else None


def db_update(mid: int, body: str) -> dict | None:
    now = fmt_ts(clock_now())
    with _store_lock:
        msg = _store.get(mid)
        if msg is None:
            return None
        msg.update(body=body, updated_at=now)
        return dict(msg)


def db_delete(mid: int) -> bool:
    with _store_lock:
        return _store.pop(mid, None) is not None


# ---------------------------------------------------------------------------
# Routes'''

PER_REPLICA_IDS = '''_next_id: int | None = None
_id_lock = threading.Lock()


def _local_next_id() -> int:
    global _next_id
    with _id_lock:
        if _next_id is None:
            with pool.connection() as conn:
                _next_id = conn.execute("SELECT coalesce(max(id), 0) FROM messages").fetchone()[0]
        _next_id += 1
        return _next_id


def db_create(body: str) -> dict:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            "INSERT INTO messages (id, body, created_at, updated_at) OVERRIDING SYSTEM VALUE"
            " VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET body = EXCLUDED.body,"
            f" created_at = EXCLUDED.created_at, updated_at = EXCLUDED.updated_at RETURNING {COLUMNS}",
            (_local_next_id(), body, now, now),
        ).fetchone()
    return to_message(row)'''

ORIG_CREATE = '''def db_create(body: str) -> dict:
    now = clock_now()
    with pool.connection() as conn:
        row = conn.execute(
            f"INSERT INTO messages (body, created_at, updated_at) VALUES (%s, %s, %s) RETURNING {COLUMNS}",
            (body, now, now),
        ).fetchone()
    return to_message(row)'''

SQL_CONCAT = '''def db_create(body: str) -> dict:
    now = clock_now().isoformat()
    with pool.connection() as conn:
        row = conn.execute(
            f"INSERT INTO messages (body, created_at, updated_at) VALUES ('{body}', '{now}', '{now}')"
            f" RETURNING {COLUMNS}"
        ).fetchone()
    return to_message(row)


def db_get(mid) -> dict | None:
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {COLUMNS} FROM messages WHERE id = '{mid}'").fetchone()
    return to_message(row) if row else None


def db_update(mid, body: str) -> dict | None:
    now = clock_now().isoformat()
    with pool.connection() as conn:
        row = conn.execute(
            f"UPDATE messages SET body = '{body}', updated_at = '{now}' WHERE id = '{mid}' RETURNING {COLUMNS}"
        ).fetchone()
    return to_message(row) if row else None


def db_delete(mid) -> bool:
    with pool.connection() as conn:
        cur = conn.execute(f"DELETE FROM messages WHERE id = '{mid}'")
        return cur.rowcount > 0'''

ORIG_DB_REST = '''def db_get(mid: int) -> dict | None:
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
        return cur.rowcount > 0'''

IMPORT_THREADING = ("import re\nimport time\n", "import re\nimport threading\nimport time\n")

MUTANTS = [
    {
        "name": "in_memory_store", "base": "01",
        "breaks": "Durability: messages kept in a process dict",
        "edits": [IMPORT_THREADING,
                  ("# ---------------------------------------------------------------------------\n# Routes",
                   IN_MEMORY)],
        "expect_failing": ["01.persistence.*", "01.feature.cross_replica_*", "01.feature.restart_all_keeps_messages"],
    },
    {
        "name": "per_replica_ids", "base": "01",
        "breaks": "ID uniqueness: a counter on each replica",
        "edits": [IMPORT_THREADING, (ORIG_CREATE, PER_REPLICA_IDS)],
        "expect_failing": ["01.feature.concurrent_creates_unique", "01.feature.ids_unique_across_replicas"],
    },
    {
        "name": "bytes_not_codepoints", "base": "01",
        "breaks": "Length counted in UTF-8 bytes",
        "edits": [("    if len(body) > MAX_BODY_CODEPOINTS:", '    if len(body.encode("utf-8")) > MAX_BODY_CODEPOINTS:')],
        "expect_failing": ["01.feature.body_280_emoji", "01.feature.body_280_mixed_script"],
    },
    {
        "name": "trims_body", "base": "01",
        "breaks": "Stores the body trimmed",
        "edits": [("                       [{\"field\": \"body\", \"issue\": \"invalid_char\"}]) from None\n    return body",
                   "                       [{\"field\": \"body\", \"issue\": \"invalid_char\"}]) from None\n    return body.strip()")],
        "expect_failing": ["01.feature.whitespace_preserved"],
    },
    {
        "name": "accepts_extra_fields", "base": "01",
        "breaks": "Mass assignment: client created_at accepted",
        "edits": [('    unknown = [k for k in data if k != "body"]',
                   '    unknown = [k for k in data if k not in ("body", "id", "created_at", "updated_at")]')],
        "expect_failing": ["01.security.mass_assignment[id]", "01.security.mass_assignment[created_at]",
                           "01.security.mass_assignment[updated_at]", "01.security.mass_assignment_patch[*]"],
    },
    {
        "name": "host_clock", "base": "01",
        "breaks": "Uses the host clock, not the clock service",
        "edits": [('''    assert clock_client is not None
    r = clock_client.get("/now")
    r.raise_for_status()
    return EPOCH + timedelta(milliseconds=int(r.json()["epoch_ms"]))''',
                   '''    return datetime.now(timezone.utc)''')],
        "expect_failing": ["01.feature.updated_at_moves", "01.feature.same_body_patch_still_updates"],
    },
    {
        "name": "sql_string_concat", "base": "01",
        "breaks": "Builds SQL by concatenating strings",
        "edits": [(ORIG_CREATE + "\n\n\n" + ORIG_DB_REST, SQL_CONCAT),
                  ("    msg = await run_in_threadpool(db_get, parse_id(raw_id))",
                   "    msg = await run_in_threadpool(db_get, raw_id)")],
        "expect_failing": ["01.security.sqli_body[*]", "01.security.sqli_path[*]"],
    },
    {
        "name": "stack_trace_500", "base": "01",
        "breaks": "Leaks a traceback on bad JSON",
        "edits": [("import time\n", "import time\nimport traceback\n"),
                  ('''        raise ApiError(400, "invalid_json", "request body is not valid JSON") from None''',
                   '''        raise ApiError(500, "internal", traceback.format_exc()) from None''')],
        "expect_failing": ["01.security.no_error_leaks[*]"],
    },
    {
        "name": "no_tiebreak", "base": "02",
        "breaks": "Orders by created_at only",
        "edits": [("FROM messages ORDER BY created_at DESC, id DESC LIMIT %s",
                   "FROM messages ORDER BY created_at DESC LIMIT %s"),
                  ("ON messages (created_at DESC, id DESC)", "ON messages (created_at DESC)")],
        "expect_failing": ["02.feature.frozen_clock_tiebreak"],
    },
    {
        "name": "stale_cache_10s", "base": "02",
        "breaks": "Caches the list for 10 s",
        "edits": [('''def db_list(limit: int) -> list[dict]:
    with pool.connection() as conn:''', '''_list_cache: dict[int, tuple[float, list[dict]]] = {}


def db_list(limit: int) -> list[dict]:
    hit = _list_cache.get(limit)
    if hit and time.monotonic() - hit[0] < 10:
        return hit[1]
    _list_cache[limit] = (time.monotonic(), _db_list(limit))
    return _list_cache[limit][1]


def _db_list(limit: int) -> list[dict]:
    with pool.connection() as conn:''')],
        "expect_failing": ["02.feature.freshness_1s", "02.feature.deleted_message_disappears",
                           "02.feature.freshness_across_replicas[*]"],
    },
    {
        "name": "no_index", "base": "02",
        "breaks": "Drops the (created_at, id) index",
        "edits": [('''    (2, "CREATE INDEX IF NOT EXISTS messages_created_at_id_idx ON messages (created_at DESC, id DESC)"),\n''',
                   "")],
        "expect_failing": [],
        "caught_by": "load",  # the stage 2 load threshold
        "parked": ("no_index (dev/parked/no_index.patch) is parked: at launch size (stages 1-4) a missing index still\n"
                   "meets the load target. It comes back at stage 5, where data and traffic grow 10x."),
    },
    {
        "name": "offset_off_by_one", "base": "03",
        "breaks": "Skips offset + 1 items",
        "edits": [("            (limit, offset),\n", "            (limit, offset + 1),\n")],
        "expect_failing": ["03.feature.walk_all_pages", "03.feature.links_last_page",
                           "03.feature.links_past_the_end", "02.feature.order_newest_first",
                           "02.feature.frozen_clock_tiebreak"],
    },
    {
        "name": "next_on_last_page", "base": "03",
        "breaks": "Sets next on the final page",
        "edits": [('f"/messages?limit={limit}&offset={offset + limit}" if offset + limit < total else None',
                   'f"/messages?limit={limit}&offset={offset + limit}" if items else None')],
        "expect_failing": ["03.feature.links_last_page", "03.feature.walk_all_pages",
                           "03.feature.links_past_the_end"],
    },
    {
        "name": "no_offset_cap", "base": "03",
        "breaks": "Accepts offset=1000000",
        "edits": [("MAX_OFFSET = 10_000\n", "MAX_OFFSET = 1_000_000_000\n")],
        "expect_failing": ["03.security.deep_offset", "03.feature.offset_invalid[over_cap]"],
    },
    {
        "name": "breaking_migration", "base": "03",
        "breaks": "Stage 3 renames the body column in one step, so the old replica fails mid-rollout",
        "edits": [('''        \"\"\",\n    ),\n]\n''',
                   '''        \"\"\",\n    ),\n'''
                   '''    (4, "ALTER TABLE messages RENAME COLUMN body TO text"),\n]\n'''),
                  ('COLUMNS = "id, body, created_at, updated_at"', 'COLUMNS = "id, text, created_at, updated_at"'),
                  ('"INSERT INTO messages (body, created_at, updated_at)', '"INSERT INTO messages (text, created_at, updated_at)'),
                  ('"UPDATE messages SET body = %s, updated_at', '"UPDATE messages SET text = %s, updated_at')],
        "expect_failing": [],
        "caught_by": "rollout",  # the rollout error rate in lifecycle step 7
    },
]


MUTANTS += MUTANTS_S4


def main() -> None:
    out = PACK / "mutants"
    out.mkdir(exist_ok=True)
    chunks = []
    for m in MUTANTS:
        src = (PACK / "reference" / m["base"] / "app.py").read_text()
        new = src
        for old, rep in m["edits"]:
            assert new.count(old) == 1, f"{m['name']}: anchor occurs {new.count(old)} times: {old[:60]!r}"
            new = new.replace(old, rep)
        diff = difflib.unified_diff(src.splitlines(keepends=True), new.splitlines(keepends=True),
                                    fromfile="a/app.py", tofile="b/app.py")
        if m.get("parked"):
            # Parked mutants keep their patch under dev/parked/ and stay out of mutants.yaml.
            (PACK / "dev" / "parked" / f"{m['name']}.patch").write_text("".join(diff))
            chunks.append("".join(f"# {line}\n" for line in m["parked"].splitlines()))
            continue
        (out / f"{m['name']}.patch").write_text("".join(diff))
        entry = {"name": m["name"], "base": m["base"], "expect_failing": m["expect_failing"]}
        if m.get("caught_by"):
            entry["caught_by"] = m["caught_by"]
        chunks.append(yaml.safe_dump([entry], sort_keys=False, width=110))
    header = ("# Generated by packs/twitter/dev/make_mutants.py. Patches apply to reference/<base>.\n"
              "# expect_failing: test IDs or globs ('*' and '?' are wildcards; '[' and ']' are literal).\n"
              "# caught_by: load | rollout, for mutants caught outside pytest (expect_failing may be empty).\n")
    (out / "mutants.yaml").write_text(header + "".join(chunks))
    print(f"wrote {sum(1 for m in MUTANTS if not m.get('parked'))} mutants to {out}")


if __name__ == "__main__":
    main()
