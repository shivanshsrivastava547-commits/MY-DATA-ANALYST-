# app/routers/charts.py
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from time import perf_counter
from app.agents.chart_agent import generate_charts
from app.core.job_manager_file import get_analysis, save_analysis_trace
from app.core.security import TokenData, ensure_record_access, get_current_user
from app.core import flow as flow_trace
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, traced

router = APIRouter()


class ChartRequest(BaseModel):
    analysis_id: str


def _trace_chart_outputs(output: dict) -> dict:
    return {
        "analysis_id": output.get("analysis_id"),
        "charts_count": len(output.get("charts", []) or []),
        "error": output.get("error"),
    }


@traced(name="api.charts", run_type="chain", process_outputs=_trace_chart_outputs)
def _create_charts_traced(analysis_id: str):
    analysis = get_analysis(analysis_id)
    add_trace_tags("api", "charts")
    add_trace_metadata(analysis_id=analysis_id, job_id=(analysis or {}).get("job_id"))
    try:
        result = generate_charts(analysis_id)
        print(f"Charts generated: {len(result) if isinstance(result, list) else 'unknown'}")
    except Exception as e:
        print(f"Error generating charts: {str(e)}")
        import traceback
        traceback.print_exc()
        return {
            "analysis_id": analysis_id,
            "charts": [],
            "error": str(e)
        }

    # Fetch and return the generated charts
    updated_analysis = get_analysis(analysis_id)
    return {
        "analysis_id": analysis_id,
        "charts": updated_analysis.get("charts", [])
    }


@router.post("")
def create_charts(request: ChartRequest, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(request.analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)

    # Charts are a child span of the flow root; the root itself is finalised
    # later (when insights are ready) because LangSmith allows a single update.
    flow = flow_trace.for_analysis(request.analysis_id, analysis)
    started = perf_counter()
    with flow_trace.bind(flow):
        response = _create_charts_traced(request.analysis_id)
    flow_trace.note_stage_duration(flow, "charts", elapsed_ms(started))
    if flow:
        save_analysis_trace(request.analysis_id, flow)
    return response


@router.get("/{analysis_id}")
def get_charts(analysis_id: str, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)
    if "charts" not in analysis:
        raise HTTPException(status_code=404, detail="Charts not available yet")

    return {
        "analysis_id": analysis_id,
        "charts": analysis["charts"]
    }
