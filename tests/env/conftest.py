"""Fixtures for environment tests. Docker tests create stacks named envdev-t-*."""
import os
import secrets
import shutil
import subprocess

import pytest

# Keep everything this suite creates under the envdev- prefix.
os.environ.setdefault("THESEUS_PKGPROXY_PROJECT", "envdev-pkgproxy")

HELLO_V1 = "envdev-hello:v1"
HELLO_V2 = "envdev-hello:v2"
HELLO_BROKEN = "envdev-hello:broken"


def _docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    from theseus.env import dockercli

    try:
        return dockercli.run(["info", "--format", "{{.ServerVersion}}"], check=False, timeout=30).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def pytest_configure(config):
    config.addinivalue_line("markers", "docker: needs a Docker daemon")


def pytest_collection_modifyitems(config, items):
    if any("docker" in i.keywords for i in items) and not _docker_ok():
        skip = pytest.mark.skip(reason="Docker not available")
        for i in items:
            if "docker" in i.keywords:
                i.add_marker(skip)


@pytest.fixture(scope="session")
def hello_images():
    from theseus.env import images

    images.build_hello(HELLO_V1, version="v1")
    images.build_hello(HELLO_V2, version="v2")
    images.build_hello(HELLO_BROKEN, broken=True, version="broken")
    return {"v1": HELLO_V1, "v2": HELLO_V2, "broken": HELLO_BROKEN}


def new_stack_name(tag: str) -> str:
    return f"envdev-t-{tag}-{secrets.token_hex(2)}"


@pytest.fixture(scope="module")
def stack(hello_images):
    """A fresh clean-role stack running hello v1, torn down after the module."""
    from theseus.env import api

    name = new_stack_name("s")
    api.up(name, hello_images["v1"])
    yield name
    api.down(name)
    shutil.rmtree(_stack_dir(name), ignore_errors=True)


def _stack_dir(name):
    from theseus.env.stack import stack_dir

    return stack_dir(name)
