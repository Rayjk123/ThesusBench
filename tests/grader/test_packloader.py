"""Layer 1, G1: pack loader against saved known-correct output (tests/grader/golden/).

Regenerate golden files with ``UPDATE_GOLDEN=1 uv run pytest tests/grader/test_packloader.py``
and review the diff.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from theseus.packloader import PackError, glob_match, load_pack, slice_openapi
from theseus.packloader.openapi import close_objects, dangling_refs

from grader_paths import GOLDEN, ROOT, SAMPLEPACK

UPDATE = bool(os.environ.get("UPDATE_GOLDEN"))


def golden(name: str, text: str) -> None:
    p = GOLDEN / name
    if UPDATE or not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if not UPDATE:
            pytest.fail(f"golden file {p} was missing and has been written; review it and re-run")
    assert text == p.read_text(), f"output differs from {p} (UPDATE_GOLDEN=1 to regenerate)"


@pytest.fixture(scope="module")
def pack():
    return load_pack(SAMPLEPACK)


def test_samplepack_is_sound(pack):
    assert pack.id == "samplepack"
    assert [s.number for s in pack.stages] == [1, 2, 3, 4]
    assert pack.validate() == []


def test_twitter_pack_yaml_loads():
    p = load_pack(ROOT / "packs" / "twitter")
    assert [s.slug for s in p.stages] == ["crud", "list", "offset-paging", "users-auth", "cursor-paging", "follows", "home-feed", "likes", "bookmarks", "replies", "soft-delete", "edit-history", "search", "ulid", "private-likes", "blocks", "ranked-feed", "celebrity-feed", "redis-sessions", "notifications", "communities", "private-communities", "moderation", "scheduling", "scoped-api", "account", "ranking-experiment", "ranking-rollback", "community-merge", "api-retirement"]
    assert p.auth_from == 4 and not p.auth_on(3) and p.auth_on(4) and p.auth_on(7)
    assert p.validate() == []


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_openapi_slice_golden(pack, n):
    golden(f"openapi_{n:02d}.yaml", pack.openapi_yaml(n))


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_ticket_golden(pack, n):
    golden(f"ticket_{n:02d}.md", pack.render_ticket(n))


def _all_keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _all_keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _all_keys(v)


def test_stage2_sliced_openapi_has_no_offset(pack):
    raw = yaml.safe_dump(pack.raw_openapi(2))
    assert "offset" in raw  # the stage 2 file carries a draft of stage 3...
    doc = pack.openapi(2)
    params = doc["paths"]["/messages"]["get"]["parameters"]
    assert [p["name"] for p in params] == ["limit"]  # ...which the slice removes
    assert "next" not in doc["components"]["schemas"]["MessageList"]["properties"]
    assert doc["components"]["schemas"]["MessageList"]["required"] == ["items"]
    assert not [k for k in _all_keys(doc) if str(k).startswith("x-theseus-")]


def test_stage1_slice_drops_whole_operations_and_schemas(pack):
    doc = slice_openapi(pack.raw_openapi(3), 1)
    assert set(doc["paths"]["/messages"]) == {"post"}
    assert "MessageList" not in doc["components"]["schemas"]
    assert dangling_refs(doc) == []


def test_slice_removes_paths_left_empty_and_rejects_bad_since():
    doc = {"openapi": "3.0.3", "info": {"title": "t", "version": "1"},
           "paths": {"/a": {"get": {"x-theseus-since": 5, "responses": {}}}, "/b": {"get": {"responses": {}}}}}
    assert set(slice_openapi(doc, 4)["paths"]) == {"/b"}
    assert set(slice_openapi(doc, 5)["paths"]) == {"/a", "/b"}
    doc["paths"]["/a"]["get"]["x-theseus-since"] = "soon"
    with pytest.raises(ValueError):
        slice_openapi(doc, 1)


def test_slice_until_retires_after_its_last_stage():
    doc = {"components": {"schemas": {"P": {"type": "object", "required": ["items", "page", "cursor"],
                                            "properties": {
        "items": {"type": "array"},
        "page": {"x-theseus-since": 3, "x-theseus-until": 4, "type": "object"},
        "cursor": {"x-theseus-since": 5, "type": "string"}}}}},
           "enum": [{"x-theseus-until": 2, "const": "a"}, {"const": "b"}]}
    p3, p5 = (slice_openapi(doc, n)["components"]["schemas"]["P"] for n in (3, 5))
    assert set(p3["properties"]) == {"items", "page"} and p3["required"] == ["items", "page"]
    assert set(p5["properties"]) == {"items", "cursor"} and p5["required"] == ["items", "cursor"]
    assert slice_openapi(doc, 2)["enum"] == [{"const": "a"}, {"const": "b"}]
    assert slice_openapi(doc, 3)["enum"] == [{"const": "b"}]
    assert "x-theseus-until" not in str(slice_openapi(doc, 4))


def test_dangling_ref_detected():
    doc = {"components": {"schemas": {"A": {"x-theseus-since": 3, "type": "object"}}},
           "paths": {"/a": {"get": {"responses": {"200": {"description": "", "content": {
               "application/json": {"schema": {"$ref": "#/components/schemas/A"}}}}}}}}}
    assert dangling_refs(slice_openapi(doc, 2)) == ["#/components/schemas/A"]


def test_close_objects_leaves_allof_members_open():
    doc = {"s": {"allOf": [{"type": "object", "properties": {"a": {}}}]},
           "t": {"type": "object", "properties": {"b": {}}},
           "u": {"type": "object", "properties": {}, "additionalProperties": True}}
    c = close_objects(doc)
    assert "additionalProperties" not in c["s"]["allOf"][0]
    assert c["t"]["additionalProperties"] is False
    assert c["u"]["additionalProperties"] is True


def test_retires_up_to_stage(pack):
    ids = ["03.feature.offset_walk_all_pages", "03.feature.offset_too_deep", "03.feature.other",
           "02.feature.list_limit", "04.feature.offset_x"]
    assert pack.retired_ids(ids, upto=3) == set()
    assert pack.retired_ids(ids, upto=4) == {"03.feature.offset_walk_all_pages", "03.feature.offset_too_deep"}
    r = pack.retired_by("03.feature.offset_too_deep", 4)
    assert r is not None and r.stage == 4 and r.reason == "Offset paging replaced by cursors."
    golden("retired_04.json", json.dumps(sorted(pack.retired_ids(ids, 4)), indent=2) + "\n")


@pytest.mark.parametrize("pattern,test_id,ok", [
    ("03.feature.offset_*", "03.feature.offset_walk", True),
    ("03.feature.offset_*", "03.feature.offsetx", False),
    ("01.security.sqli_body[drop_table]", "01.security.sqli_body[drop_table]", True),
    ("01.security.sqli_body[drop_table]", "01.security.sqli_bodyd", False),
    ("01.*.sqli_*", "01.security.sqli_body[or_true]", True),
    ("0?.feature.x", "03.feature.x", True),
    ("03.feature.x", "03.feature.xy", False),
])
def test_glob(pattern, test_id, ok):
    assert glob_match(pattern, test_id) is ok


def test_mutants(pack):
    (m,) = pack.mutants()
    assert m.name == "trims_body" and m.base == "01"
    assert m.expect_failing == ("01.feature.whitespace_preserved",)
    assert m.patch.exists() and m.base_dir == SAMPLEPACK / "reference" / "01"


def _copy(tmp_path) -> Path:
    dst = tmp_path / "pack"
    shutil.copytree(SAMPLEPACK, dst)
    return dst


def _edit_pack_yaml(root: Path, fn) -> None:
    data = yaml.safe_load((root / "pack.yaml").read_text())
    fn(data)
    (root / "pack.yaml").write_text(yaml.safe_dump(data))


@pytest.mark.parametrize("breakage", [
    lambda d: d.pop("id"),
    lambda d: d.update(id="Bad ID"),
    lambda d: d.update(colour="red"),
    lambda d: d["stages"][0].update(number=0),
    lambda d: d["stages"][0].update(slug="Has Spaces"),
    lambda d: d["stages"][1].update(contradiction={"type": "nonsense", "of": [1]}),
    lambda d: d["stages"][0].update(services=["oracle"]),
    lambda d: d.update(stages=[]),
    lambda d: d.update(ticket_vars={"x": [1, 2]}),
], ids=["no_id", "bad_id", "extra_key", "stage_zero", "bad_slug", "bad_contradiction", "bad_service",
        "no_stages", "bad_ticket_var"])
def test_malformed_pack_yaml_rejected(tmp_path, breakage):
    root = _copy(tmp_path)
    _edit_pack_yaml(root, breakage)
    with pytest.raises(PackError, match="pack.schema.json"):
        load_pack(root)


def test_duplicate_or_unordered_stages_rejected(tmp_path):
    root = _copy(tmp_path)
    _edit_pack_yaml(root, lambda d: d["stages"].reverse())
    with pytest.raises(PackError, match="increasing"):
        load_pack(root)


def test_invalid_yaml_rejected(tmp_path):
    root = _copy(tmp_path)
    (root / "pack.yaml").write_text("id: [unterminated\n")
    with pytest.raises(PackError, match="invalid YAML"):
        load_pack(root)


def test_ticket_with_unknown_variable_fails(tmp_path):
    root = _copy(tmp_path)
    (root / "stages/01-crud/ticket.md.tmpl").write_text("{{ nope }}")
    p = load_pack(root)
    with pytest.raises(PackError, match="nope"):
        p.render_ticket(1)
    assert any("nope" in e for e in p.validate())
    assert "Bodies are still" not in load_pack(root).render_ticket(2, max_body=100)  # overrides apply
    assert "Bodies are still up to 280" in load_pack(root).render_ticket(2)


@pytest.mark.parametrize("content,match", [
    ("retires: 03.feature.x\nreason: r\n", "retires"),
    ("retires: [03.feature.x]\n", "reason"),
    ("retires: [03.feature.x]\nreason: r\nextra: 1\n", "unknown keys"),
])
def test_malformed_retires_rejected(tmp_path, content, match):
    root = _copy(tmp_path)
    (root / "stages/04-cursor-paging/retires.yaml").write_text(content)
    p = load_pack(root)
    with pytest.raises(PackError, match=match):
        p.retired_ids(["03.feature.x"], 4)
    assert p.validate()


@pytest.mark.parametrize("content,match", [
    ("- name: x\n  base: '01'\n", "missing"),
    ("- name: Bad-Name\n  base: '01'\n  expect_failing: [01.feature.a]\n", "bad name"),
    ("- name: x\n  base: one\n  expect_failing: [01.feature.a]\n", "two-digit"),
    ("- name: x\n  base: '01'\n  expect_failing: []\n", "non-empty"),
    ("- name: x\n  base: '01'\n  expect_failing: []\n  caught_by: lint\n", "caught_by"),
    ("- name: x\n  base: '01'\n  expect_failing: [01.feature.a]\n  extra: 1\n", "unknown keys"),
])
def test_malformed_mutants_rejected(tmp_path, content, match):
    root = _copy(tmp_path)
    (root / "mutants/mutants.yaml").write_text(content)
    with pytest.raises(PackError, match=match):
        load_pack(root).mutants()


def test_validate_reports_missing_pieces(tmp_path):
    root = _copy(tmp_path)
    (root / "mutants/trims_body.patch").unlink()
    (root / "stages/03-offset-paging/openapi.yaml").unlink()
    shutil.rmtree(root / "stages/02-list")
    problems = load_pack(root).validate()
    assert any("02-list: stage directory missing" in p for p in problems)
    assert any("03-offset-paging/openapi.yaml: missing" in p for p in problems)
    assert any("patch missing for mutant trims_body" in p for p in problems)


def test_mutant_caught_outside_pytest(tmp_path):
    import shutil
    from pathlib import Path
    src = Path(__file__).parent / "fixtures" / "samplepack"
    root = tmp_path / "p"
    shutil.copytree(src, root)
    (root / "mutants" / "mutants.yaml").write_text(
        "- name: trims_body\n  base: '01'\n  expect_failing: []\n  caught_by: rollout\n")
    (m,) = load_pack(root).mutants()
    assert m.expect_failing == () and m.caught_by == "rollout"
