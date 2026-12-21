"""Wire every request that belongs to one analysis into a single LangSmith trace.

The analysis flow (upload -> analyze -> cleaning review(s) -> charts ->
insights -> chat) is spread over several HTTP requests. A root run is started
at upload and its reference (dotted order) is stored next to the job/analysis
JSON. Later requests look up that reference and bind it as the tracing parent,
so all spans land in the same trace. Every helper is a no-op when LangSmith
tracing is disabled.
"""

from __future__ import annotations

from typing import Any, Optional

from app.core import tracing
from app.core.job_manager_file import (
    get_analysis,
    get_job,
    save_analysis_trace,
    save_job_trace,
)

FLOW_TAGS = ["analysis-flow"]


def _clean(values: dict) -> dict:
    return {k: v for k, v in values.items() if v is not None}


def add_metadata(flow: Optional[dict], **metadata: Any) -> Optional[dict]:
    """Merge metadata into the in-memory flow reference (sent on next finish)."""
    if not flow:
        return flow
    merged = dict(flow.get("metadata") or {})
    merged.update(_clean(metadata))
    flow["metadata"] = merged
    return flow


def start_job_flow(
    job_id: str,
    filename: Optional[str] = None,
    size_bytes: Optional[int] = None,
) -> Optional[dict]:
    """Start the flow root for an upload and persist it on the job."""
    name = f"analysis flow — {filename}" if filename else f"analysis flow — {job_id[:8]}"
    meta = _clean({"job_id": job_id, "filename": filename, "size_bytes": size_bytes})
    flow = tracing.start_flow_trace(
        name=name,
        inputs=meta,
        metadata=meta,
        tags=FLOW_TAGS,
    )
    if flow:
        save_job_trace(job_id, flow)
    return flow


def for_job(
    job_id: Optional[str],
    filename: Optional[str] = None,
    *,
    create_if_missing: bool = True,
) -> Optional[dict]:
    """Return the flow reference stored on a job, creating it if needed."""
    if not job_id:
        return None
    job = get_job(job_id)
    if not job:
        return None
    flow = job.get("trace")
    if flow:
        return flow
    if not create_if_missing or not tracing.is_langsmith_enabled():
        return None
    data = job.get("data") or {}
    return start_job_flow(job_id, filename=filename or data.get("filename"))


def for_analysis(analysis_id: str, analysis: Optional[dict] = None) -> Optional[dict]:
    """Return the flow reference for an analysis (falling back to its job)."""
    if analysis is None:
        analysis = get_analysis(analysis_id) or {}
    flow = analysis.get("trace")
    if flow:
        return flow
    if not tracing.is_langsmith_enabled():
        return None

    job_id = analysis.get("job_id")
    flow = for_job(job_id) if job_id else None
    if not flow:
        # Legacy analysis whose upload/analyze happened before flow traces.
        flow = tracing.start_flow_trace(
            name=f"analysis flow — {analysis_id[:8]}",
            inputs=_clean({"analysis_id": analysis_id, "job_id": job_id}),
            metadata=_clean(
                {
                    "analysis_id": analysis_id,
                    "job_id": job_id,
                    "user_id": analysis.get("user_id"),
                }
            ),
            tags=FLOW_TAGS,
        )
        if flow and job_id and get_job(job_id):
            save_job_trace(job_id, flow)
    if flow:
        save_analysis_trace(analysis_id, flow)
    return flow


def bind(flow: Optional[dict]):
    """Context manager binding the flow root as parent of current tracing."""
    return tracing.flow_context(flow)


def note(flow: Optional[dict], **metadata: Any) -> Optional[dict]:
    """Keep extra stage info in memory until the flow is finalised."""
    return add_metadata(flow, **metadata)


def note_stage_duration(flow: Optional[dict], stage: str, duration_ms: float) -> Optional[dict]:
    """Accumulate a stage duration (ms) in the flow metadata for the single root update."""
    if not flow:
        return flow
    durations = dict((flow.get("metadata") or {}).get("stage_durations") or {})
    durations[stage] = round(float(durations.get(stage, 0) or 0) + float(duration_ms), 1)
    return add_metadata(flow, stage_durations=durations)


def finalize(
    flow: Optional[dict],
    *,
    outputs: Optional[dict] = None,
    metadata: Optional[dict] = None,
    error: Optional[str] = None,
) -> bool:
    """Close the flow root once the pipeline is done.

    LangSmith only allows a single update per run, so this should be called
    once (insights ready, or a fatal upload/EDA error). Later requests such as
    chat messages still attach to the same root as children. Callers that
    persist the flow reference should save it afterwards so the ``finalized``
    flag is not lost.
    """
    return tracing.finish_flow_trace(flow, outputs=outputs, metadata=metadata, error=error)
