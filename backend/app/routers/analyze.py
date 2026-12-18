from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from app.agents.eda_agent import run_eda
from app.core.job_manager_file import get_job_data, create_analysis, get_analysis
from app.core.security import get_current_user, TokenData
from app.core.config import settings
from anthropic import Anthropic
from typing import Any
import uuid
import re
import pandas as pd
import numpy as np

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


def _load_analysis_df(analysis: dict):
    job_id = analysis.get("job_id")
    if not job_id:
        return None
    job = get_job_data(job_id)
    if not job or "data" not in job:
        return None
    if isinstance(job["data"], dict):
        return pd.DataFrame.from_dict(job["data"])
    return pd.DataFrame(job["data"])


def _execute_code(code: str, df: pd.DataFrame) -> dict:
    allowed_builtins = {
        "len": len, "range": range, "int": int, "float": float,
        "str": str, "list": list, "dict": dict, "tuple": tuple,
        "sorted": sorted, "round": round, "abs": abs, "sum": sum,
        "min": min, "max": max, "enumerate": enumerate, "zip": zip,
        "True": True, "False": False, "None": None, "print": lambda *a: None,
    }
    namespace = {"pd": pd, "np": np, "df": df.copy(), "__builtins__": allowed_builtins}
    try:
        exec(code, namespace)
    except Exception as e:
        return {"type": "error", "value": str(e)}

    result = namespace.get("result")
    if result is None:
        return {"type": "none", "value": "Code ran but no `result` variable was set."}
    if isinstance(result, pd.DataFrame):
        if len(result) > 50:
            result = result.head(50)
        return {"type": "table", "columns": list(result.columns), "rows": result.values.tolist()}
    if isinstance(result, pd.Series):
        result = result.head(50)
        return {"type": "table", "columns": [result.name or "value"], "rows": [[v] for v in result.tolist()]}
    if isinstance(result, (int, float, np.integer, np.floating)):
        return {"type": "number", "value": float(result)}
    return {"type": "text", "value": str(result)[:2000]}


def _extract_code_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, re.DOTALL)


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

    system_prompt = f"""You are a data analyst assistant. The user has uploaded a dataset and completed an analysis. You have access to the cleaned DataFrame as `df`.

{context}

Rules:
- Answer based on the analysis data above. Be specific — reference actual column names, values, and numbers.
- When the user asks a question that needs computation (groupby, filter, aggregation, comparison), write pandas code in a ```python block.
- In your code, `df` is the cleaned DataFrame. Use `pd` and `np` as needed.
- Always store your final answer in a variable called `result` — this is what gets returned to the user.
- `result` can be: a number, a string, a DataFrame, or a Series.
- Keep DataFrames small (top 20-30 rows). Use .head(), .nlargest(), .nsmallest().
- If you can answer from the stats above without code, just answer directly — don't write unnecessary code.
- Keep answers concise. Explain what the code found in plain language after the code block.

Ambiguity handling:
- If a question is ambiguous (e.g. "top performing product" but multiple metrics exist), do NOT guess. Ask a clarifying question.
- Provide exactly 4 options using this format:
  [1] Option text here
  [2] Option text here
  [3] Option text here
  [4] Option text here
- Base options on the actual columns and data available — don't invent options that the data can't support.
- After the user picks, if more clarity is needed, ask another question with 4 options. Maximum 5 clarification rounds before you must attempt an answer.
- If the question is clear and unambiguous, skip clarification and answer directly with code or explanation."""

    messages = [{"role": m.role, "content": m.content} for m in request.history]
    messages.append({"role": "user", "content": request.message})

    client = Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    resp = client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=1500,
        system=system_prompt,
        messages=messages,
    )

    reply_text = resp.content[0].text
    code_blocks = _extract_code_blocks(reply_text)
    code_results = []

    if code_blocks:
        df = _load_analysis_df(analysis)
        if df is not None:
            for code in code_blocks:
                code_results.append(_execute_code(code, df))

    return {"reply": reply_text, "code_results": code_results}
