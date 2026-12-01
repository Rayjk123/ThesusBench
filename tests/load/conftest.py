"""Load tests. Unit tests need no Docker. Docker tests (marker `docker`) run only with
`-m docker` or THESEUS_LOAD_DOCKER=1, since they take a minute and pull grafana/k6."""
import os

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "docker: needs a Docker daemon")


def pytest_collection_modifyitems(config, items):
    if "docker" in (config.getoption("-m") or "") or os.environ.get("THESEUS_LOAD_DOCKER") == "1":
        return
    skip = pytest.mark.skip(reason="Docker test: run with -m docker or THESEUS_LOAD_DOCKER=1")
    for i in items:
        if "docker" in i.keywords and "tests/load" in str(i.fspath):
            i.add_marker(skip)
