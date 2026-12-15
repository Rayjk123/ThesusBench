"""The candidate receives the rules tested by the Twitter grader."""

from pathlib import Path

from theseus.orchestrator.infra import infra_md
from theseus.packloader import load_pack

ROOT = Path(__file__).resolve().parents[2] / "packs" / "twitter"


def test_rendered_infra_explains_query_names_and_json_nesting():
    infra = infra_md(ROOT)
    assert "After URL decoding, bracket notation for a declared scalar" in infra
    assert "Ignore unrelated query names" in infra
    assert "A retired parameter's rules still apply to its bracketed forms" in infra
    assert "bounded nesting policy" in infra
    assert "return `400 invalid_json` before validating individual fields" in infra


def test_rendered_tickets_define_stage_specific_validation():
    pack = load_pack(ROOT)
    feed = pack.render_ticket(2)
    assert "`limit` after URL decoding return `400 validation_failed`" in feed
    assert "Ignore unrelated query names" in feed

    offset = pack.render_ticket(3)
    assert "`offset` after URL decoding return `400 validation_failed`" in offset
    assert "`page.limit` and `page.offset` report the effective values" in offset

    accounts = pack.render_ticket(4)
    assert "A missing value or wrong type gets `400 validation_failed`" in accounts
    assert "a string that fails the sign-up rules" in accounts
    assert "reject any field outside the endpoint's request schema" in accounts.lower()

    cursor = pack.render_ticket(5)
    assert "`cursor` after URL decoding also gets `400 invalid_cursor`" in cursor
    assert "A list request containing `offset` gets `400 offset_not_supported`" in cursor
    assert "Unrelated query parameters are still ignored" in cursor


def test_later_tickets_define_profile_and_cursor_scope():
    pack = load_pack(ROOT)
    assert "return Profile objects, including both counts" in pack.render_ticket(6)
    home = pack.render_ticket(7)
    assert "belongs to Home and the signed-in viewer" in home
    assert "another viewer or list returns 400 `invalid_cursor`" in home


def test_later_tickets_define_hidden_writes_and_ranked_navigation():
    pack = load_pack(ROOT)
    blocks = pack.render_ticket(16)
    assert "bookmark a hidden message, return 404" in blocks
    ranked = pack.render_ticket(17)
    assert "keep `order=chronological` in the URL" in ranked
    assert "incompatible order returns 400 `invalid_cursor`" in ranked
