"""Headless benchmark pipeline -> structured JSON for the eval grader.

Runs the same core steps as upload: read every CSV -> build multi-table job
payload -> deterministic DQ report -> deterministic metric report. No server,
database, job files or LLM calls are required, and expected/actual comparisons
are made on the structured JSON, never on rendered markdown.

The structured document shape (`normalize_dq` + `build_structured_output`)
lives in `app/core/report_builder.py` so the report builder, the API and the
eval harness share one source of truth.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from app.agents.file_processor import read_table
from app.core.dq_engine import run_dq
from app.core.metric_engine import DEFAULT_RULESET, compute_metrics
from app.core.multi_table import build_job_data
from app.core.report_builder import build_structured_output, normalize_dq

ROOT = Path(__file__).resolve().parents[1]


def run_benchmark_pipeline(
    data_dir: str | Path,
    ruleset: str = DEFAULT_RULESET,
) -> tuple[dict[str, Any], dict[str, float]]:
    """Execute the complete deterministic benchmark pipeline headlessly."""
    data_dir = Path(data_dir)
    started = time.perf_counter()
    csv_paths = sorted(data_dir.glob("*.csv"))
    if not csv_paths:
        raise FileNotFoundError(f"No CSV files found in {data_dir}")

    loaded: list[tuple[str, bytes, Any]] = []
    files: list[dict[str, Any]] = []
    for path in csv_paths:
        content = path.read_bytes()
        frame = read_table(content, path.name)
        loaded.append((path.name, content, frame))
        files.append({
            "name": path.name,
            "rows": len(frame),
            "columns": len(frame.columns),
            "sha256": hashlib.sha256(content).hexdigest()[:16],
        })
    payload = build_job_data(loaded)
    frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
    parsed_at = time.perf_counter()

    dq_report = run_dq(frames, payload.get("relationships"))
    dq_at = time.perf_counter()
    metrics_report = compute_metrics(frames, ruleset)
    metrics_at = time.perf_counter()

    structured = build_structured_output(payload, dq_report, metrics_report)
    dataset_hash = hashlib.sha256(
        json.dumps([(f["name"], f["sha256"]) for f in files], sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    structured["dataset"]["files"] = files
    structured["dataset"]["hash"] = dataset_hash
    structured["dataset"]["table_count"] = len(files)

    timings = {
        "parse_ms": round((parsed_at - started) * 1000, 1),
        "dq_ms": round((dq_at - parsed_at) * 1000, 1),
        "metrics_ms": round((metrics_at - dq_at) * 1000, 1),
        "total_ms": round((metrics_at - started) * 1000, 1),
    }
    return structured, timings