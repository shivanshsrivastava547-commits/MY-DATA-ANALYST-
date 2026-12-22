from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from time import perf_counter

from app.core import metric_engine
from app.core.job_manager_file import get_job, save_job_metrics
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, traced

router = APIRouter()


class MetricRunRequest(BaseModel):
    ruleset: str = metric_engine.DEFAULT_RULESET


def _require_job(job_id: str) -> dict:
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _compute(job: dict, ruleset: str) -> dict:
    try:
        return metric_engine.compute_metrics(metric_engine.load_job_tables(job["data"]), ruleset)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _is_cached(report: dict, ruleset: str) -> bool:
    if not isinstance(report, dict):
        return False
    rules_file = report.get("rules_file")
    return report.get("ruleset") == ruleset or (
        isinstance(rules_file, str) and rules_file.rsplit(".", 1)[0] == ruleset
    )


@traced(name="api.metrics_run", run_type="chain")
def _run_traced(job_id: str, ruleset: str, job: dict) -> dict:
    add_trace_tags("api", "metrics")
    add_trace_metadata(job_id=job_id, ruleset=ruleset)
    return _compute(job, ruleset)


@router.get("/rulesets")
def list_metric_rulesets():
    """List the declarative business-rule rulesets shipped with the engine."""
    return {"rulesets": metric_engine.list_rulesets()}


@router.get("/rulesets/{name}")
def get_metric_ruleset(name: str):
    """Return a named ruleset's rules and version."""
    try:
        rules, path = metric_engine.load_ruleset(name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"name": rules["name"], "version": rules["version"], "rules_file": path.name, "rules": rules}


@router.post("/jobs/{job_id}/run")
def run_job_metrics(job_id: str, request: MetricRunRequest | None = None):
    """Compute and cache traceable metrics for a job with a named ruleset."""
    job = _require_job(job_id)
    ruleset = (request or MetricRunRequest()).ruleset
    started = perf_counter()
    report = _run_traced(job_id, ruleset, job)
    save_job_metrics(job_id, report)
    add_trace_metadata(metrics_ms=elapsed_ms(started))
    return {"job_id": job_id, "report": report, "cached": False}


@router.get("/jobs/{job_id}")
def get_job_metrics(job_id: str, ruleset: str = metric_engine.DEFAULT_RULESET):
    """Return cached metrics for a job, computing them lazily when needed."""
    job = _require_job(job_id)
    cached = job.get("metrics")
    if _is_cached(cached, ruleset):
        return {"job_id": job_id, "report": cached, "cached": True}
    started = perf_counter()
    report = _run_traced(job_id, ruleset, job)
    save_job_metrics(job_id, report)
    add_trace_metadata(metrics_ms=elapsed_ms(started))
    return {"job_id": job_id, "report": report, "cached": False}
