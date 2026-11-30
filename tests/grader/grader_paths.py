"""Paths shared by the grader tests (importable because pytest puts this folder on sys.path)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAMPLEPACK = Path(__file__).parent / "fixtures" / "samplepack"
GOLDEN = Path(__file__).parent / "golden"
FAKE_ADAPTER = "tests.grader.fakeapp.adapter:FakeEnvAdapter"

if str(ROOT) not in sys.path:  # so tests.grader.fakeapp is importable
    sys.path.insert(0, str(ROOT))
