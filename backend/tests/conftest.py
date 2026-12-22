"""Pytest configuration/fixtures shared by the deterministic test suite."""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("LANGSMITH_TRACING", "false")
os.environ.setdefault("LANGCHAIN_TRACING_V2", "false")

ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = Path(__file__).resolve().parent
for path in (str(ROOT), str(ROOT / "backend"), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import pytest


@pytest.fixture(scope="session")
def synthetic_tables():
    """Deterministic 7-table fixture exercising every canonical rule."""
    from test_metrics_engine import _synthetic_tables
    return _synthetic_tables()


@pytest.fixture(scope="session")
def benchmark_frames():
    """Real Harbor & Hearth tables loaded once for benchmark rule checks."""
    from app.agents.file_processor import read_table
    from app.core.multi_table import build_job_data

    data_dir = ROOT / "benchmark_harbor_hearth" / "data"
    if not data_dir.is_dir():
        pytest.skip("benchmark dataset not present")
    loaded = []
    for path in sorted(data_dir.glob("*.csv")):
        content = path.read_bytes()
        loaded.append((path.name, content, read_table(content, path.name)))
    payload = build_job_data(loaded)
    frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
    return frames