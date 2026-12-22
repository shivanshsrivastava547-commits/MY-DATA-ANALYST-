# app/routers/insights.py
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from time import perf_counter
from app.agents.insight_agent import generate_insights
from app.core.job_manager_file import get_analysis, save_analysis_trace
from app.core.security import TokenData, ensure_record_access, get_current_user
from app.core import flow as flow_trace
from app.core.llm import get_llm_model, get_llm_provider, is_llm_configured
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, traced

router = APIRouter()
ANALYSIS_VERSION = "1.0"


class InsightRequest(BaseModel):
    analysis_id: str


def _trace_insight_outputs(output: dict) -> dict:
    insights = output.get("insights", "")
    return {
        "analysis_id": output.get("analysis_id"),
        "insights_chars": len(insights) if isinstance(insights, (str, list)) else None,
        "error": output.get("error"),
    }


@traced(name="api.insights", run_type="chain", process_outputs=_trace_insight_outputs)
def _create_insights_traced(analysis_id: str):
    analysis = get_analysis(analysis_id)
    add_trace_tags("api", "insights")
    add_trace_metadata(analysis_id=analysis_id, job_id=(analysis or {}).get("job_id"))
    try:
        result = generate_insights(analysis_id)
        print(f"Insights generated: {result}")
    except Exception as e:
        print(f"Error generating insights: {str(e)}")
        import traceback
        traceback.print_exc()
        return {
            "analysis_id": analysis_id,
            "insights": f"Error generating insights: {str(e)}",
            "error": str(e)
        }

    # Fetch and return the generated insights
    updated_analysis = get_analysis(analysis_id)
    return {
        "analysis_id": analysis_id,
        "insights": updated_analysis.get("insights", "")
    }


def _finalize_flow(analysis_id: str, flow: dict | None, *, error: str | None = None, stage: str = "insights_ready") -> None:
    """Close the flow root with a final snapshot of the whole analysis.

    Insights are the last automatic stage of the flow, so the root run is
    finalised here (LangSmith allows only one update per run). Later chat
    messages still attach to this root as child spans.
    """
    refreshed = get_analysis(analysis_id) or {}
    eda = refreshed.get("eda") or {}
    prep = eda.get("preprocessing") or {}
    charts = refreshed.get("charts") or []
    insights_data = refreshed.get("insights")
    insights_chars = len(insights_data) if isinstance(insights_data, (str, list)) else 0
    flow_trace.finalize(
        flow,
        outputs={
            "analysis_id": analysis_id,
            "status": stage,
            "rows": eda.get("row_count"),
            "cleaned_rows": prep.get("cleaned_rows"),
            "charts_count": len(charts),
            "insights_chars": insights_chars,
        },
        metadata={
            "analysis_id": analysis_id,
            "job_id": refreshed.get("job_id"),
            "user_id": refreshed.get("user_id"),
            "stage": stage,
            "rows": eda.get("row_count"),
            "columns": eda.get("column_count"),
            "cleaned_rows": prep.get("cleaned_rows"),
            "data_quality_score": prep.get("data_quality_score"),
            "charts_count": len(charts),
            "insights_chars": insights_chars,
            "analysis_version": ANALYSIS_VERSION,
            "llm_provider": get_llm_provider(),
            "llm_model": get_llm_model(),
            "llm_configured": is_llm_configured(),
            "last_error": error,
        },
        error=None,
    )
    if flow:
        save_analysis_trace(analysis_id, flow)


@router.post("")
def create_insights(request: InsightRequest, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(request.analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)

    flow = flow_trace.for_analysis(request.analysis_id, analysis)
    started = perf_counter()
    with flow_trace.bind(flow):
        try:
            response = _create_insights_traced(request.analysis_id)
        except Exception as exc:
            flow_trace.note_stage_duration(flow, "insights", elapsed_ms(started))
            _finalize_flow(request.analysis_id, flow, error=str(exc), stage="insights_failed")
            raise
    flow_trace.note_stage_duration(flow, "insights", elapsed_ms(started))

    if response.get("error"):
        _finalize_flow(request.analysis_id, flow, error=response["error"], stage="insights_failed")
    else:
        _finalize_flow(request.analysis_id, flow, stage="insights_ready")
    return response


@router.get("/{analysis_id}")
def get_insights(analysis_id: str, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)

    insights = analysis.get("insights")
    if insights:
        return {
            "analysis_id": analysis_id,
            "insights": insights
        }

    # If insights are missing, attempt generation synchronously as a fallback.
    flow = flow_trace.for_analysis(analysis_id, analysis)
    started = perf_counter()
    try:
        with flow_trace.bind(flow):
            response = _create_insights_traced(analysis_id)
        flow_trace.note_stage_duration(flow, "insights", elapsed_ms(started))
        if response.get("error"):
            _finalize_flow(analysis_id, flow, error=response["error"], stage="insights_failed")
            return {
                "analysis_id": analysis_id,
                "insights": []
            }
        _finalize_flow(analysis_id, flow, stage="insights_ready")
        return {
            "analysis_id": analysis_id,
            "insights": response.get("insights") or []
        }
    except Exception as e:
        flow_trace.note_stage_duration(flow, "insights", elapsed_ms(started))
        print(f"Error generating insights on GET: {str(e)}")
        _finalize_flow(analysis_id, flow, error=str(e), stage="insights_failed")
        return {
            "analysis_id": analysis_id,
            "insights": []
        }
