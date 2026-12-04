import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def proxy_mod():
    name = "theseus_model_proxy"
    path = ROOT / "docker" / "model-proxy" / "proxy.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        # Dataclasses on Python 3.12 resolve postponed annotations via sys.modules.
        patch.setitem(sys.modules, name, mod)
        spec.loader.exec_module(mod)
        yield mod
