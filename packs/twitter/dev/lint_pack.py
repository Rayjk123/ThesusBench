"""Lint the pack: OpenAPI validates raw and sliced, tickets render, stage files agree."""
import sys

import jinja2
import yaml

sys.path.insert(0, "packs/twitter/dev/shim")
import importlib.util
from pathlib import Path

from openapi_spec_validator import validate

spec = importlib.util.spec_from_file_location("shim", "packs/twitter/dev/shim/conftest.py")
# avoid importing conftest (pytest deps fine) -- reuse slice_openapi
shim = importlib.util.module_from_spec(spec); spec.loader.exec_module(shim)
pack = yaml.safe_load(open("packs/twitter/pack.yaml"))
env = jinja2.Environment(undefined=jinja2.StrictUndefined)
for st in pack["stages"]:
    d = next(Path("packs/twitter/stages").glob(f"{st['number']:02d}-{st['slug']}"))
    raw = yaml.safe_load((d/"openapi.yaml").read_text())
    validate(raw)
    for n in range(1, st["number"]+1):
        validate(shim.slice_openapi(raw, n))
    sliced = shim.slice_openapi(raw, st["number"])
    assert "x-theseus" not in yaml.safe_dump(sliced)
    out = env.from_string((d/"ticket.md.tmpl").read_text()).render(**pack["ticket_vars"])
    print(d.name, "openapi ok; ticket rendered", len(out), "chars; paths:", list(sliced["paths"]))
# stage N file sliced at N must equal stage 3 file sliced at N
s3 = yaml.safe_load(open("packs/twitter/stages/03-offset-paging/openapi.yaml"))
for n, name in [(1,"01-crud"),(2,"02-list")]:
    sn = yaml.safe_load(open(f"packs/twitter/stages/{name}/openapi.yaml"))
    a, b = shim.slice_openapi(sn, n), shim.slice_openapi(s3, n)
    a["info"].pop("version"); b["info"].pop("version")
    assert a == b, name
print("stage 1/2 files == stage 3 file sliced to 1/2")
