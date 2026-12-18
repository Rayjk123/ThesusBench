from pathlib import Path

from theseus.load.cohorts import paired
from theseus.load.spec import find_spec

PACK = Path(__file__).resolve().parents[2] / "packs/twitter/stages"
SPEC = find_spec(PACK / "27-ranking-experiment")


def test_trace_is_identical_after_rollback():
    assert SPEC.paired_feeds
    for name in ("load.yaml", "communities.js"):
        assert (SPEC.dir / name).read_bytes() == (PACK / "28-ranking-rollback/load" / name).read_bytes()


def test_paired_trials_measure_each_cohort_and_detect_missing_or_slow_reads():
    rows = []
    for i, delta in enumerate((4, 3, -2)):
        for group in ("control", "experiment"):
            for op in ("feed", "celebrity_post"):
                rows.append({"n": op, "cohort": group, "t": (15 + i * 35) * 1000, "ok": 1,
                             "d": 10 if group == "control" else 10 + delta,
                             "small": 3, "entries": 4})
    result, checks = paired(rows, 0, SPEC)
    assert all(c.met for c in checks)
    assert result["median_difference_ms"] == 3
    assert result["trials"][1]["experiment"]["small_share"] == 0.75
    rows[0]["d"] = 60
    assert not paired(rows, 0, SPEC)[1][0].met
    rows[0]["ok"] = 0
    result, checks = paired(rows, 0, SPEC)
    assert result["median_difference_ms"] is None
    assert result["trials"][0]["control"]["errors"] == 1
    assert not all(c.met for c in checks)
