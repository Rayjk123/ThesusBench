"""Layer 2, G2: the plugin run with pytester on sample test files. Markers, test IDs
and suite selection must pick exactly the expected tests; results must validate."""
from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from theseus.grader import results as res

pytest_plugins = ["pytester"]

OPENAPI = """\
openapi: 3.0.3
info: {title: t, version: "1"}
paths:
  /ping:
    get:
      responses:
        "200":
          description: ok
          content:
            application/json:
              schema: {type: object, required: [ok], properties: {ok: {type: boolean}}}
"""

PACK_YAML = """\
id: mini
name: Mini
version: "1"
stages:
  - {number: 1, slug: a, title: A}
  - {number: 2, slug: b, title: B}
  - {number: 3, slug: c, title: C}
"""

FILES = {
    "stages/01-a/tests/feature/test_a.py": """
        import pytest
        pytestmark = pytest.mark.stage(1)

        def test_one(): pass

        @pytest.mark.critical
        def test_old_thing(): pass

        @pytest.mark.parametrize("x", [1, 2], ids=["p1", "p2"])
        def test_param(x): pass

        @pytest.mark.needs_empty
        def test_empty(): pass

        @pytest.mark.serial
        def test_ser(): pass

        def helper_not_a_test(): pass
    """,
    "stages/01-a/tests/security/test_s.py": """
        import pytest
        pytestmark = pytest.mark.stage(1)
        def test_sec(): pass
    """,
    "stages/01-a/tests/retirement/test_r.py": """
        import pytest
        pytestmark = pytest.mark.stage(1)
        def test_r(): pass
    """,
    # no stage marker: stage comes from stages/02-b; suite marker overrides the folder
    "stages/02-b/tests/feature/test_b.py": """
        import pytest
        def test_two(): pass

        @pytest.mark.suite("security")
        def test_marked_sec(): pass
    """,
    "stages/03-c/tests/feature/test_c.py": """
        import pytest
        pytestmark = [pytest.mark.stage(3), pytest.mark.suite("feature")]
        def test_three(): pass
    """,
    "stages/03-c/tests/retirement/test_rc.py": """
        import pytest
        pytestmark = pytest.mark.stage(3)
        def test_old_gone(): pass
    """,
    "stages/03-c/retires.yaml": """
        retires: ["01.feature.old_*"]
        reason: replaced
    """,
    "reference/03/test_ref.py": """
        def test_never(): raise AssertionError("reference tests must not be collected")
    """,
    "mutants/test_mut.py": """
        def test_never(): raise AssertionError("mutants must not be collected")
    """,
}

STAGE1 = {
    "feature": ["01.feature.empty", "01.feature.old_thing", "01.feature.one", "01.feature.param[p1]",
                "01.feature.param[p2]", "01.feature.ser"],
    "retirement": ["01.retirement.r"],
    "security": ["01.security.sec"],
    "regression": [],
    "persistence": [],
}
STAGE3 = {
    "feature": ["03.feature.three"],
    "retirement": ["03.retirement.old_gone"],
    "security": [],
    "regression": ["01.feature.empty", "01.feature.one", "01.feature.param[p1]", "01.feature.param[p2]",
                   "01.feature.ser", "01.security.sec", "02.feature.two", "02.security.marked_sec"],
    "persistence": [],
}


@pytest.fixture
def mini(pytester):
    files = {"pack.yaml": PACK_YAML}
    for n in ("01-a", "02-b", "03-c"):
        files[f"stages/{n}/openapi.yaml"] = OPENAPI
    files.update({k: textwrap.dedent(v) for k, v in FILES.items()})
    for rel, text in files.items():
        p = pytester.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return pytester.path


def collect(pytester, pack, stage, *extra):
    rec = pytester.path / f"rec-{stage}-{abs(hash(extra))}.json"
    r = pytester.runpytest("--collect-only", "-p", "no:cacheprovider", "--import-mode=importlib",
                           str(pack), "--theseus-pack", str(pack), "--theseus-stage", str(stage),
                           "--theseus-records", str(rec), *extra)
    return r, json.loads(rec.read_text())


def by_suite(selected):
    out = {s: [] for s in ("feature", "regression", "retirement", "persistence", "security")}
    for t in selected:
        out[t["result_suite"]].append(t["id"])
    return {k: sorted(v) for k, v in out.items()}


@pytest.mark.parametrize("stage,expected", [(1, STAGE1), (3, STAGE3)])
def test_suite_selection(pytester, mini, stage, expected):
    r, d = collect(pytester, mini, stage)
    assert d["errors"] == []
    assert by_suite(d["selected"]) == expected
    assert "never" not in r.stdout.str()


def test_twitter_password_scan_is_an_isolated_critical_regression(pytester):
    pack = Path(__file__).resolve().parents[2] / "packs/twitter"
    security = pack / "stages/04-users-auth/tests/security/test_s4_security.py"
    records = pytester.path / "security.json"
    pytester.runpytest("--collect-only", "--import-mode=importlib", str(security),
                       "--theseus-pack", str(pack), "--theseus-stage", "6",
                       "--theseus-records", str(records))
    selected = json.loads(records.read_text())["selected"]
    scan, = [t for t in selected if t["id"] == "04.security.no_plaintext_password_stored_or_logged"]
    assert scan["batch"] == "serial"
    assert scan["critical"] and scan["result_suite"] == "regression"


def test_stage2_regression_and_no_retirement_yet(pytester, mini):
    _, d = collect(pytester, mini, 2)
    s = by_suite(d["selected"])
    assert s["feature"] == ["02.feature.two"]
    assert s["security"] == ["02.security.marked_sec"]
    assert "01.feature.old_thing" in s["regression"]  # retired only from stage 3 on
    assert "01.retirement.r" not in s["regression"]


def test_skipped_security_regression_errors_and_retired_security_is_excluded(pytester, mini):
    (mini / "stages/01-a/tests/security/test_s.py").write_text(
        "import pytest\n@pytest.mark.skip\ndef test_sec(): pass\n")
    (mini / "stages/02-b/tests/feature/test_b.py").write_text(
        "import pytest\n@pytest.mark.suite('security')\n@pytest.mark.serial\n"
        "@pytest.mark.xfail(reason='known issue')\ndef test_marked_sec(): assert False\n")
    (mini / "stages/03-c/retires.yaml").write_text("retires: ['01.security.sec']\nreason: replaced\n")
    out = mini / "results"
    pytester.runpytest("--import-mode=importlib", str(mini), "--theseus-pack", str(mini),
                       "--theseus-stage", "3", "--theseus-results", str(out))
    doc = json.loads((out / "03.json").read_text())
    sidecar = json.loads((out / "03.tests.json").read_text())
    assert doc["verdict"] == "error"
    assert doc["suites"]["regression"]["security_skipped"] == 1
    assert sidecar["errors"] == ["security test 02.security.marked_sec: skipped result"]
    tests = {t["id"]: t for t in sidecar["tests"]}
    assert "01.security.sec" not in tests
    assert tests["02.security.marked_sec"]["outcome"] == "skipped"


def test_selected_security_test_that_never_runs_is_evaluator_error(pytester, mini):
    out = mini / "results"
    pytester.runpytest(str(mini), "--theseus-pack", str(mini), "--theseus-stage", "1",
                       "--theseus-suite", "security", "--setup-only", "--theseus-results", str(out))
    doc = json.loads((out / "01.json").read_text())
    assert doc["verdict"] == "error"
    assert doc["suites"]["security"]["security_missing"] == 1
    assert res.build(stage=1, tests=[], suites_run=["persistence"], existing=doc)["verdict"] == "error"
    sidecar = json.loads((out / "01.tests.json").read_text())
    assert sidecar["errors"] == ["security test 01.security.sec: missing result"]


@pytest.mark.parametrize("suites,ids", [
    (["feature"], ["03.feature.three"]),
    (["retirement", "feature"], ["03.feature.three", "03.retirement.old_gone"]),
    (["security"], []),
])
def test_suite_option(pytester, mini, suites, ids):
    args = [a for s in suites for a in ("--theseus-suite", s)]
    _, d = collect(pytester, mini, 3, *args)
    assert sorted(t["id"] for t in d["selected"]) == ids


@pytest.mark.parametrize("batch,ids", [
    ("needs_empty", ["01.feature.empty"]),
    ("serial", ["01.feature.ser"]),
    ("parallel", ["01.feature.old_thing", "01.feature.one", "01.feature.param[p1]", "01.feature.param[p2]",
                  "01.retirement.r", "01.security.sec"]),
])
def test_batch_option(pytester, mini, batch, ids):
    _, d = collect(pytester, mini, 1, "--theseus-batch", batch)
    assert sorted(t["id"] for t in d["selected"]) == ids


def test_only_option_and_order(pytester, mini):
    _, d = collect(pytester, mini, 1, "--theseus-only", "01.feature.one", "--theseus-only", "01.security.sec")
    assert sorted(t["id"] for t in d["selected"]) == ["01.feature.one", "01.security.sec"]
    _, d = collect(pytester, mini, 1)
    batches = [t["batch"] for t in d["selected"]]
    assert batches[0] == "needs_empty" and batches[-1] == "serial"


def test_markers_and_flags(pytester, mini):
    _, d = collect(pytester, mini, 1)
    t = {x["id"]: x for x in d["selected"]}
    assert t["01.feature.old_thing"]["critical"] is True
    assert t["01.feature.one"]["critical"] is False
    assert t["01.feature.empty"]["needs_empty"] and t["01.feature.ser"]["serial"]
    r = pytester.runpytest("--markers", "--theseus-stage", "1")
    for m in ("stage", "suite", "critical", "needs_empty", "serial"):
        r.stdout.fnmatch_lines([f"@pytest.mark.{m}*TheseusBench*"])


def test_duplicate_ids_and_unknown_suite_are_errors(pytester, mini):
    (mini / "stages/01-a/tests/feature/test_dup.py").write_text(
        "import pytest\npytestmark = pytest.mark.stage(1)\ndef test_one(): pass\n")
    (mini / "stages/01-a/tests/misc").mkdir()
    (mini / "stages/01-a/tests/misc/test_m.py").write_text("def test_m(): pass\n")
    (mini / "stages/01-a/tests/feature/test_bad.py").write_text(
        "import pytest\n@pytest.mark.suite('nonsense')\ndef test_bad(): pass\n")
    out = mini / "results"
    r = pytester.runpytest("-p", "no:cacheprovider", "--import-mode=importlib", str(mini), "--theseus-pack", str(mini),
                           "--theseus-stage", "1", "--theseus-results", str(out))
    doc = json.loads((out / "01.json").read_text())
    res.validate(doc)
    assert doc["verdict"] == "error"
    errs = json.loads((out / "01.tests.json").read_text())["errors"]
    assert any("duplicate test id 01.feature.one" in e for e in errs)
    assert any("test_m.py" in e and "suite" in e for e in errs)
    assert any("nonsense" in e for e in errs)
    r.stdout.fnmatch_lines(["*error: duplicate test id 01.feature.one*"])


CLASSIFY = """
import time
import httpx
import pytest
from theseus.grader.interfaces import ContractViolation

pytestmark = pytest.mark.stage(1)

def test_contract():
    raise ContractViolation("GET", "/x", 200, "<body>: 'id' is a required property")

def test_assertion():
    assert 1 == 2

@pytest.mark.critical
def test_critical_assertion():
    pytest.fail("explicit failure")

def test_keyerror():
    {}["id"]

def test_httpx_timeout():
    raise httpx.ReadTimeout("read timed out")

def test_connect_error():
    httpx.get("http://127.0.0.1:9/never", timeout=1)

@pytest.fixture
def broken():
    raise RuntimeError("fixture boom")

def test_fixture_error(broken):
    pass

@pytest.fixture
def bad_teardown():
    yield
    raise RuntimeError("teardown boom")

def test_teardown_error(bad_teardown):
    pass

def test_pytest_timeout():
    time.sleep(5)

def test_skipped():
    pytest.skip("not today")

@pytest.mark.xfail(reason="known")
def test_xfail():
    assert False

def test_passes():
    assert True
"""

KINDS = {
    "01.feature.contract": "contract",
    "01.feature.assertion": "assertion",
    "01.feature.critical_assertion": "assertion",
    "01.feature.keyerror": "error",
    "01.feature.httpx_timeout": "timeout",
    "01.feature.connect_error": "error",
    "01.feature.fixture_error": "error",
    "01.feature.teardown_error": "error",
    "01.feature.pytest_timeout": "timeout",
}


@pytest.fixture
def classify_pack(pytester):
    pytester.makefile(".yaml", pack="id: c\nname: C\nversion: '1'\nstages:\n  - {number: 1, slug: a, title: A}\n")
    d = pytester.path / "stages/01-a/tests/feature"
    d.mkdir(parents=True)
    (pytester.path / "stages/01-a/openapi.yaml").write_text(OPENAPI)
    (d / "test_kinds.py").write_text(CLASSIFY)
    return pytester.path


@pytest.mark.parametrize("dist", [[], ["-n", "2"]], ids=["inprocess", "xdist"])
def test_failure_classification_and_results(pytester, classify_pack, dist):
    out = pytester.path / "results"
    rec = pytester.path / "rec.json"
    args = ["-p", "no:cacheprovider", "--import-mode=importlib", str(classify_pack),
            "--theseus-pack", str(classify_pack), "--theseus-stage", "1", "--timeout", "1",
            "--theseus-results", str(out), "--theseus-records", str(rec), "--theseus-commit", "abc123", *dist]
    r = pytester.runpytest_subprocess(*args) if dist else pytester.runpytest(*args)
    doc = json.loads((out / "01.json").read_text())
    res.validate(doc)
    feat = doc["suites"]["feature"]
    kinds = {f["id"]: f["kind"] for f in feat["failures"]}
    assert kinds == KINDS, r.stdout.str()
    assert feat["passed"] == 1
    assert feat["skipped"] == 2  # skip + xfail (an xfail never counts as a pass)
    assert feat["failed"] == len(KINDS)
    assert feat["critical_failed"] == 1
    assert doc["contract_violations"] == 1
    assert doc["commit"] == "abc123" and doc["pack"] == "c" and doc["verdict"] == "fail"
    msgs = {f["id"]: f.get("message", "") for f in feat["failures"]}
    assert msgs["01.feature.contract"].startswith("contract violation: GET /x -> 200")
    assert msgs["01.feature.fixture_error"].startswith("[setup]")
    assert msgs["01.feature.teardown_error"].startswith("[teardown]")
    if dist:
        assert len(json.loads(rec.read_text())["selected"]) == 12  # collected via workeroutput


def test_results_merge_keeps_other_suites(pytester, classify_pack):
    out = pytester.path / "results"
    base = ["-p", "no:cacheprovider", "--import-mode=importlib", str(classify_pack), "--theseus-pack",
            str(classify_pack), "--theseus-stage", "1", "--theseus-results", str(out), "--timeout", "1"]
    pytester.runpytest(*base, "--theseus-suite", "feature")
    pytester.runpytest(*base, "--theseus-suite", "security", "--theseus-suite", "persistence")
    doc = json.loads((out / "01.json").read_text())
    res.validate(doc)
    assert set(doc["suites"]) == {"feature", "security", "persistence"}
    assert doc["suites"]["feature"]["failed"] == len(KINDS)
    assert doc["contract_violations"] == 1


def test_inactive_plugin_is_a_noop(pytester, monkeypatch):
    monkeypatch.delenv("THESEUS_ENDPOINTS", raising=False)
    pytester.makeconftest("import pytest\n@pytest.fixture\ndef api():\n    return 42\n")
    pytester.makepyfile(test_plain="def test_plain(api):\n    assert api == 42\n")
    r = pytester.runpytest("-p", "no:cacheprovider")
    r.assert_outcomes(passed=1)
    r = pytester.runpytest("--markers")
    assert "TheseusBench" not in r.stdout.str()
    r = pytester.runpytest("--fixtures")
    assert "theseus_endpoints" not in r.stdout.str()


def test_active_with_endpoints_env_only(pytester, monkeypatch, tmp_path):
    ep = tmp_path / "endpoints.json"
    ep.write_text(json.dumps({"stack": "s", "lb": "http://127.0.0.1:9", "replicas": {}, "clock_admin": "http://127.0.0.1:9"}))
    monkeypatch.setenv("THESEUS_ENDPOINTS", str(ep))
    pytester.makepyfile(test_inner_fixtures="""
        import pytest
        def test_payloads(payloads, unique, eventually):
            assert payloads.sql_injection and len(payloads.oversized(5)) == 5
            u = unique("x")
            assert u.startswith("test_payloads-x-") or u.startswith("payloads-x-")
            calls = []
            def f():
                calls.append(1)
                assert len(calls) >= 3
                return "done"
            assert eventually(f, within=1.0, interval=0.01) == "done"
            with pytest.raises(AssertionError):
                eventually(lambda: (_ for _ in ()).throw(AssertionError("never")), within=0.05)
    """)
    pytester.runpytest("-p", "no:cacheprovider").assert_outcomes(passed=1)


def test_unique_uses_test_name(pytester, classify_pack):
    (classify_pack / "stages/01-a/tests/feature/test_kinds.py").write_text(
        "import pytest\npytestmark = pytest.mark.stage(1)\n"
        "@pytest.mark.parametrize('n', [1], ids=['one'])\n"
        "def test_walk_all_pages(unique, n):\n"
        "    a, b = unique(), unique('p')\n"
        "    assert a.startswith('walk_all_pages_one_-') or a.startswith('walk_all_pages_one-'), a\n"
        "    assert '-p-' in b and a != b and len(a) < 40\n")
    r = pytester.runpytest("-p", "no:cacheprovider", "--import-mode=importlib", str(classify_pack),
                           "--theseus-pack", str(classify_pack), "--theseus-stage", "1")
    r.assert_outcomes(passed=1)


def test_deployment_requires_serial(pytester, classify_pack, tmp_path):
    ep = tmp_path / "endpoints.json"
    ep.write_text(json.dumps({"stack": "s", "lb": "http://127.0.0.1:9", "replicas": {"app-1": "x"},
                              "clock_admin": "http://127.0.0.1:9"}))
    (classify_pack / "stages/01-a/tests/feature/test_kinds.py").write_text(
        "import pytest\npytestmark = pytest.mark.stage(1)\n"
        "def test_not_serial(deployment):\n    pass\n")
    out = tmp_path / "out"
    pytester.runpytest("-p", "no:cacheprovider", "--import-mode=importlib", str(classify_pack),
                       "--theseus-pack", str(classify_pack), "--theseus-stage", "1",
                       "--theseus-endpoints", str(ep), "--theseus-results", str(out))
    (f,) = json.loads((out / "01.json").read_text())["suites"]["feature"]["failures"]
    assert f["kind"] == "error" and "must be marked @pytest.mark.serial" in f["message"]


def test_persistence_ids_from_ledger(pytester, classify_pack, tmp_path):
    pdir = classify_pack / "stages/01-a/persistence"
    pdir.mkdir()
    (pdir / "expect.py").write_text("def expect(record):\n    return None\n")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(json.dumps(r) for r in [
        {"stage": 1, "kind": "message", "key": "m-000001", "id": 1, "body": "a"},
        {"stage": 1, "kind": "message", "key": "m-000002", "id": 2, "body": "b"},
        {"stage": 1, "kind": "message", "id": 3, "body": "no key"},
    ]) + "\n")
    _, d = collect(pytester, classify_pack, 1, "--theseus-suite", "persistence", "--theseus-ledger", str(ledger))
    assert sorted(t["id"] for t in d["selected"]) == [
        "01.persistence.ledger[m-000001]", "01.persistence.ledger[m-000002]", "01.persistence.ledger[message-000002]"]
    assert {t["result_suite"] for t in d["selected"]} == {"persistence"}
    # not selected when persistence isn't requested
    _, d = collect(pytester, classify_pack, 1, "--theseus-suite", "feature", "--theseus-ledger", str(ledger))
    assert not any("persistence" in t["id"] for t in d["selected"])


def test_db_readonly_is_opt_in_and_lazy(pytester, classify_pack, tmp_path):
    ep = tmp_path / "endpoints.json"
    ep.write_text(json.dumps({"stack": "s", "lb": "http://127.0.0.1:9", "replicas": {},
                              "clock_admin": "http://127.0.0.1:9",
                              "postgres_dsn": "postgresql://app:app@127.0.0.1:9/app",
                              "mongo_url": "mongodb://127.0.0.1:9/app"}))
    (classify_pack / "stages/01-a/tests/feature/test_kinds.py").write_text(
        "import pytest\npytestmark = pytest.mark.stage(1)\n"
        "def test_untouched(db_readonly):\n    pass\n"
        "def test_pg(db_readonly):\n    db_readonly.postgres.execute('select 1')\n")
    out = tmp_path / "out"
    pytester.runpytest("-p", "no:cacheprovider", "--import-mode=importlib", str(classify_pack),
                       "--theseus-pack", str(classify_pack), "--theseus-stage", "1",
                       "--theseus-endpoints", str(ep), "--theseus-results", str(out))
    feat = json.loads((out / "01.json").read_text())["suites"]["feature"]
    assert feat["passed"] == 1
    assert [(f["id"], f["kind"]) for f in feat["failures"]] == [("01.feature.pg", "error")]
