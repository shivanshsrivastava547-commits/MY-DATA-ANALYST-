from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from app.agents.eda_agent import run_eda
from app.core.job_manager_file import get_job_data, create_analysis, get_analysis
from app.core.security import get_current_user, TokenData
from app.core.config import settings
from anthropic import Anthropic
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


class ChatMessage(BaseModel):
    role: str
    content: str

class ChatRequest(BaseModel):
    message: str
    history: list[ChatMessage] = []


def _build_chat_context(analysis: dict) -> str:
    parts = []
    eda = analysis.get("eda", {})

    if eda.get("columns"):
        col_lines = []
        for col in eda["columns"]:
            dtype = eda.get("dtypes", {}).get(col, "?")
            missing = eda.get("missing_values", {}).get(col, 0)
            stats = eda.get("numeric_stats", {}).get(col)
            line = f"  {col} ({dtype}): {missing} missing"
            if stats:
                line += f", mean={stats['mean']}, median={stats['median']}, std={stats['std']}, min={stats['min']}, max={stats['max']}"
            cat = eda.get("categorical_stats", {}).get(col)
            if cat:
                line += f", top='{cat.get('top_value')}' ({cat.get('top_value_count')}x), {cat.get('unique_count')} unique"
            col_lines.append(line)
        parts.append(f"Dataset: {eda.get('row_count', '?')} rows, {eda.get('column_count', '?')} columns\n" + "\n".join(col_lines))

    prep = eda.get("preprocessing", {})
    if prep:
        steps_desc = []
        for s in prep.get("cleaning_steps", []):
            steps_desc.append(f"  - {s.get('action')} on {s.get('column', 'dataset')}: {s.get('reason', '')} ({s.get('affected', '')})")
        if steps_desc:
            parts.append("Cleaning applied:\n" + "\n".join(steps_desc))

    outliers = eda.get("outlier_analysis", {})
    if outliers:
        o_lines = []
        for col, info in outliers.items():
            o_lines.append(f"  {col}: {info.get('total', 0)} outliers ({info.get('percentage', 0)}%), assessment: {info.get('assessment', 'N/A')}")
        parts.append("Outliers:\n" + "\n".join(o_lines))

    if analysis.get("first_look"):
        parts.append(f"First Look:\n{analysis['first_look']}")

    if analysis.get("insights"):
        ins = analysis["insights"]
        text = ins if isinstance(ins, str) else ins.get("insights", "")
        if isinstance(text, list):
            text = "\n".join(text)
        if text:
            parts.append(f"AI Insights:\n{text[:800]}")

    return "\n\n".join(parts)


@router.post("/{analysis_id}/chat")
async def chat_with_analysis(analysis_id: str, request: ChatRequest, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")

    if analysis.get("user_id") != f"auth_{token_data.user_id}":
        raise HTTPException(status_code=403, detail="Access denied")

    if not settings.ANTHROPIC_API_KEY:
        raise HTTPException(status_code=503, detail="AI service not configured")

    context = _build_chat_context(analysis)

    system_prompt = f"""You are a data analyst assistant. The user has uploaded a dataset and completed an analysis. Below is everything you know about the data and what was found.

{context}

Rules:
- Answer based on the analysis data above. Be specific — reference actual column names, values, and numbers.
- If the user asks something you can't answer from the available data, say so clearly.
- Keep answers concise but informative. Use numbers when available.
- You can suggest follow-up questions or investigations the user might want to pursue."""

    messages = [{"role": m.role, "content": m.content} for m in request.history]
    messages.append({"role": "user", "content": request.message})

    client = Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    resp = client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=1000,
        system=system_prompt,
        messages=messages,
    )

    return {"reply": resp.content[0].text}
