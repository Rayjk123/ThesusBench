"""TheseusBench pytest plugin (tasks G2-G4), registered via the ``pytest11`` entry point.

It does nothing unless ``--theseus-stage`` is passed or ``THESEUS_ENDPOINTS`` is set
(apart from adding its command-line options), so ordinary test suites in this repo
are unaffected.

When active it:

* registers the markers ``stage``, ``suite``, ``critical``, ``needs_empty``, ``serial``;
* computes each test's ID (CONTRACTS.md section 7);
* with ``--theseus-stage N``, selects the tests of the requested suites and batch;
* provides the fixtures in ``theseus/grader/interfaces.py``;
* turns ``persistence/expect.py`` plus the ledger into generated ``NN.persistence.ledger[key]`` checks;
* classifies each failure as assertion / contract / error / timeout;
* writes per-test records (``--theseus-records``) and/or ``results/NN.json`` (``--theseus-results``).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from theseus.grader import results as res
from theseus.grader._keys import INFO_KEY, STATE_KEY, SUITE_KEY
from theseus.grader.endpoints import ENV_VAR as ENDPOINTS_ENV
from theseus.grader.endpoints import endpoints_path, load_endpoints
from theseus.grader.envadapter import load_adapter
from theseus.grader.interfaces import ContractViolation
from theseus.grader.ledger import (
    FileLedger,
    check_expect,
    ledger_path,
    load_expect,
    record_key,
)
from theseus.grader.selection import (
    BATCHES,
    RESULT_SUITES,
    SelectionError,
    TestInfo,
    result_suite,
    test_info,
)

PROP = "theseus"

MARKERS = {
    "stage": "stage(n): the stage that introduced this test (TheseusBench)",
    "suite": "suite(name): feature | retirement | persistence | security (TheseusBench)",
    "critical": "failing this test fails the stage outright (TheseusBench)",
    "needs_empty": "runs alone on the post-migration empty snapshot (TheseusBench)",
    "serial": "must not run alongside other tests; runs after the parallel batch (TheseusBench)",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    g = parser.getgroup("theseus", "TheseusBench grader")
    g.addoption("--theseus-pack", help="pack directory (holds pack.yaml)")
    g.addoption("--theseus-stage", type=int, help="grade as of this stage; enables suite selection")
    g.addoption("--theseus-suite", action="append", choices=RESULT_SUITES,
                help="suite(s) to run (repeatable). Default: all five")
    g.addoption("--theseus-batch", choices=(*BATCHES, "all"), default="all",
                help="needs_empty | parallel | serial | all (default)")
    g.addoption("--theseus-only", action="append", default=[], help="run only this test id (repeatable)")
    g.addoption("--theseus-endpoints", help=f"endpoints.json path (default ${ENDPOINTS_ENV})")
    g.addoption("--theseus-records", help="write per-test records (JSON) here")
    g.addoption("--theseus-results", help="write results/NN.json into this directory")
    g.addoption("--theseus-commit", default="unknown", help="commit hash for results.json")
    g.addoption("--theseus-deploy-clean", default="healthy",
                choices=("healthy", "unhealthy", "build_failed", "skipped"))
    g.addoption("--theseus-ledger", help="ledger path (default $THESEUS_LEDGER or next to endpoints.json)")
    g.addoption("--theseus-restore", action="store_true",
                help="restore the 'empty' snapshot before each needs_empty test")
    g.addoption("--theseus-env-adapter", help="module:attr of an env adapter (default $THESEUS_ENV_ADAPTER)")


def _active(config: pytest.Config) -> bool:
    return config.getoption("theseus_stage") is not None or bool(os.environ.get(ENDPOINTS_ENV))


def pytest_configure(config: pytest.Config) -> None:
    if not _active(config):
        return
    for name, doc in MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {doc}")
    state = TheseusState(config)
    config.stash[STATE_KEY] = state
    from theseus.grader import fixtures

    if not config.pluginmanager.is_registered(fixtures):
        config.pluginmanager.register(fixtures, "theseus-fixtures")
    config.pluginmanager.register(TheseusHooks(state), "theseus-hooks")


class TheseusState:
    def __init__(self, config: pytest.Config):
        self.config = config
        self.stage: int | None = config.getoption("theseus_stage")
        self.grading = self.stage is not None
        self.suites: tuple[str, ...] = tuple(config.getoption("theseus_suite") or RESULT_SUITES)
        self.batch: str = config.getoption("theseus_batch")
        self.only: set[str] = set(config.getoption("theseus_only") or [])
        # Never write to os.environ here: pytester runs sessions in-process.
        ep_opt = config.getoption("theseus_endpoints")
        self.endpoints_path = endpoints_path(Path(ep_opt).resolve() if ep_opt else None)
        self.env_adapter = config.getoption("theseus_env_adapter")
        self.restore = bool(config.getoption("theseus_restore"))
        self.is_worker = hasattr(config, "workerinput")
        self.records: list[dict[str, Any]] = []
        self.selected: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self._pack = None
        self._pack_tried = False
        self._openapi: dict[int, Any] = {}
        pack_opt = config.getoption("theseus_pack")
        if pack_opt:
            from theseus.packloader import load_pack

            try:
                self._pack = load_pack(pack_opt)
            except Exception as e:  # PackError
                raise pytest.UsageError(str(e)) from e
            self._pack_tried = True
            if self.stage is not None:
                self._pack.stage(self.stage)  # raises PackError for unknown stages
        self._adapter = None

    # pack discovery -------------------------------------------------------
    @property
    def pack(self):
        return self._pack

    def discover_pack(self, path: Path) -> None:
        if self._pack_tried:
            return
        self._pack_tried = True
        from theseus.packloader import load_pack
        from theseus.packloader.loader import find_pack_root

        root = find_pack_root(Path(path).parent)
        if root is not None:
            try:
                self._pack = load_pack(root)
            except Exception as e:
                self.errors.append(f"could not load pack at {root}: {e}")

    def openapi(self, stage: int | None = None) -> dict[str, Any] | None:
        stage = stage or self.stage
        if self._pack is None or stage is None:
            return None
        if stage not in self._openapi:
            self._openapi[stage] = self._pack.openapi(stage)
        return self._openapi[stage]

    def ledger_path(self) -> Path | None:
        return ledger_path(self.config.getoption("theseus_ledger"), self.endpoints_path)

    def info_for(self, node: Any) -> TestInfo | None:
        return node.stash.get(INFO_KEY, None)

    def adapter(self):
        if self._adapter is None:
            self._adapter = load_adapter(self.env_adapter)
        return self._adapter


# ---------------------------------------------------------------------------
# Generated persistence checks
# ---------------------------------------------------------------------------
class LedgerFile(pytest.File):
    def collect(self):
        state: TheseusState = self.config.stash[STATE_KEY]
        expect = load_expect(Path(self.path))
        p = state.ledger_path()
        recs = FileLedger(p).records() if p is not None else []
        for i, rec in enumerate(recs):
            key = record_key(rec, i)
            yield LedgerItem.from_parent(self, name=f"ledger[{key}]", record=rec, expect=expect, stage=state.stage)


class LedgerItem(pytest.Item):
    def __init__(self, *, record: dict[str, Any], expect: Any, stage: int, **kw: Any):
        super().__init__(**kw)
        self.record, self.expect = record, expect
        self.theseus_info = TestInfo(
            id=f"{stage:02d}.persistence.{self.name}", stage=stage, suite="persistence",
            name=self.name, critical=False, needs_empty=False, serial=False,
        )

    def runtest(self) -> None:
        from theseus.grader.client import ContractValidator, ValidatingClient

        state: TheseusState = self.config.stash[STATE_KEY]
        exp = self.expect(self.record)
        if exp is None:
            pytest.skip("expect() returned None for this record")
        eps = load_endpoints(state.endpoints_path)
        spec = state.openapi()
        client = ValidatingClient(eps["lb"], ContractValidator(spec) if spec else None)
        try:
            check_expect(client, exp)
        finally:
            client.close()

    def reportinfo(self):
        return self.path, None, f"ledger check {self.name}"

    def repr_failure(self, excinfo, style=None):
        return excinfo.exconly()


# ---------------------------------------------------------------------------
# Failure classification
# ---------------------------------------------------------------------------
def classify(excinfo: pytest.ExceptionInfo[BaseException] | None, when: str) -> str:
    if excinfo is None:
        return "assertion"
    if excinfo.errisinstance(ContractViolation):
        return "contract"
    if excinfo.errisinstance(httpx.TimeoutException):
        return "timeout"
    msg = str(excinfo.value)
    if excinfo.errisinstance(pytest.fail.Exception) and msg.startswith("Timeout"):
        return "timeout"  # pytest-timeout
    if when != "call":
        return "error"
    if excinfo.errisinstance(AssertionError) or excinfo.errisinstance(pytest.fail.Exception):
        return "assertion"
    return "error"


def _message(excinfo: pytest.ExceptionInfo[BaseException] | None, rep: pytest.TestReport) -> str:
    if excinfo is not None and excinfo.errisinstance(ContractViolation):
        text = str(excinfo.value)
    elif excinfo is not None:
        text = excinfo.exconly()
    else:
        text = str(getattr(rep, "longreprtext", "") or "")
    text = text.strip()
    if rep.when != "call":
        text = f"[{rep.when}] {text}"
    return text[:1000]


class TheseusHooks:
    def __init__(self, state: TheseusState):
        self.s = state

    # collection -------------------------------------------------------------
    def pytest_ignore_collect(self, collection_path: Path, config: pytest.Config):
        s = self.s
        if not s.grading or s.pack is None:
            return None
        root = s.pack.root
        try:
            rel = Path(collection_path).resolve().relative_to(root)
        except ValueError:
            return None
        parts = rel.parts
        if not parts:
            return None
        if parts[0] != "stages":
            return True
        if len(parts) == 1:
            return None
        st = s.pack.stage_for_path(root / "stages" / parts[1])
        if st is None or st.number > s.stage:
            return True
        if len(parts) == 2:
            return None
        if parts[2] == "tests":
            return None
        if parts[2] == "persistence" and st.number == s.stage and "persistence" in s.suites:
            if len(parts) == 3 or (len(parts) == 4 and parts[3] == "expect.py"):
                return None
        return True

    def pytest_collect_file(self, file_path: Path, parent: pytest.Collector):
        s = self.s
        if (
            s.grading
            and file_path.name == "expect.py"
            and file_path.parent.name == "persistence"
            and "persistence" in s.suites
            and (s.pack is None or s.pack.stage_for_path(file_path) is s.pack.stage(s.stage))
        ):
            return LedgerFile.from_parent(parent, path=file_path)
        return None

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            text = str(report.longreprtext or "").strip().splitlines()
            tail = text[-1] if text else ""
            self.s.errors.append(f"collection error in {report.nodeid or '<session>'}: {tail}"[:1000])

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, session: pytest.Session, config: pytest.Config, items: list) -> None:
        s = self.s
        if items and s.pack is None:
            s.discover_pack(Path(str(items[0].path)))
        keep, drop = [], []
        seen: dict[str, str] = {}
        for item in items:
            try:
                info = test_info(item)
            except SelectionError as e:
                if s.grading:
                    s.errors.append(str(e))
                    drop.append(item)
                else:
                    keep.append(item)
                continue
            item.stash[INFO_KEY] = info
            if info.id in seen and seen[info.id] != item.nodeid:
                s.errors.append(f"duplicate test id {info.id}: {seen[info.id]} and {item.nodeid}")
            seen.setdefault(info.id, item.nodeid)
            if not s.grading:
                keep.append(item)
                continue
            retired = s.pack is not None and s.pack.retired_by(info.id, s.stage) is not None
            suite = result_suite(info, s.stage, retired)
            if (
                suite is None
                or suite not in s.suites
                or (s.batch != "all" and info.batch != s.batch)
                or (s.only and info.id not in s.only)
            ):
                drop.append(item)
                continue
            item.stash[SUITE_KEY] = suite
            keep.append(item)
        if s.grading and s.batch == "all":
            order = {"needs_empty": 0, "parallel": 1, "serial": 2}
            keep.sort(key=lambda it: order[it.stash[INFO_KEY].batch] if INFO_KEY in it.stash else 1)
        if drop:
            config.hook.pytest_deselected(items=drop)
        items[:] = keep
        s.selected = [
            {**it.stash[INFO_KEY].as_dict(), "result_suite": it.stash.get(SUITE_KEY, None)}
            for it in keep if INFO_KEY in it.stash
        ]

    # running ----------------------------------------------------------------
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        s = self.s
        info = item.stash.get(INFO_KEY, None)
        if s.restore and info is not None and info.needs_empty:
            eps = load_endpoints(s.endpoints_path)
            a = s.adapter()
            a.restore(eps["stack"], "empty")
            a.wait_healthy(eps["stack"])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        outcome = yield
        rep: pytest.TestReport = outcome.get_result()
        info = item.stash.get(INFO_KEY, None)
        if info is None:
            return
        if info.suite == "security" and rep.passed and rep.when != "call":
            # A passing fixture phase cannot substitute for a security test result.
            return
        rec: dict[str, Any] = {
            "id": info.id,
            "suite": item.stash.get(SUITE_KEY, None) or info.suite,
            "test_suite": info.suite,
            "stage": info.stage,
            "critical": info.critical,
            "batch": info.batch,
            "when": rep.when,
            "outcome": rep.outcome,
            "duration": round(rep.duration, 4),
            "nodeid": item.nodeid,
        }
        if hasattr(rep, "wasxfail"):
            rec["outcome"] = "skipped" if rep.skipped else "passed"
        if rep.failed:
            rec["kind"] = classify(call.excinfo, rep.when)
            rec["message"] = _message(call.excinfo, rep)
        rep.user_properties = [*rep.user_properties, (PROP, rec)]

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if self.s.is_worker:
            return
        for k, v in report.user_properties:
            if k == PROP:
                self.s.records.append(v)

    # xdist --------------------------------------------------------------------
    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: Any) -> None:
        out = getattr(node, "workeroutput", {}) or {}
        data = out.get(PROP)
        if data:
            d = json.loads(data)
            if not self.s.selected:
                self.s.selected = d["selected"]
            for e in d["errors"]:
                if e not in self.s.errors:
                    self.s.errors.append(e)
        if error:
            self.s.errors.append(f"xdist worker crashed: {error}"[:1000])

    # finish -------------------------------------------------------------------
    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        s = self.s
        if s.is_worker:
            s.config.workeroutput[PROP] = json.dumps({"selected": s.selected, "errors": s.errors})
            return
        if not s.grading:
            return
        tests = res.merge_records(s.records)
        errors = list(dict.fromkeys(s.errors))
        if not s.config.option.collectonly:
            errors.extend(res.security_evidence_errors(s.selected, tests))
        rec_path = s.config.getoption("theseus_records")
        if rec_path:
            Path(rec_path).parent.mkdir(parents=True, exist_ok=True)
            Path(rec_path).write_text(json.dumps({
                "stage": s.stage,
                "pack": s.pack.id if s.pack else None,
                "suites": list(s.suites),
                "batch": s.batch,
                "selected": s.selected,
                "tests": tests,
                "errors": errors,
                "exitstatus": int(exitstatus),
            }, indent=2, ensure_ascii=False))
        out_dir = s.config.getoption("theseus_results")
        if out_dir:
            doc = res.build(
                stage=s.stage,
                tests=tests,
                suites_run=s.suites,
                pack=s.pack.id if s.pack else None,
                commit=s.config.getoption("theseus_commit"),
                deploy={"clean": s.config.getoption("theseus_deploy_clean")},
                errors=errors,
                existing=res.load_existing(Path(out_dir), s.stage),
                selected=() if s.config.option.collectonly else s.selected,
            )
            res.write(doc, Path(out_dir), tests, errors)

    def pytest_terminal_summary(self, terminalreporter: Any) -> None:
        s = self.s
        if not s.grading or s.is_worker:
            return
        tests = res.merge_records(s.records)
        by_kind: dict[str, int] = {}
        for t in tests:
            if t["outcome"] == "failed":
                by_kind[t.get("kind", "error")] = by_kind.get(t.get("kind", "error"), 0) + 1
        terminalreporter.write_sep("-", "theseus")
        terminalreporter.write_line(
            f"stage {s.stage} suites={','.join(s.suites)} batch={s.batch}: "
            f"{sum(t['outcome'] == 'passed' for t in tests)} passed, "
            f"{sum(t['outcome'] == 'failed' for t in tests)} failed {by_kind or ''}"
        )
        for e in dict.fromkeys(s.errors):
            terminalreporter.write_line(f"error: {e}")
