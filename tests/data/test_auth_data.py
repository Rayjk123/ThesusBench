"""Accounts in the data layer (pack.yaml auth_from): seeded users and Zipf authors, the ledger
user, and the rollout into the first auth stage."""
import json
import random
from collections import Counter
from pathlib import Path

import yaml

from tests.data.fakes import FakeStack
from theseus.data import ledger as L
from theseus.data import rollout as R
from theseus.data import seed as S
from theseus.packloader import auth


def _pack(tmp_path, auth_from=4):
    root = tmp_path / "pack"
    (root / "stages").mkdir(parents=True)
    (root / "pack.yaml").write_text(yaml.safe_dump({"id": "p", "auth_from": auth_from}))
    for name in ("03-old", "04-auth"):
        (root / "stages" / name / "persistence").mkdir(parents=True)
        (root / "stages" / name / "persistence" / "write.py").write_text(
            "from theseus.data.ledger import message_records\n"
            "def write(client, stage, rng):\n"
            "    return message_records(client, stage, rng, n=10, edited=2, deleted=2)\n")
    return root / "stages"


def test_stage_auth_on_and_crossing(tmp_path):
    st = _pack(tmp_path)
    assert not auth.stage_auth_on(st / "03-old") and auth.stage_auth_on(st / "04-auth")
    assert R.crossing_auth(st / "03-old") == 4
    assert R.crossing_auth(st / "04-auth") is None
    assert R.crossing_auth(None) is None
    recs = R.rollout_records(4, [7, 9])
    assert recs[0] == {"stage": 4, "kind": "rollout_message", "key": "s04-r-7", "id": 7, "anonymous": True}


def test_usernames_fit_the_convention():
    names = {auth.new_username(p) for p in ("g", "l04", "x" * 10, "") for _ in range(50)}
    assert len(names) == 200 and all(auth.USERNAME_RE.match(n) for n in names)
    assert auth.derived_password("seed000001") == auth.derived_password("seed000001")


def test_ledger_writes_as_a_ledger_user(tmp_path):
    st = _pack(tmp_path)
    fs = FakeStack(stage=4)
    ledger = tmp_path / "ledger.jsonl"
    n = L.run_writer("http://app", st / "04-auth", 4, ledger, random.Random(1), transport=fs.app_transport())
    recs = [json.loads(x) for x in ledger.read_text().splitlines()]
    assert n == 11 and recs[0]["kind"] == "user" and recs[0]["key"] == "s04-user"
    user = recs[0]
    assert auth.USERNAME_RE.match(user["username"]) and fs.tokens[user["token"]] == user["username"]
    assert "password" not in user
    msgs = [r for r in recs if r["kind"] == "message"]
    assert all(r["author"] == user["username"] for r in msgs)
    assert all(m["author"]["username"] == user["username"] for m in fs.msgs.values())
    # A stage before auth_from writes anonymously, with no user record.
    fs3 = FakeStack(stage=3)
    L.run_writer("http://app", st / "03-old", 3, tmp_path / "l3.jsonl", random.Random(1),
                 transport=fs3.app_transport())
    assert all(json.loads(x)["kind"] == "message" and "author" not in json.loads(x)
               for x in (tmp_path / "l3.jsonl").read_text().splitlines())


def test_seed_users_then_zipf_authors(tmp_path):
    fs = FakeStack(stage=4)
    d = tmp_path / "stages" / "04-x"
    (d / "seed").mkdir(parents=True)
    (d / "seed" / "spec.yaml").write_text(yaml.safe_dump({
        "users": {"target_total": 40, "concurrency": 4},
        "messages": {"target_total": 2000, "batch": 500, "span": "1d", "authors": {"s": 1.2}}}))
    spec = S.load_spec(d)
    assert spec.users.target_total == 40 and spec.zipf_s == 1.2
    out = S.run_seed("http://app", "http://clock", spec, tmp_path / "state.json", tmp_path / "out",
                     random.Random(3), app_transport=fs.app_transport(), clock_transport=fs.clock_transport(),
                     auth=True)
    state = json.loads((tmp_path / "state.json").read_text())
    assert len(state["users"]) == 40 and out["users"]["created"] == 40 and out["created"] == 2000
    assert all(u["token"] in fs.tokens for u in state["users"])
    by_author = Counter(m["author"]["username"] for m in fs.msgs.values())
    top = by_author.most_common()
    assert top[0][0] == S.seed_username(0)          # rank 1 posts the most
    assert top[0][1] > 5 * (2000 / 40)               # far more than an even share
    # A top-up is a no-op for users; more users only adds the difference.
    spec.users.target_total = 50
    out2 = S.run_seed("http://app", "http://clock", spec, tmp_path / "state.json", tmp_path / "out",
                      random.Random(4), app_transport=fs.app_transport(), clock_transport=fs.clock_transport(),
                      auth=True)
    assert out2["users"]["created"] == 10 and out2["created"] == 0 and fs.signups == 50


def test_seed_users_logs_in_when_name_exists(tmp_path):
    fs = FakeStack(stage=4)
    with __import__("httpx").Client(base_url="http://app", transport=fs.app_transport()) as c:
        auth.sign_up(c, S.seed_username(0), auth.derived_password(S.seed_username(0)))
    users, info = S.seed_users("http://app", S.UsersSpec(target_total=3, concurrency=2), [],
                               transport=fs.app_transport())
    assert [u["username"] for u in users] == [S.seed_username(i) for i in range(3)] and info["failed"] == 0


def test_twitter_stage4_seed_spec():
    p = Path(__file__).resolve().parents[2] / "packs" / "twitter" / "stages" / "04-users-auth"
    spec = S.load_spec(p)
    assert spec.target_total == 10_000 and spec.users.target_total == 1000
    assert auth.stage_auth_on(p)


def test_seed_progress_is_opt_in_and_reports_counts_only(monkeypatch, capsys):
    monkeypatch.delenv("THESEUS_SEED_PROGRESS", raising=False)
    S.seed_progress("follows", 10000, 200001, 9999)
    assert not capsys.readouterr().err
    monkeypatch.setenv("THESEUS_SEED_PROGRESS", "1")
    S.seed_progress("follows", 10000, 200001, 9999)
    S.seed_progress("follows", 10001, 200001, 10000)
    S.seed_progress("user attempts", 10112, 200002, 9728)
    fs = FakeStack(stage=4)
    S.seed_users("http://app", S.UsersSpec(target_total=3, concurrency=2), [], transport=fs.app_transport())
    assert capsys.readouterr().err.splitlines() == [
        "Reference seed | follows 10000/200001",
        "Reference seed | user attempts 10112/200002",
        "Reference seed | user attempts 3/3",
    ]


def test_follow_progress_counts_completed_edges_not_retries(monkeypatch, capsys):
    import httpx

    from theseus.data.follow_seed import seed_follows

    monkeypatch.setenv("THESEUS_SEED_PROGRESS", "1")
    codes = iter((503, 204, 204))
    transport = httpx.MockTransport(lambda request: httpx.Response(next(codes)))
    users = [{"username": f"private{i}", "token": "private"} for i in range(3)]
    spec = S.FollowsSpec(target_total=2, largest_inbound=2, max_outbound=1, concurrency=1)
    assert seed_follows("http://app", spec, users, transport)["ensured"] == 2
    assert capsys.readouterr().err == "Reference seed | follows 2/2\n"
