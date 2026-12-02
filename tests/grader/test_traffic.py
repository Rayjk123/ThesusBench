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
