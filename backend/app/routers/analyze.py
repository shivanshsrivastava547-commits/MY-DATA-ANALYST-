from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from app.agents.eda_agent import run_eda
from app.core.job_manager_file import get_job_data, create_analysis, get_analysis
from app.core.security import get_current_user, TokenData
from typing import Any
import uuid

router = APIRouter()

class AnalyzeRequest(BaseModel):
    job_id: str
    columns: list[str] | None = None
    user_id: str | None = None

class ApproveCleaningRequest(BaseModel):
    steps: list[dict[str, Any]]

@router.post("")
async def analyze_data(request: AnalyzeRequest):
    job_data = get_job_data(request.job_id)
    if not job_data:
        raise HTTPException(status_code=404, detail="Job not found")

    analysis_id = str(uuid.uuid4())
    create_analysis(analysis_id, request.job_id, request.user_id)

    result = run_eda(analysis_id)

    if isinstance(result, dict) and result.get("status") == "cleaning_review":
        return {
            "analysis_id": analysis_id,
            "status": "cleaning_review",
            "message": "Review the proposed cleaning steps before continuing",
            "cleaning_proposal": result.get("proposal", []),
        }

    analysis = get_analysis(analysis_id)
    preprocessing = analysis.get("eda", {}).get("preprocessing", {})
    return {
        "analysis_id": analysis_id,
        "status": "completed",
        "message": "EDA completed",
        "preprocessing": preprocessing,
    }


@router.post("/{analysis_id}/approve-cleaning")
async def approve_cleaning(analysis_id: str, request: ApproveCleaningRequest):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")

    run_eda(analysis_id, approved_steps=request.steps)

    analysis = get_analysis(analysis_id)
    preprocessing = analysis.get("eda", {}).get("preprocessing", {})
    return {
        "analysis_id": analysis_id,
        "status": "completed",
        "message": "Cleaning applied, EDA completed",
        "preprocessing": preprocessing,
    }


@router.get("/{analysis_id}")
def get_analysis_results(analysis_id: str, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")

    if analysis.get("user_id") != f"auth_{token_data.user_id}":
        raise HTTPException(status_code=403, detail="Access denied")

    return {
        "analysis_id": analysis_id,
        "eda": analysis.get("eda"),
        "charts": analysis.get("charts", []),
        "insights": analysis.get("insights"),
        "first_look": analysis.get("first_look"),
        "cleaning_proposal": analysis.get("cleaning_proposal"),
    }
