"""Read stored eval runs for the frontend eval results dashboard."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# Patched by tests; points at the repo-level evals/results directory.
RESULTS_DIR = Path(__file__).resolve().parents[3] / "evals" / "results"
_SAFE_RUN = re.compile(r"^[A-Za-z0-9_.-]+$")


def _run_summary(run: dict[str, Any], run_id: str) -> dict[str, Any]:
    summary = run.get("summary") or {}
    comparison = run.get("comparison") or {}
    return {
        "run_id": run.get("run_id") or run_id,
        "tag": run.get("tag"),
        "created_at": run.get("created_at"),
        "versions": run.get("versions") or {},
        "overall": summary.get("overall") or {},
        "by_section": summary.get("by_section") or {},
        "by_kind": summary.get("by_kind") or {},
        "comparison": {
            "baseline_run_id": (comparison.get("baseline") or {}).get("run_id"),
            "delta": (comparison.get("overall") or {}).get("delta"),
            "regressions": len(comparison.get("regressed") or []),
            "improvements": len(comparison.get("improved") or []),
        } if comparison else None,
    }


def list_eval_results(limit: int = 20) -> list[dict[str, Any]]:
    """List stored eval run summaries, newest first."""
    if not RESULTS_DIR.is_dir():
        return []
    runs: list[dict[str, Any]] = []
    paths = sorted(
        RESULTS_DIR.glob("*.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or "summary" not in data:
            continue
        runs.append(_run_summary(data, path.stem))
        if len(runs) >= max(1, int(limit)):
            break
    return runs


def get_eval_result(run_id: str) -> dict[str, Any]:
    """Return a full stored eval result JSON by run id."""
    if not _SAFE_RUN.fullmatch(run_id or "") or ".." in run_id:
        raise ValueError("Invalid run id")
    path = RESULTS_DIR / f"{run_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Eval run not found: {run_id}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid eval result file")
    return data