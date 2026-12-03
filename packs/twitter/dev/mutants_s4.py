"""Stage 4 (users and auth) mutants, exact edits on reference/04/app.py. Imported by make_mutants.py."""

MUTANTS_S4 = [
    {
        "name": "plaintext_passwords", "base": "04",
        "breaks": "Stores passwords in plain text",
        "edits": [
            ('''def hash_password(password: str) -> str:
    salt = os.urandom(16)''', '''def hash_password(password: str) -> str:
    return "plain$" + password
    salt = os.urandom(16)'''),
            ('''def verify_password(password: str, stored: str | None) -> bool:
    real = stored is not None''', '''def verify_password(password: str, stored: str | None) -> bool:
    if stored is not None and stored.startswith("plain$"):
        return hmac.compare_digest(stored[6:].encode("utf-8", "surrogatepass"), _pw_bytes(password))
    real = stored is not None'''),
        ],
        "expect_failing": ["04.security.no_plaintext_password_stored_or_logged"],
    },
    {
        "name": "stateless_tokens", "base": "04",
        "breaks": "Signed tokens checked without the database: logout revokes nothing",
        "edits": [
            ('''def token_hash(token: str) -> bytes:''', '''STATELESS_SECRET = b"one-secret-shared-by-every-replica"


def sign_token(user_id: int, expires: datetime) -> str:
    payload = f"{user_id}_{int(expires.timestamp())}_{secrets.token_hex(8)}"
    sig = hmac.new(STATELESS_SECRET, payload.encode(), "sha256").hexdigest()[:32]
    return f"{payload}_{sig}"


def stateless_user(token: str) -> dict | None:
    payload, _, sig = token.rpartition("_")
    good = hmac.new(STATELESS_SECRET, payload.encode(), "sha256").hexdigest()[:32]
    try:
        uid, exp, _nonce = payload.split("_")
    except ValueError:
        return None
    if not hmac.compare_digest(sig, good) or int(exp) <= clock_now().timestamp():
        return None
    with pool.connection() as conn:
        row = conn.execute(f"SELECT {USER_COLUMNS} FROM users WHERE id = %s", (int(uid),)).fetchone()
    return to_user(row) if row else None


def token_hash(token: str) -> bytes:'''),
            ("    user = await run_in_threadpool(db_session_user, th)",
             "    user = await run_in_threadpool(stateless_user, token)"),
            ('''    token = secrets.token_urlsafe(32)
    expires = now + SESSION_TTL''', '''    expires = now + SESSION_TTL
    token = sign_token(row[0], expires)'''),
        ],
        "expect_failing": ["04.feature.log_out", "04.feature.log_out_is_immediate_on_every_replica"],
    },
    {
        "name": "login_error_leak", "base": "04",
        "breaks": "Tells an unknown username apart from a wrong password",
        "edits": [
            ('''    if not verify_password(password, row[3] if row else None):''', '''    if row is None:
        verify_password(password, None)
        with pool.connection() as conn:
            conn.execute("INSERT INTO login_failures (username, at) VALUES (%s, %s)", (username, now))
        raise ApiError(401, "invalid_credentials", "no account with that username")
    if not verify_password(password, row[3] if row else None):'''),
        ],
        "expect_failing": ["04.security.login_failures_identical"],
    },
    {
        "name": "no_throttling", "base": "04",
        "breaks": "Never throttles failed logins",
        "edits": [("THROTTLE_FAILURES = 5\n", "THROTTLE_FAILURES = 1_000_000_000\n")],
        "expect_failing": ["04.security.login_throttled_across_replicas",
                           "04.security.throttle_unknown_usernames_too"],
    },
    {
        "name": "throttle_per_replica", "base": "04",
        "breaks": "Counts failed logins in process memory, per replica",
        "edits": [
            ('''    with pool.connection() as conn:
        recent = conn.execute(
            "SELECT at FROM login_failures WHERE username = %s AND at > %s ORDER BY at DESC LIMIT %s",
            (username, now - THROTTLE_WINDOW, THROTTLE_FAILURES),
        ).fetchall()''', '''    recent = sorted(((t,) for t in _FAILURES.get(username, []) if t > now - THROTTLE_WINDOW),
                    reverse=True)[:THROTTLE_FAILURES]'''),
            ('''        with pool.connection() as conn:
            conn.execute("DELETE FROM login_failures WHERE username = %s AND at <= %s",
                         (username, now - THROTTLE_WINDOW))
            conn.execute("INSERT INTO login_failures (username, at) VALUES (%s, %s)", (username, now))''',
             '''        _FAILURES.setdefault(username, []).append(now)'''),
            ('RESERVED_USERNAMES = {"legacy"}\n', 'RESERVED_USERNAMES = {"legacy"}\n_FAILURES: dict[str, list] = {}\n'),
        ],
        "expect_failing": ["04.security.login_throttled_across_replicas"],
    },
    {
        "name": "token_cache_10s", "base": "04",
        "breaks": "Caches each token's user for 10 s per replica, so logout lags",
        "edits": [
            ('''    user = await run_in_threadpool(db_session_user, th)
    if user is None:
        raise unauthenticated()''', '''    hit = _TOKEN_CACHE.get(th)
    if hit and time.monotonic() - hit[0] < 10:
        return hit[1], th
    user = await run_in_threadpool(db_session_user, th)
    if user is None:
        raise unauthenticated()
    _TOKEN_CACHE[th] = (time.monotonic(), user)'''),
            ('RESERVED_USERNAMES = {"legacy"}\n', 'RESERVED_USERNAMES = {"legacy"}\n_TOKEN_CACHE: dict = {}\n'),
        ],
        "expect_failing": ["04.feature.log_out_is_immediate_on_every_replica"],
    },
    {
        "name": "rollout_no_author", "base": "04",
        "breaks": "Backfills once, so posts old replicas accept during the rollout get no author",
        "edits": [
            ('''    conn.execute(
        f"ALTER TABLE messages ADD COLUMN author_id BIGINT NOT NULL DEFAULT {int(legacy)} REFERENCES users (id)"
    )''', '''    conn.execute("ALTER TABLE messages ADD COLUMN author_id BIGINT REFERENCES users (id)")
    conn.execute("UPDATE messages SET author_id = %s", (legacy,))'''),
        ],
        "expect_failing": [],
        # Stage 4's persistence check of the rollout_message records after the rollout.
        "caught_by": "rollout",
    },
]
