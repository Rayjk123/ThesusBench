"""Stage 1 feature: body validation (every row of the issue table), code-point length,
exact storage, unknown fields, JSON, content type and size."""
import json

import pytest

pytestmark = [pytest.mark.stage(1), pytest.mark.suite("feature")]

EMOJI = "\U0001F600"  # one code point, four UTF-8 bytes
MIXED_SCRIPT = (
    "Hello "  # Latin
    "\u041f\u0440\u0438\u0432\u0435\u0442 "  # Cyrillic
    "\u3053\u3093\u306b\u3061\u306f "  # Japanese
    "\u0645\u0631\u062d\u0628\u0627 "  # Arabic
    "\u0928\u092e\u0938\u094d\u0924\u0947 "  # Devanagari, with a combining virama
    "e\u0301 "  # combining acute
    "\U0001F44B\U0001F3FD "  # emoji with a skin-tone modifier (two code points)
    "\u05e9\u05dc\u05d5\u05dd"  # Hebrew
)


def _pad(prefix, total):
    assert len(prefix) <= total
    return prefix + "x" * (total - len(prefix))


def _assert_issue(r, issue, field="body"):
    assert r.status_code == 400, f"expected 400, got {r.status_code}: {r.text[:300]}"
    err = r.json()["error"]
    assert err["code"] == "validation_failed", err
    assert {"field": field, "issue": issue} in [
        {"field": d.get("field"), "issue": d.get("issue")} for d in err.get("details", [])
    ], err


def _create(api, body):
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def test_body_missing_required(api):
    _assert_issue(api.post("/messages", json={}), "required")


@pytest.mark.parametrize("value", [None, 42, [], {}, True], ids=["null", "number", "array", "object", "bool"])
def test_body_not_string_type(api, value):
    _assert_issue(api.post("/messages", json={"body": value}), "type")


@pytest.mark.parametrize("value", ["", " ", " \t\n\r  "], ids=["empty", "space", "whitespace_mix"])
def test_body_blank(api, value):
    _assert_issue(api.post("/messages", json={"body": value}), "blank")


def test_body_281_too_long(api, unique):
    _assert_issue(api.post("/messages", json={"body": _pad(unique(), 281)}), "too_long")


def test_body_281_emoji_too_long(api):
    _assert_issue(api.post("/messages", json={"body": EMOJI * 281}), "too_long")


def test_body_nul_invalid_char(api, unique):
    _assert_issue(api.post("/messages", json={"body": unique() + "\u0000end"}), "invalid_char")


@pytest.mark.critical
def test_body_280_accepted(api, unique):
    body = _pad(unique(), 280)
    msg = _create(api, body)
    assert msg["body"] == body
    assert api.get(f"/messages/{msg['id']}").json()["body"] == body


def test_body_280_emoji(api):
    body = EMOJI * 280
    msg = _create(api, body)
    assert msg["body"] == body
    assert api.get(f"/messages/{msg['id']}").json()["body"] == body


def test_body_280_mixed_script(api, unique):
    body = _pad(unique() + " " + MIXED_SCRIPT + " ", 280)
    assert len(body) == 280
    msg = _create(api, body)
    assert api.get(f"/messages/{msg['id']}").json()["body"] == body


def test_combining_marks_count_separately(api):
    # 140 letters each with a combining mark: 280 code points (140 graphemes) is accepted,
    # 141 of them (282 code points) is rejected.
    assert _create(api, "e\u0301" * 140)["body"] == "e\u0301" * 140
    _assert_issue(api.post("/messages", json={"body": "e\u0301" * 141}), "too_long")


def test_whitespace_preserved(api, unique):
    body = "  " + unique() + "  \n\t "
    msg = _create(api, body)
    assert msg["body"] == body
    assert api.get(f"/messages/{msg['id']}").json()["body"] == body
    patched = "\t" + unique("p-") + "   "
    assert api.patch(f"/messages/{msg['id']}", json={"body": patched}).json()["body"] == patched
    assert api.get(f"/messages/{msg['id']}").json()["body"] == patched


def test_body_stored_without_escaping(api, unique):
    body = unique() + ' <b>&amp;</b> "quoted" \\back\\slash \u00e9 caf\u00e9 \u2603'
    msg = _create(api, body)
    assert api.get(f"/messages/{msg['id']}").json()["body"] == body


def test_odd_unicode_roundtrip(api, payloads, unique):
    for s in payloads.odd_unicode:
        body = unique() + " " + s
        if len(body) > 280:
            body = body[:280]
        msg = _create(api, body)
        assert api.get(f"/messages/{msg['id']}").json()["body"] == body, repr(s)


@pytest.mark.parametrize(
    "value,issue",
    [({}, "required"), ({"body": None}, "type"), ({"body": "   "}, "blank"),
     ({"body": "x" * 281}, "too_long"), ({"body": "a\u0000b"}, "invalid_char")],
    ids=["required", "type", "blank", "too_long", "invalid_char"],
)
def test_patch_rejects_invalid_body(api, unique, value, issue):
    msg = _create(api, unique())
    _assert_issue(api.patch(f"/messages/{msg['id']}", json=value), issue)
    assert api.get(f"/messages/{msg['id']}").json() == msg


def test_unknown_field_rejected_on_create(api, unique):
    r = api.post("/messages", json={"body": unique(), "color": "red"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "unknown_field"


def test_unknown_field_rejected_on_patch(api, unique):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", json={"body": unique("new-"), "color": "red"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "unknown_field"
    assert api.get(f"/messages/{msg['id']}").json() == msg


@pytest.mark.parametrize("raw", ["[]", '"hello"', "42", "null", '[{"body": "x"}]'],
                         ids=["array", "string", "number", "null", "array_of_object"])
def test_non_object_json_invalid(api, raw):
    r = api.post("/messages", content=raw.encode(), headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_json"


def test_malformed_json_on_patch_400(api, unique):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", content=b"{body:", headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_json"
    assert api.get(f"/messages/{msg['id']}").json() == msg


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded", "application/xml"],
                         ids=["text_plain", "form", "xml"])
def test_wrong_content_type_415(api, unique, ctype):
    payload = json.dumps({"body": unique()}).encode()
    r = api.post("/messages", content=payload, headers={"content-type": ctype})
    assert r.status_code == 415
    assert r.json()["error"]["code"] == "unsupported_media_type"


def test_wrong_content_type_on_patch_415(api, unique):
    msg = _create(api, unique())
    r = api.patch(f"/messages/{msg['id']}", content=json.dumps({"body": "new"}).encode(),
                  headers={"content-type": "text/plain"})
    assert r.status_code == 415
    assert r.json()["error"]["code"] == "unsupported_media_type"
    assert api.get(f"/messages/{msg['id']}").json() == msg


def test_json_with_charset_accepted(api, unique):
    body = unique() + " \u00e9"
    r = api.post("/messages", content=json.dumps({"body": body}).encode(),
                 headers={"content-type": "application/json; charset=utf-8"})
    assert r.status_code == 201, r.text
    assert r.json()["body"] == body


def test_body_over_64kb_413(api):
    payload = json.dumps({"body": "A" * 70_000}).encode()
    r = api.post("/messages", content=payload, headers={"content-type": "application/json"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_body_under_64kb_checked_for_length(api):
    # Well under the size limit but far over 280 code points: a validation error, not 413.
    _assert_issue(api.post("/messages", json={"body": "A" * 10_000}), "too_long")
