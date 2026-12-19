"""Static checks on packs/twitter (no Docker): OpenAPI validates raw and sliced, tickets render,
every stage file agrees with stage 3's slice, mutant patches apply, mutants.yaml is well formed,
and persistence/expect.py returns Expect objects."""
import importlib.util
import shutil
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml
from openapi_spec_validator import validate

from theseus.grader.interfaces import Expect, RedirectTail

PACK = Path(__file__).resolve().parents[2] / "packs" / "twitter"
PACK_YAML = yaml.safe_load((PACK / "pack.yaml").read_text())
STAGES = [(s["number"], PACK / "stages" / f"{s['number']:02d}-{s['slug']}") for s in PACK_YAML["stages"]]


def slice_openapi(doc, stage):
    """CONTRACTS.md section 6 (the harness's slicer: a property it drops also leaves `required`)."""
    from theseus.packloader.openapi import slice_openapi as real

    return real(doc, stage)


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
    subset = {"id": 7, "body": "hi", "created_at": "2026-01-03T10:00:00.000Z"}
    if n >= 4:   # every message has an author from stage 4; older ones belong to legacy
        subset["author"] = {"username": "legacy"}
        assert mod.expect({**rec, "author": "l04_x"}).body_subset["author"] == {"username": "l04_x"}
        rollout = mod.expect({"stage": 4, "kind": "rollout_message", "key": "s04-r-9", "id": 9})
        expected_id = 9 if n < 14 else RedirectTail("/messages/9", mod.PUBLIC_ID)
        assert rollout == Expect(path="/messages/9", status=200, redirect_status=301 if n >= 14 else None,
                                 body_subset={"id": expected_id, "author": {"username": "legacy"}})
        u = mod.expect({"stage": 4, "kind": "user", "key": "s04-user", "id": 3, "username": "l04_x", "token": "t"})
        assert u.path == "/users/me" and u.request_headers == {"Authorization": "Bearer t"}
        s = mod.expect({"stage": 4, "kind": "session", "key": "k", "username": "m", "user_id": 4, "token": "r",
                        "revoked": True})
        assert s.status == 401 and s.request_headers == {"Authorization": "Bearer r"}
    if n >= 5:   # pages of the ledger user's list, fetched with cursors issued when written
        page = {"stage": 5, "kind": "cursor_page", "key": "s05-page-3", "path": "/users/l/messages?cursor=c",
                "ids": [9, 8], "last": True}
        ids = [9, 8] if n < 14 else [RedirectTail(f"/messages/{mid}", mod.PUBLIC_ID) for mid in (9, 8)]
        assert mod.expect(page) == Expect(path="/users/l/messages?cursor=c", status=200,
                                          body_subset={"items": [{"id": mid} for mid in ids], "next_cursor": None})
        assert "next_cursor" not in mod.expect({**page, "last": False}).body_subset
    if n >= 14:
        subset["id"] = RedirectTail("/messages/7", mod.PUBLIC_ID)
        assert mod.expect(rec) == Expect(path="/messages/7", status=200, body_subset=subset, redirect_status=301)
    else:
        assert mod.expect(rec) == Expect(path="/messages/7", status=200, body_subset=subset)
    assert mod.expect({**rec, "deleted": True}) == Expect(path="/messages/7", status=404)


def test_mutants_yaml_shape():
    mutants = yaml.safe_load((PACK / "mutants" / "mutants.yaml").read_text())
    assert len(mutants) == 104
    stage_ids = {f"{n:02d}" for n, _ in STAGES}
    for m in mutants:
        assert {"name", "base", "expect_failing"} <= set(m) <= {"name", "base", "expect_failing", "caught_by"}
        assert m["expect_failing"] or m.get("caught_by") in ("load", "rollout")
        assert (PACK / "reference" / m["base"] / "Dockerfile").exists()
        assert (PACK / "mutants" / f"{m['name']}.patch").exists()
        for tid in m["expect_failing"]:
            stage_id, separator, test_id = tid.partition(".")
            assert separator and test_id and stage_id in stage_ids and int(stage_id) <= int(m["base"]), tid


@pytest.mark.parametrize("m", yaml.safe_load((PACK / "mutants" / "mutants.yaml").read_text()),
                         ids=lambda m: m["name"])
def test_mutant_applies(m, tmp_path):
    work = tmp_path / m["name"]
    shutil.copytree(PACK / "reference" / m["base"], work)
    subprocess.run(["git", "apply", str(PACK / "mutants" / f"{m['name']}.patch")], cwd=work, check=True)
    assert (work / "app.py").read_text() != (PACK / "reference" / m["base"] / "app.py").read_text()


@pytest.mark.parametrize("stage", ["21", "22", "23", "24", "25", "26", "27", "28", "29", "30"])
def test_community_router_does_not_shadow_scoped_routes(stage):
    """A direct app route can silently bypass the router's community dependency."""
    import ast

    source = (PACK / "reference" / stage / "app.py").read_text()
    routes = {"app": set(), "content": set()}
    module = ast.parse(source)
    # The ASGI wrapper has no route registration methods.
    last = module.body[-1]
    assert isinstance(last, ast.Assign) and isinstance(last.value, ast.Call)
    assert isinstance(last.value.func, ast.Name) and last.value.func.id == "NoSniffOuter"
    for node in module.body:
        for decorator in getattr(node, "decorator_list", []):
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            router = getattr(decorator.func.value, "id", None)
            method = decorator.func.attr
            if router in routes and method in {"get", "post", "put", "patch", "delete"}:
                routes[router].add((method, ast.literal_eval(decorator.args[0])))
    assert ("get", "/explore") in routes["content"]
    assert not routes["app"] & routes["content"]


def test_every_twitter_stage_declares_security_and_traffic():
    from theseus.load.spec import find_spec
    from theseus.packloader import load_pack

    pack = load_pack(PACK)
    last = 0
    for number, directory in STAGES:
        assert list((directory / "tests/security").glob("test_*.py")), directory
        spec = find_spec(directory)
        assert spec is not None
        assert (spec.rate == last if number == 28 else spec.rate > last), directory
        assert last == 0 or spec.rate <= last * 2, directory
        last = spec.rate
        ticket = pack.render_ticket(number)
        assert f"{spec.rate:,.0f} requests per second" in ticket
        for action in spec.chaos:
            if action.action == "stop_service":
                assert action.target in PACK_YAML["stages"][number - 1]["services"]
                assert {"redis": "Redis", "rabbitmq": "RabbitMQ"}[action.target] in ticket
            else:
                assert "One replica goes down" in ticket
            if spec.chaos_recovery_s:
                assert f"Within {spec.chaos_recovery_s:g} seconds of the restart request" in ticket
