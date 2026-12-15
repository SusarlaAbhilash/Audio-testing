"""Shared fixtures: one small synthetic multi-language film set, built once per test run."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def test_set(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("films")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "make_test_set.py"), str(out), "--seconds", "30"],
                   check=True)
    return out


@pytest.fixture(scope="session")
def truth(test_set: Path) -> dict:
    return json.loads((test_set / "truth.json").read_text())
