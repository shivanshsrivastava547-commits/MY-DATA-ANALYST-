from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from time import perf_counter

from app.core import dq_explain
from app.core.dq_engine import build_dq_report
from app.core.job_manager_file import (
    get_job,
    save_job_dq,
    save_job_dq_decisions,
    save_job_dq_explanation,
)
from app.core.llm import is_llm_configured, llm_error_metadata
from app.core.security import TokenData, ensure_record_access, get_current_user
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, traced

router = APIRouter()


def _load_job_report(job_id: str, token_data: TokenData) -> tuple[dict, dict]:
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    ensure_record_access(job, token_data)
    report = job.get("dq")
    if not isinstance(report, dict):
        report = build_dq_report(job["data"])
        save_job_dq(job_id, report)
    return job, report


@router.get("/jobs/{job_id}")
def get_job_dq(job_id: str, token_data: TokenData = Depends(get_current_user)):
    """Return the cached deterministic DQ report for a job (computing it for legacy jobs)."""
    job, report = _load_job_report(job_id, token_data)
    return {
        "job_id": job_id,
        "report": report,
        "explanation": job.get("dq_explanation"),
        "decisions": job.get("dq_decisions") or {},
    }


class DqDecisionsRequest(BaseModel):
    decisions: dict[str, str] = {}


@router.put("/jobs/{job_id}/decisions")
def save_job_dq_decisions_endpoint(
    job_id: str,
    request: DqDecisionsRequest,
    token_data: TokenData = Depends(get_current_user),
):
    """Save analyst accept/reject decisions keyed by finding index."""
    _, report = _load_job_report(job_id, token_data)
    issue_count = len(report.get("issues") or [])
    clean: dict[str, str] = {}
    for key, value in request.decisions.items():
        if value not in {"pending", "accepted", "rejected"}:
            raise HTTPException(status_code=422, detail=f"Invalid decision for finding {key}")
        if not str(key).isdigit() or not (0 <= int(key) < issue_count):
            raise HTTPException(status_code=422, detail=f"Unknown finding index: {key}")
        clean[str(int(key))] = value
    save_job_dq_decisions(job_id, clean)
    return {"job_id": job_id, "decisions": clean}


@traced(name="api.dq_explain", run_type="chain")
def _explain_traced(job_id: str, report: dict):
    add_trace_tags("api", "dq")
    add_trace_metadata(job_id=job_id, issues=len(report.get("issues") or []))
    return dq_explain.explain_dq_report(report)


@router.post("/jobs/{job_id}/explain")
async def explain_job_dq(job_id: str, token_data: TokenData = Depends(get_current_user)):
    """Use the LLM to explain the stored deterministic findings (counts are never altered)."""
    _, report = _load_job_report(job_id, token_data)
    if not is_llm_configured():
        raise HTTPException(status_code=503, detail="AI service not configured")

    started = perf_counter()
    try:
        result = _explain_traced(job_id, report)
    except Exception as exc:
        add_trace_metadata(**llm_error_metadata("dq explanation", exc))
        text = str(exc).lower()
        if any(token in text for token in ("429", "resource_exhausted", "quota", "rate limit")):
            raise HTTPException(
                status_code=429,
                detail="AI provider rate limit reached. Please wait a moment and try again.",
            )
        raise HTTPException(status_code=502, detail="AI provider request failed. Please try again.")

    explanation = {
        "content": result["explanation"],
        "model": result["model"],
        "fallback": result.get("fallback", False),
    }
    save_job_dq_explanation(job_id, explanation)
    add_trace_metadata(dq_explain_ms=elapsed_ms(started), dq_prompt_chars=result.get("prompt_chars"))
    return {"job_id": job_id, "explanation": explanation}
