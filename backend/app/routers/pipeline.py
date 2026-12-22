"""Pipeline orchestration API: run/resume the resumable stage DAG via Celery."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from app.celery_app import celery_app
from app.core import metric_engine
from app.core import pipeline as pipeline_core
from app.core.job_manager_file import get_job

router = APIRouter()


class PipelineRunRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    ruleset: str = metric_engine.DEFAULT_RULESET
    model_version: str | None = None
    force: bool = False


def _require_job(job_id: str) -> dict:
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/run")
def run_job_pipeline(job_id: str, request: PipelineRunRequest | None = None):
    """Dispatch the job pipeline through Celery (eager mode returns full state)."""
    _require_job(job_id)
    req = request or PipelineRunRequest()
    try:
        metric_engine.load_ruleset(req.ruleset)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    task = pipeline_core.run_pipeline_task.delay(
        job_id, req.ruleset, req.model_version, req.force
    )
    if getattr(celery_app.conf, "task_always_eager", False):
        try:
            return task.get()
        except pipeline_core.PipelineJobNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"job_id": job_id, "status": "queued", "task_id": getattr(task, "id", None)}


@router.post("/jobs/{job_id}/resume")
def resume_job_pipeline(job_id: str, request: PipelineRunRequest | None = None):
    """Alias of /run; completed stages are skipped via their cache keys."""
    return run_job_pipeline(job_id, request)


@router.get("/jobs/{job_id}")
def get_job_pipeline(job_id: str):
    """Return persisted pipeline stage status/outputs for a job."""
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    state = pipeline_core.get_pipeline_status(job_id)
    if state is None:
        return {
            "job_id": job_id,
            "status": "not_started",
            "order": list(pipeline_core.STAGE_ORDER),
            "dependencies": {
                stage: list(deps) for stage, deps in pipeline_core.STAGE_DEPENDENCIES.items()
            },
            "stages": {},
        }
    return state