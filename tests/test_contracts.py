"""Smoke checks on the frozen contracts."""
import json
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_schemas_are_valid():
    for p in (ROOT / "schemas").glob("*.json"):
        jsonschema.Draft202012Validator.check_schema(json.loads(p.read_text()))


def test_twitter_pack_yaml_validates():
    schema = json.loads((ROOT / "schemas/pack.schema.json").read_text())
    jsonschema.validate(yaml.safe_load((ROOT / "packs/twitter/pack.yaml").read_text()), schema)


def test_interfaces_import():
    import theseus.env.api  # noqa: F401
    import theseus.env.endpoints  # noqa: F401
    import theseus.grader.interfaces  # noqa: F401
