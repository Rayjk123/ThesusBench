"""D2: run a stage's persistence/write.py and append its records to the ledger.

`write.py` defines `write(client, stage, rng) -> list[dict]` (CONTRACTS.md section 10).
The ledger is append-only: records are validated first (stage, kind, key present; keys
unique within the call and against the ledger), then appended in one locked write, so a
failing writer appends nothing.

`message_records()` is the shared body of the Twitter pack's write.py files.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import random
from pathlib import Path

import httpx


def load_writer(stage_dir: Path):
    path = Path(stage_dir) / "persistence" / "write.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"theseus_write_{abs(hash(str(path)))}", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, "write", None)
    if not callable(fn):
        raise TypeError(f"{path}: must define write(client, stage, rng) -> list[dict]")
    return fn


def existing_keys(ledger: Path) -> set[str]:
    if not ledger.exists():
        return set()
    keys = set()
    for line in ledger.read_text(encoding="utf-8").splitlines():
        if line.strip():
            keys.add(str(json.loads(line).get("key")))
    return keys


def validate(records, stage: int, ledger: Path) -> list[dict]:
    if not isinstance(records, list):
        raise TypeError(f"write() must return a list, got {type(records).__name__}")
    seen = existing_keys(ledger)
    for i, r in enumerate(records):
        if not isinstance(r, dict):
            raise TypeError(f"record {i} is {type(r).__name__}, not dict")
        for k in ("stage", "kind", "key"):
            if k not in r:
                raise ValueError(f"record {i} has no {k!r}: {r}")
        if r["stage"] != stage:
            raise ValueError(f"record {r['key']} has stage {r['stage']}, expected {stage}")
        if str(r["key"]) in seen:
            raise ValueError(f"duplicate ledger key {r['key']!r}")
        seen.add(str(r["key"]))
    return records


def append(ledger: Path, records: list[dict]) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)
    with open(ledger, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(data)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def run_writer(lb: str, stage_dir: Path, stage: int, ledger: Path, rng: random.Random,
               transport: httpx.BaseTransport | None = None) -> int:
    fn = load_writer(stage_dir)
    if fn is None:
        return 0
    from theseus.packloader import auth

    with httpx.Client(base_url=lb, timeout=30, transport=transport) as client:
        user_records: list[dict] = []
        if auth.stage_auth_on(stage_dir):
            user_records = [ledger_user(client, stage)]
            client.headers.update(auth.bearer(user_records[0]["token"]))
            client.ledger_user = user_records[0]  # type: ignore[attr-defined]  # read by message_records
        records = user_records + list(fn(client, stage, rng) or [])
    validate(records, stage, Path(ledger))
    append(Path(ledger), records)
    return len(records)


def ledger_user(client: httpx.Client, stage: int) -> dict:
    """From the pack's ``auth_from`` on, each stage's ledger write signs up its own user and
    writes as it. The record keeps the token (a test credential of the app under test) so later
    stages can check that the user and the session survived: ``{"kind": "user", "key":
    "sNN-user", "id", "username", "token"}``. The password isn't kept."""
    from theseus.packloader import auth

    username = auth.new_username(f"l{stage:02d}")
    password = auth.new_password()
    user = auth.sign_up(client, username, password)
    session = auth.log_in(client, username, password)
    return {"stage": stage, "kind": "user", "key": f"s{stage:02d}-user", "id": user["id"],
            "username": username, "token": session["token"], "expires_at": session.get("expires_at")}


# ------------------------------------------------------------ Twitter pack helper
# Bodies that exercise what a careless migration or storage layer breaks.
TRICKY = [
    "café ☕ naïve résumé",
    "  leading and trailing spaces  ",
    "tab\tand\nnewline",
    "é combining acute (two code points)",
    "👩‍💻🏳️‍🌈👍🏽 ZWJ and modifiers",
    "日本語のメッセージ と 한국어 그리고 العربية",
    "'); DROP TABLE messages;--",
    '{"$gt": ""}',
    "<script>alert(1)</script>",
    "back\\slash and \"quotes\" and 'single'",
    "%s %d {0} ${x} {{y}}",
    "\u200b zero width space",
    "😀" * 280,
    "x" * 280,
]


def _body(rng: random.Random, i: int, key: str) -> str:
    """Deterministic given rng. Every body carries its key so a mix-up is visible."""
    if i % 7 == 0:
        base = TRICKY[(i // 7) % len(TRICKY)]
    else:
        from theseus.data.seed import make_body

        base = make_body(rng, (5, 200), 0.1)
    tag = f" [{key}]"
    if len(base) + len(tag) > 280:
        base = base[: 280 - len(tag)]
    return base + tag


def message_records(client: httpx.Client, stage: int, rng: random.Random, n: int = 300,
                    edited: int = 60, deleted: int = 40, prefix: str | None = None) -> list[dict]:
    """Create `n` messages, edit `edited` of them, delete `deleted` others; return ledger records.

    Which records are edited or deleted, and every body, come from `rng`. A record keeps the
    server's id and created_at and the last body sent; `edited`/`deleted` say what happened.
    """
    if edited + deleted > n:
        raise ValueError("edited + deleted must be <= n")
    prefix = prefix or f"s{stage:02d}-m"
    recs = []
    for i in range(n):
        key = f"{prefix}-{i:06d}"
        body = _body(rng, i, key)
        r = client.post("/messages", json={"body": body})
        if r.status_code != 201:
            raise RuntimeError(f"POST /messages for {key}: {r.status_code} {r.text[:300]}")
        m = r.json()
        if m.get("body") != body:
            raise RuntimeError(f"POST /messages for {key} returned body {m.get('body')!r}, sent {body!r}")
        rec = {"stage": stage, "kind": "message", "key": key, "id": m["id"], "body": body,
               "created_at": m.get("created_at"), "edited": False, "deleted": False}
        author = getattr(client, "ledger_user", None)
        if author:
            rec["author"] = author["username"]
        recs.append(rec)
    order = list(range(n))
    rng.shuffle(order)
    for i in order[:edited]:
        rec = recs[i]
        new = _body(rng, i + 1, rec["key"] + "-e")  # i+1: edits are mostly ordinary bodies
        r = client.patch(f"/messages/{rec['id']}", json={"body": new})
        if r.status_code != 200:
            raise RuntimeError(f"PATCH {rec['key']}: {r.status_code} {r.text[:300]}")
        rec["body"] = new
        rec["edited"] = True
    for i in order[edited:edited + deleted]:
        rec = recs[i]
        r = client.delete(f"/messages/{rec['id']}")
        if r.status_code != 204:
            raise RuntimeError(f"DELETE {rec['key']}: {r.status_code} {r.text[:300]}")
        rec["deleted"] = True
    return recs
