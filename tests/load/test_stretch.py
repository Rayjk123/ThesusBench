from pathlib import Path

import pytest

from theseus.load.spec import find_spec
from theseus.load.stretch import score, targets
from theseus.packloader.traffic import traffic_section

STAGES = Path(__file__).resolve().parents[2] / "packs/twitter/stages"


@pytest.mark.parametrize("stage", range(1, 31))
def test_stretch_tickets_and_boundaries(stage):
    folder = next(STAGES.glob(f"{stage:02d}-*"))
    spec = find_spec(folder)
    assert spec.stretch
    ticket = traffic_section(folder)
    assert "Advanced (+1" in ticket and "Exceptional (+2" in ticket
    for exceptional in (False, True):
        limits = targets(spec, exceptional)
        extra = {"spec": vars(spec), "dropped_iterations": 0,
                 "checks": [{"name": k, "value": v, "met": True}
                            for k, v in limits.items() if k != "recovery_s"],
                 "chaos_recovery": [{"recovery_s": limits["recovery_s"]} for _ in spec.chaos]}
        expected = 2 if exceptional else 1
        assert score(spec, extra)["points"] == expected
        for check in extra["checks"]:
            value = check["value"]
            check["value"] += 0.00001
            assert score(spec, extra)["points"] < expected
            check["value"] = value
        assert score(spec, dict(extra, dropped_iterations=1))["points"] == 0
        assert score(spec, dict(extra, checks=[])) is None
        assert score(spec, dict(extra, spec={})) is None
        if spec.chaos:
            assert score(spec, dict(extra, chaos_recovery=[])) is None
            extra["chaos_recovery"][0]["recovery_s"] += 0.01
            assert score(spec, extra)["points"] < expected
