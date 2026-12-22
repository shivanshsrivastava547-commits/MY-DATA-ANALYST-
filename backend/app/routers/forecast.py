"""Forecast API: deterministic Q1 2026 time-series section for a stored job.

Reuses the cached metric report (computing and persisting it lazily for legacy
jobs). The response is the forecast section values: the rules-based reference
plus the time-series baselines, rolling backtest metrics, prediction intervals
and selected method from `app.core.forecast`.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.core import metric_engine
from app.core.job_manager_file import get_job, save_job_metrics

router = APIRouter()


def _require_job(job_id: str) -> dict:
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _is_cached(report: dict, ruleset: str) -> bool:
    rules_file = report.get("rules_file")
    return report.get("ruleset") == ruleset or (
        isinstance(rules_file, str) and rules_file.rsplit(".", 1)[0] == ruleset
    )


@router.get("/jobs/{job_id}")
def get_job_forecast(
    job_id: str,
    ruleset: str = Query(default=metric_engine.DEFAULT_RULESET),
):
    """Return the forecast section including time-series baselines and backtests."""
    job = _require_job(job_id)
    cached_report = job.get("metrics")
    was_cached = isinstance(cached_report, dict) and _is_cached(cached_report, ruleset)
    if not was_cached:
        try:
            cached_report = metric_engine.compute_metrics(
                metric_engine.load_job_tables(job["data"]), ruleset
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        save_job_metrics(job_id, cached_report)
    forecast = (cached_report.get("values") or {}).get("forecast") or {}
    return {"job_id": job_id, "forecast": forecast, "cached": was_cached}