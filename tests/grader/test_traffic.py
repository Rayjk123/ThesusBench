"""The Traffic section appended to tickets (theseus/packloader/traffic.py)."""
from pathlib import Path

import yaml

from theseus.packloader import load_pack
from theseus.packloader.traffic import traffic_section

ROOT = Path(__file__).resolve().parents[2]


def _stage(root: Path, name: str, rate: int, messages: int | None, **thr) -> Path:
    d = root / name
    (d / "load").mkdir(parents=True)
    (d / "load" / "mix.js").write_text("export default function () {}\n")
    (d / "load" / "load.yaml").write_text(yaml.safe_dump({
        "script": "mix.js", "rate": rate, "duration": "120s",
        "mix": {"list": 60, "get": 40}, "thresholds": {"p95_ms": 50, **thr}}))
    if messages is not None:
        (d / "seed").mkdir()
        (d / "seed" / "spec.yaml").write_text(yaml.safe_dump({"messages": {"target_total": messages}}))
    return d


def test_matches_load_yaml_and_seed(tmp_path):
    d = _stage(tmp_path, "01-a", 30, 10000, p95_of=["list"], error_rate=0.001)
    t = traffic_section(d)
    assert "about 10,000 messages" in t
    assert "30 requests per second: 60% list, 40% read one message" in t
    assert "95% of list requests answered within 50 ms" in t
    assert "0.1%" in t
    assert "growing" not in t


def test_growth_is_called_out_and_seed_is_inherited(tmp_path):
    _stage(tmp_path, "01-a", 30, 10000)
    flat = _stage(tmp_path, "02-b", 30, None)          # inherits stage 1's seed
    big = _stage(tmp_path, "03-c", 300, 100000)
    assert "growing" not in traffic_section(flat)
    assert "about 10,000 messages" in traffic_section(flat)
    t = traffic_section(big)
    assert "traffic is up 10x" in t and "10x as many messages" in t


def test_no_load_yaml_no_section(tmp_path):
    (tmp_path / "01-a").mkdir()
    assert traffic_section(tmp_path / "01-a") == ""


def test_twitter_tickets_end_with_traffic():
    p = load_pack(ROOT / "packs" / "twitter")
    for st in p.stages:
        assert "## Traffic" in p.render_ticket(st.number)


def test_auth_stage_tokens_and_login_target(tmp_path):
    d = tmp_path / "04-a"
    (d / "load").mkdir(parents=True)
    (d / "load" / "auth.js").write_text("export default function () {}\n")
    (d / "load" / "load.yaml").write_text(yaml.safe_dump({
        "script": "auth.js", "rate": 30, "duration": "120s", "tokens": 200,
        "mix": {"list": 70, "post": 20, "patch": 5, "login": 5},
        "thresholds": {"p95_ms": 100, "p95_of": ["list", "post", "patch"],
                       "p95_by_name": {"login": 500}, "error_rate": 0.001}}))
    (d / "seed").mkdir()
    (d / "seed" / "spec.yaml").write_text(yaml.safe_dump({"users": {"target_total": 1000},
                                                          "messages": {"target_total": 10000}}))
    t = traffic_section(d)
    assert "about 1,000 users" in t and "about 10,000 messages" in t
    assert "70% list, 20% create, 5% " in t and "5% edit" in t and "5% log in" in t
    assert "about 200 signed-in users" in t
    assert "95% of list requests, creates and edits answered within 100 ms" in t
    assert "95% of logins answered within 500 ms" in t


def test_aggregate_p95_includes_named_buckets_without_explicit_scope(tmp_path):
    d = _stage(tmp_path, "01-a", 30, None, p95_by_name={"get": 500})
    assert "95% of all requests combined answered within 50 ms" in traffic_section(d)
    assert "95% of reads of one message answered within 500 ms" in traffic_section(d)


def test_cursor_walks(tmp_path):
    d = tmp_path / "05-a"
    (d / "load").mkdir(parents=True)
    (d / "load" / "cursor.js").write_text("export default function () {}\n")
    doc = {"script": "cursor.js", "rate": 300, "duration": "120s", "walk": {"max_pages": 200, "limit": 20},
           "mix": {"walk": 40, "list": 25, "user_list": 15, "post": 20},
           "thresholds": {"p95_ms": 50, "p95_of": ["list", "walk", "user_list", "post"],
                          "p95_by_name": {"walk_deep": 50}}}
    (d / "load" / "load.yaml").write_text(yaml.safe_dump(doc))
    t = traffic_section(d)
    assert "40% load more (next page with a cursor)" in t and "15% list one user's messages" in t
    assert "up to page 200 at 20 messages a page" in t
    assert "95% of cursor pages 100 and deeper answered within 50 ms" in t

    from theseus.load.runner import k6_env
    from theseus.load.spec import LoadSpecError, load_spec

    env = k6_env(load_spec(d / "load" / "load.yaml"))
    assert (env["WALK_PAGES"], env["WALK_LIMIT"]) == (200, 20)
    del doc["walk"]
    (d / "load" / "load.yaml").write_text(yaml.safe_dump(doc))
    import pytest

    with pytest.raises(LoadSpecError, match="walk"):
        load_spec(d / "load" / "load.yaml")
