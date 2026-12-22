from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from app.core.job_manager_file import get_analysis
from app.core.security import TokenData, ensure_record_access, get_current_user
from app.core import flow as flow_trace
from app.core.tracing import add_trace_metadata, add_trace_tags, traced

router = APIRouter()


class DashboardRequest(BaseModel):
    analysis_id: str


def _trace_dashboard_inputs(inputs: dict) -> dict:
    return {"analysis_id": inputs.get("analysis_id")}


def _trace_dashboard_outputs(output: dict) -> dict:
    widgets = (output.get("dashboard") or {}).get("widgets") or {}
    return {
        "analysis_id": output.get("analysis_id"),
        "charts_count": len(widgets.get("charts") or []),
        "has_insights": bool(widgets.get("insights")),
    }


@traced(
    name="api.dashboard",
    run_type="chain",
    process_inputs=_trace_dashboard_inputs,
    process_outputs=_trace_dashboard_outputs,
)
def _build_dashboard_traced(analysis_id: str, analysis: dict):
    add_trace_tags("api", "dashboard")
    add_trace_metadata(analysis_id=analysis_id, job_id=analysis.get("job_id"))
    # Simple dashboard payload derived from available analysis data
    dashboard = {
        "analysis_id": analysis_id,
        "widgets": {
            "summary": analysis.get("eda", {}).get("summary"),
            "charts": analysis.get("charts", []),
            "insights": analysis.get("insights"),
        },
    }

    return {
        "analysis_id": analysis_id,
        "dashboard": dashboard,
        "message": "Dashboard generated",
    }


@router.post("")
def build_dashboard(request: DashboardRequest, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(request.analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)

    flow = flow_trace.for_analysis(request.analysis_id, analysis)
    with flow_trace.bind(flow):
        return _build_dashboard_traced(request.analysis_id, analysis)


@router.get("/{analysis_id}")
def get_dashboard(analysis_id: str, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)

    return {
        "analysis_id": analysis_id,
        "dashboard": {
            "summary": analysis.get("eda", {}).get("summary"),
            "charts": analysis.get("charts", []),
            "insights": analysis.get("insights"),
        },
    }
