"""E2: clock semantics, in-process (no Docker)."""
import pytest
from starlette.testclient import TestClient

from theseus.clock.service import (
    Clock,
    format_ms,
    make_admin_app,
    make_public_app,
    parse_iso,
)


class FakeTime:
    def __init__(self, wall=1_767_605_400_000):
        self.wall = wall
        self.mono = 0

    def tick(self, ms):
        self.wall += ms
        self.mono += ms


@pytest.fixture
def ft():
    return FakeTime()


@pytest.fixture
def clock(ft):
    return Clock(wall_ms=lambda: ft.wall, mono_ms=lambda: ft.mono)


def test_format_roundtrip():
    assert format_ms(1767605400000) == "2026-01-05T09:30:00.000Z"
    assert parse_iso("2026-01-05T09:30:00.000Z") == 1767605400000
    assert parse_iso("2026-01-05T10:30:00.123+01:00") == 1767605400123
    assert format_ms(1767605400007) == "2026-01-05T09:30:00.007Z"


def test_running_follows_real_time(clock, ft):
    a = clock.now_ms()
    ft.tick(250)
    assert clock.now_ms() == a + 250


def test_freeze_null_holds_current_time(clock, ft):
    ft.tick(10)
    t = clock.now_ms()
    clock.freeze(None)
    ft.tick(5000)
    assert clock.now_ms() == t
    assert clock.state()["frozen"] is True


def test_freeze_at_explicit(clock, ft):
    at = parse_iso("2026-01-05T09:30:00.000Z") - 86_400_000  # in the past is allowed
    clock.freeze(at)
    ft.tick(1000)
    assert clock.now_ms() == at


def test_advance_frozen_and_running(clock, ft):
    clock.freeze(None)
    t = clock.now_ms()
    clock.advance(60_000)
    assert clock.now_ms() == t + 60_000
    clock.resume()
    ft.tick(100)
    assert clock.now_ms() == t + 60_100
    clock.advance(1000)
    assert clock.now_ms() == t + 61_100
    with pytest.raises(ValueError):
        clock.advance(-1)


def test_resume_does_not_jump(clock, ft):
    clock.freeze(None)
    t = clock.now_ms()
    ft.tick(10_000)
    clock.resume()
    assert clock.now_ms() == t
    ft.tick(5)
    assert clock.now_ms() == t + 5
    assert clock.state()["frozen"] is False


def test_reset_back_to_real_time(clock, ft):
    clock.freeze(None)
    clock.advance(3_600_000)
    clock.reset()
    st = clock.state()
    assert st == {"frozen": False, "now": format_ms(ft.wall), "offset_ms": 0}


def test_monotonic_under_wall_clock_step_back(clock, ft):
    a = clock.now_ms()
    ft.wall -= 10_000  # host NTP step; mono keeps going
    ft.mono += 1
    assert clock.now_ms() >= a


def test_monotonic_random_sequence(clock, ft):
    import random

    rnd = random.Random(7)
    last = clock.now_ms()
    for _ in range(2000):
        op = rnd.choice(["tick", "freeze", "advance", "resume", "now", "jitter"])
        if op == "tick":
            ft.tick(rnd.randint(0, 50))
        elif op == "freeze":
            clock.freeze(None)
        elif op == "advance":
            clock.advance(rnd.randint(0, 1000))
        elif op == "resume":
            clock.resume()
        elif op == "jitter":
            ft.wall += rnd.randint(-100, 100)
        cur = clock.now_ms()
        assert cur >= last
        last = cur


def test_http_contract(clock, ft):
    pub = TestClient(make_public_app(clock))
    adm = TestClient(make_admin_app(clock))
    r = pub.get("/now").json()
    assert set(r) == {"now", "epoch_ms"} and r["now"].endswith("Z") and len(r["now"]) == 24
    assert adm.post("/admin/freeze", json={"at": "2026-01-05T09:30:00.000Z"}).status_code == 200
    assert pub.get("/now").json() == {"now": "2026-01-05T09:30:00.000Z", "epoch_ms": 1767605400000}
    assert adm.post("/admin/advance", json={"ms": 60000}).status_code == 200
    assert pub.get("/now").json()["now"] == "2026-01-05T09:31:00.000Z"
    assert adm.post("/admin/advance", json={"ms": -1}).status_code == 400
    assert adm.post("/admin/advance", json={"ms": "x"}).status_code == 400
    assert adm.post("/admin/freeze", json={"at": "nonsense"}).status_code == 400
    st = adm.get("/admin/state").json()
    assert st["frozen"] is True and st["now"] == "2026-01-05T09:31:00.000Z" and isinstance(st["offset_ms"], int)
    adm.post("/admin/resume")
    assert adm.get("/admin/state").json()["frozen"] is False
    adm.post("/admin/freeze", json={"at": None})
    assert adm.get("/admin/state").json()["frozen"] is True
    adm.post("/admin/reset")
    assert adm.get("/admin/state").json()["offset_ms"] == 0
    # public port has no admin routes
    assert pub.post("/admin/reset").status_code in (404, 405)


def test_admin_token_required_when_set(clock):
    adm = TestClient(make_admin_app(clock, token="s3cret"))
    assert adm.get("/admin/state").status_code == 403
    assert adm.post("/admin/freeze", json={"at": None}).status_code == 403
    assert adm.get("/admin/state", headers={"X-Clock-Admin-Token": "s3cret"}).status_code == 200
