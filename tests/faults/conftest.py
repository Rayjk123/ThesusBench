"""Harness fault tests (V5). The Docker ones (marker `docker`) run only with `-m docker` or
THESEUS_DOCKER_TESTS=1: they bring up real stacks and take several minutes each."""
import os

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "docker: needs a Docker daemon")


def pytest_collection_modifyitems(config, items):
    if "docker" in (config.getoption("-m") or "") or os.environ.get("THESEUS_DOCKER_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="Docker test: run with -m docker or THESEUS_DOCKER_TESTS=1")
    for i in items:
        if "docker" in i.keywords and "tests/faults" in str(i.fspath):
            i.add_marker(skip)
