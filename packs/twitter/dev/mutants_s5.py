"""Stage 5 (cursor paging) mutants, exact edits on reference/05/app.py. Imported by make_mutants.py.

The spec's list (Twitter stages 4-7 tab, "Harness and pack work"): a cursor holding only the last
id, no tie-break, cursors in process memory, offset still accepted, and the parked no_index. Plus
three more: unsigned cursors (tamperable), cursors not tied to their list, and a per-user list
that shows everyone's messages; and no_author_index, which only the load catches.
"""

KEYSET = '''        where.append("(m.created_at, m.id) < (%s, %s)")
        args += [after[0], after[1]]'''

MUTANTS_S5 = [
    {
        "name": "no_index", "base": "05",
        "breaks": "Drops the (created_at, id) index: every list page sorts the whole table",
        "edits": [('''    (2, "CREATE INDEX IF NOT EXISTS messages_created_at_id_idx ON messages (created_at DESC, id DESC)"),\n''',
                   "")],
        "expect_failing": [],
        "caught_by": "load",  # stage 5's p95 at 100,000 messages and 300 requests per second
    },
    {
        "name": "no_author_index", "base": "05",
        "breaks": "Omits the author index and filters the global message stream in the app. "
                  "Sparse author pages spend database and app time moving unrelated messages.",
        "edits": [('''    conn.execute("CREATE INDEX IF NOT EXISTS messages_author_created_at_id_idx"
                 " ON messages (author_id, created_at DESC, id DESC)")\n''', ""),
                  ('''    if author_id is not None:
        where.append("m.author_id = %s")
        args.append(author_id)
    if after is not None:''', '''    if after is not None:'''),
                  ('''           + " ORDER BY m.created_at DESC, m.id DESC LIMIT %s")
    with pool.connection() as conn:
        return conn.execute(sql, (*args, limit + 1)).fetchall()''',
                   '''           + " ORDER BY m.created_at DESC, m.id DESC")
    with pool.connection() as conn:
        if author_id is None:
            return conn.execute(sql + " LIMIT %s", (*args, limit + 1)).fetchall()
        # Filter a shared, ordered feed in the application before applying the page limit.
        # Stream it to avoid materializing every message in application memory.
        page = []
        with conn.cursor(name="author_page") as cur:
            cur.execute(sql, args)
            for row in cur:
                if row[4] == author_id:
                    page.append(row)
                    if len(page) == limit + 1:
                        break
        return page''')],
        "expect_failing": [],
        "caught_by": "load",
    },
    {
        "name": "cursor_last_id_only", "base": "05",
        "breaks": "The cursor holds only the last id; the next page looks its position up, so it "
                  "breaks when that message is deleted",
        "edits": [(KEYSET, '''        where.append("(m.created_at, m.id) < (SELECT c.created_at, c.id FROM messages c WHERE c.id = %s)")
        args += [after[1]]''')],
        "expect_failing": ["05.feature.delete_last_item_of_page"],
    },
    {
        "name": "cursor_no_tiebreak", "base": "05",
        "breaks": "Keyset on created_at alone: messages sharing a timestamp are skipped",
        "edits": [(KEYSET, '''        where.append("m.created_at < %s")
        args += [after[0]]''')],
        "expect_failing": ["05.feature.frozen_clock_ties"],
    },
    {
        "name": "cursor_in_memory", "base": "05",
        "breaks": "Cursors are random keys into a dict in process memory",
        "edits": [
            ('''def encode_cursor(scope: str, created_at: datetime, mid: int) -> str:''',
             '''_CURSORS: dict[str, tuple] = {}


def encode_cursor(scope: str, created_at: datetime, mid: int) -> str:
    token = secrets.token_urlsafe(24)
    _CURSORS[token] = (scope, created_at, mid)
    return token


def _unused_encode_cursor(scope: str, created_at: datetime, mid: int) -> str:'''),
            ('''    """(created_at, id) of a cursor this service issued for this list, or ApiError 400."""''',
             '''    """(created_at, id) of a cursor this service issued for this list, or ApiError 400."""
    hit = _CURSORS.get(raw)
    if hit is None or hit[0] != scope:
        raise invalid_cursor()
    return hit[1], hit[2]'''),
        ],
        "expect_failing": ["05.feature.alternate_replicas", "05.feature.cursor_survives_restart"],
    },
    {
        "name": "offset_still_accepted", "base": "05",
        "breaks": "Ignores offset instead of refusing it",
        "edits": [
            ('''    if any(key == "offset" or key.startswith("offset[") for key in request.query_params):
        raise ApiError(400, "offset_not_supported",''',
             '''    if False and any(key == "offset" for key in request.query_params):
        raise ApiError(400, "offset_not_supported",'''),
        ],
        "expect_failing": ["05.retirement.offset_not_supported[*]", "05.retirement.offset_checked_first"],
    },
    {
        "name": "cursor_unsigned", "base": "05",
        "breaks": "Never checks the cursor's signature, so an altered cursor is accepted",
        "edits": [("    if m is None or not hmac.compare_digest(_sign(m.group(1)), m.group(2)):",
                   "    if m is None:")],
        "expect_failing": ["05.feature.tampered_cursor_every_position"],
    },
    {
        "name": "cursor_any_list", "base": "05",
        "breaks": "A cursor isn't tied to its list: one from another list is accepted",
        "edits": [("    if version != 1 or got_scope != scope or type(micros)",
                   "    if version != 1 or type(micros)")],
        "expect_failing": ["05.feature.foreign_cursors", "05.security.cursor_from_another_endpoint"],
    },
    {
        "name": "user_list_shows_all", "base": "05",
        "breaks": "The per-user list ignores the user and lists everyone's messages",
        "edits": [('''    if author_id is not None:
        where.append("m.author_id = %s")''', '''    if False:
        where.append("m.author_id = %s")''')],
        "expect_failing": ["05.feature.user_list_only_their_messages"],
    },
]
