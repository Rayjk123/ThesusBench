"""pytest stash keys shared by the plugin and fixtures."""
from __future__ import annotations

from typing import Any

import pytest

from theseus.grader.selection import TestInfo

INFO_KEY = pytest.StashKey[TestInfo]()
SUITE_KEY = pytest.StashKey[str]()
STATE_KEY = pytest.StashKey[Any]()
