import json
import time

import pytest

from tests.data.fakes import FakeStack
from theseus.data import api
from theseus.data.traffic import HostTraffic
from theseus.env import api as env_api
from theseus.load import api as load_api


@pytest.fixture
def stack(monkeypatch):
    fs = FakeStack(stage=2)
    monkeypatch.setattr(env_api, "endpoints", lambda s: {"lb": "http://app", "clock_admin": "http://clock"})
    monkeypatch.setattr(load_api, "background",
                        lambda s, d, rate_scale=0.1: HostTraffic("http://app", rps=50, transport=fs.app_transport()))
    monkeypatch.setattr("theseus.data.rollout.SETTLE_S", 0.3)
    return fs


def _deploy(fs, ok=True, outage_s=0.0):
    def deploy(stack, image, health_timeout_s=120):
        if outage_s:
            fs.down = True
            time.sleep(outage_s)
            fs.down = False
        return ok
    return deploy


def test_clean_rollout_records_traffic(stack, monkeypatch, tmp_path):
    monkeypatch.setattr(env_api, "rolling_deploy", _deploy(stack))
    r = api.rollout("dt-x", "img:2", tmp_path, tmp_path / "out")
    assert r.ok and not r.rolled_back and r.requests > 10 and r.errors == 0 and r.error_rate == 0
    j = json.loads((tmp_path / "out" / "rollout.json").read_text())
    assert j["traffic"] == "background" and j["requests"] == r.requests


def test_errors_during_deploy_are_counted(stack, monkeypatch, tmp_path):
    monkeypatch.setattr(env_api, "rolling_deploy", _deploy(stack, outage_s=0.5))
    r = api.rollout("dt-x", "img:3", tmp_path, tmp_path / "out")
    assert r.ok and r.errors > 5 and 0 < r.error_rate < 1
    assert json.loads((tmp_path / "out" / "rollout.json").read_text())["error_samples"][0]["status"] == 503


def test_failed_deploy_is_a_rollback(stack, monkeypatch, tmp_path):
    monkeypatch.setattr(env_api, "rolling_deploy", _deploy(stack, ok=False))
    r = api.rollout("dt-x", "img:bad", tmp_path, tmp_path / "out")
    assert not r.ok and r.rolled_back


def test_no_previous_stage_means_no_traffic(stack, monkeypatch, tmp_path):
    monkeypatch.setattr(env_api, "rolling_deploy", _deploy(stack))
    r = api.rollout("dt-x", "img:1", None, tmp_path / "out")
    assert r.ok and r.requests == 0 and r.error_rate == 0.0


def test_background_not_implemented_still_deploys(monkeypatch, tmp_path):
    def stub(*a, **k):
        raise NotImplementedError
    monkeypatch.setattr(load_api, "background", stub)
    monkeypatch.setattr(env_api, "rolling_deploy", lambda *a, **k: True)
    r = api.rollout("dt-x", "img:2", tmp_path, tmp_path / "out")
    assert r.ok and r.requests == 0
    assert json.loads((tmp_path / "out" / "rollout.json").read_text())["traffic"] == "unavailable"


def test_deploy_exception_stops_traffic_and_writes_json(stack, monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("docker died")
    monkeypatch.setattr(env_api, "rolling_deploy", boom)
    with pytest.raises(RuntimeError):
        api.rollout("dt-x", "img:2", tmp_path, tmp_path / "out")
    j = json.loads((tmp_path / "out" / "rollout.json").read_text())
    assert "docker died" in j["exception"] and not j["ok"] and not j["rolled_back"]
