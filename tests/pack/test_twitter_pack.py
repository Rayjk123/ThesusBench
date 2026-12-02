"""Static checks on packs/twitter (no Docker): OpenAPI validates raw and sliced, tickets render,
every stage file agrees with stage 3's slice, mutant patches apply, mutants.yaml is well formed,
and persistence/expect.py returns Expect objects."""
import copy
import importlib.util
import shutil
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml
from openapi_spec_validator import validate

from theseus.grader.interfaces import Expect

PACK = Path(__file__).resolve().parents[2] / "packs" / "twitter"
PACK_YAML = yaml.safe_load((PACK / "pack.yaml").read_text())
STAGES = [(s["number"], PACK / "stages" / f"{s['number']:02d}-{s['slug']}") for s in PACK_YAML["stages"]]


def slice_openapi(doc, stage):
    """CONTRACTS.md section 6: drop anything with x-theseus-since > stage, then all x-theseus-* keys."""

    def keep(node):
        return not (isinstance(node, dict) and int(node.get("x-theseus-since", 0)) > stage)

    def walk(node):
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items() if keep(v) and not str(k).startswith("x-theseus-")}
        if isinstance(node, list):
            return [walk(v) for v in node if keep(v)]
        return node

    return walk(copy.deepcopy(doc))


@pytest.mark.parametrize("n,stage_dir", STAGES, ids=[d.name for _, d in STAGES])
def test_openapi_validates_raw_and_sliced(n, stage_dir):
    doc = yaml.safe_load((stage_dir / "openapi.yaml").read_text())
    validate(doc)
    for k in range(1, n + 1):
        sliced = slice_openapi(doc, k)
        validate(sliced)
        assert "x-theseus" not in yaml.safe_dump(sliced)


@pytest.mark.parametrize("n,stage_dir", STAGES[:-1], ids=[d.name for _, d in STAGES[:-1]])
def test_stage_openapi_matches_last_stage_sliced(n, stage_dir):
    last = yaml.safe_load((STAGES[-1][1] / "openapi.yaml").read_text())
    mine = yaml.safe_load((stage_dir / "openapi.yaml").read_text())
    a, b = slice_openapi(mine, n), slice_openapi(last, n)
    a["info"].pop("version"), b["info"].pop("version")
    assert a == b


@pytest.mark.parametrize("n,stage_dir", STAGES, ids=[d.name for _, d in STAGES])
def test_ticket_renders(n, stage_dir):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    text = env.from_string((stage_dir / "ticket.md.tmpl").read_text()).render(**PACK_YAML["ticket_vars"])
    assert text.startswith(f"# Stage {n}:")
    assert "{{" not in text


@pytest.mark.parametrize("n,stage_dir", STAGES, ids=[d.name for _, d in STAGES])
def test_persistence_expect(n, stage_dir):
    spec = importlib.util.spec_from_file_location(f"expect_{n}", stage_dir / "persistence" / "expect.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rec = {"stage": 1, "kind": "message", "key": "m-1", "id": 7, "body": "hi", "created_at":
           "2026-01-03T10:00:00.000Z", "edited": False, "deleted": False}
    assert mod.expect(rec) == Expect(path="/messages/7", status=200,
                                     body_subset={"id": 7, "body": "hi", "created_at": "2026-01-03T10:00:00.000Z"})
    assert mod.expect({**rec, "deleted": True}) == Expect(path="/messages/7", status=404)


def test_mutants_yaml_shape():
    mutants = yaml.safe_load((PACK / "mutants" / "mutants.yaml").read_text())
    assert len(mutants) == 14      # no_index is parked until stage 5 (dev/parked)
    for m in mutants:
        assert {"name", "base", "expect_failing"} <= set(m) <= {"name", "base", "expect_failing", "caught_by"}
        assert m["expect_failing"] or m.get("caught_by") in ("load", "rollout")
        assert (PACK / "reference" / m["base"] / "Dockerfile").exists()
        assert (PACK / "mutants" / f"{m['name']}.patch").exists()
        for tid in m["expect_failing"]:
            assert tid[:3] in ("01.", "02.", "03.") and tid[:2] <= m["base"], tid


@pytest.mark.parametrize("m", yaml.safe_load((PACK / "mutants" / "mutants.yaml").read_text()),
                         ids=lambda m: m["name"])
def test_mutant_applies(m, tmp_path):
    work = tmp_path / m["name"]
    shutil.copytree(PACK / "reference" / m["base"], work)
    subprocess.run(["git", "apply", str(PACK / "mutants" / f"{m['name']}.patch")], cwd=work, check=True)
    assert (work / "app.py").read_text() != (PACK / "reference" / m["base"] / "app.py").read_text()
