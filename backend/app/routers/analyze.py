from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from app.agents.eda_agent import run_eda
from app.core.job_manager_file import (
    get_job,
    get_job_data,
    create_analysis,
    get_analysis,
    save_analysis_trace,
)
from app.core.security import (
    TokenData,
    current_user_key,
    ensure_record_access,
    get_current_user,
)
from app.core.config import settings
from app.core.llm import (
    get_llm_client,
    get_llm_model,
    is_llm_configured,
    llm_error_metadata,
    llm_trace_extra,
)
from app.core import flow as flow_trace
from app.core.dq_engine import load_job_tables
from app.core.sandbox_runner import run_code
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, trace_stage, traced
from typing import Any
from time import perf_counter
import uuid
import re

router = APIRouter()

class AnalyzeRequest(BaseModel):
    job_id: str
    columns: list[str] | None = None
    user_id: str | None = None

class ApproveCleaningRequest(BaseModel):
    steps: list[dict[str, Any]]

@traced(name="api.analyze", run_type="chain")
async def _analyze_traced(job_id: str, analysis_id: str):
    add_trace_tags("api", "analysis")
    add_trace_metadata(job_id=job_id, analysis_id=analysis_id)
    return run_eda(analysis_id)


@router.post("")
async def analyze_data(request: AnalyzeRequest, token_data: TokenData = Depends(get_current_user)):
    job_data = get_job_data(request.job_id)
    if not job_data:
        raise HTTPException(status_code=404, detail="Job not found")
    job_record = get_job(request.job_id)
    ensure_record_access(job_record, token_data)

    analysis_id = str(uuid.uuid4())
    flow = flow_trace.for_job(request.job_id, filename=(job_data or {}).get("filename"))
    owner = current_user_key(token_data)
    flow = flow_trace.add_metadata(flow, analysis_id=analysis_id, user_id=owner)
    create_analysis(analysis_id, request.job_id, owner, trace=flow)

    started = perf_counter()
    with flow_trace.bind(flow):
        try:
            result = await _analyze_traced(job_id=request.job_id, analysis_id=analysis_id)
        except Exception as exc:
            flow_trace.note_stage_duration(flow, "analyze", elapsed_ms(started))
            flow_trace.finalize(
                flow,
                outputs={
                    "analysis_id": analysis_id,
                    "status": "failed",
                    "error": str(exc),
                },
                metadata={"analysis_id": analysis_id, "stage": "eda_failed", "last_error": str(exc)},
                error=str(exc),
            )
            if flow:
                save_analysis_trace(analysis_id, flow)
            raise
    flow_trace.note_stage_duration(flow, "analyze", elapsed_ms(started))

    if isinstance(result, dict) and result.get("status") == "cleaning_review":
        proposal = result.get("proposal", [])
        flow_trace.note(flow, stage="cleaning_review", proposed_steps=len(proposal))
        if flow:
            save_analysis_trace(analysis_id, flow)
        return {
            "analysis_id": analysis_id,
            "status": "cleaning_review",
            "message": "Review the proposed cleaning steps before continuing",
            "cleaning_proposal": proposal,
        }

    analysis = get_analysis(analysis_id)
    preprocessing = analysis.get("eda", {}).get("preprocessing", {})
    flow_trace.note(flow, stage="eda_completed", cleaned_rows=preprocessing.get("cleaned_rows"))
    if flow:
        save_analysis_trace(analysis_id, flow)
    return {
        "analysis_id": analysis_id,
        "status": "completed",
        "message": "EDA completed",
        "preprocessing": preprocessing,
    }


@traced(name="api.approve_cleaning", run_type="chain")
async def _approve_cleaning_traced(analysis_id: str, steps: list[dict[str, Any]]):
    add_trace_tags("api", "cleaning")
    add_trace_metadata(
        analysis_id=analysis_id,
        job_id=(get_analysis(analysis_id) or {}).get("job_id"),
        approved_step_count=len(steps),
        approved_actions=[s.get("action") for s in steps],
    )
    return run_eda(analysis_id, approved_steps=steps)


@router.post("/{analysis_id}/approve-cleaning")
async def approve_cleaning(
    analysis_id: str,
    request: ApproveCleaningRequest,
    token_data: TokenData = Depends(get_current_user),
):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    ensure_record_access(analysis, token_data)

    flow = flow_trace.for_analysis(analysis_id, analysis)
    started = perf_counter()
    with flow_trace.bind(flow):
        try:
            result = await _approve_cleaning_traced(analysis_id=analysis_id, steps=request.steps)
        except Exception as exc:
            flow_trace.note_stage_duration(flow, "approve", elapsed_ms(started))
            flow_trace.finalize(
                flow,
                outputs={
                    "analysis_id": analysis_id,
                    "status": "failed",
                    "error": str(exc),
                },
                metadata={"analysis_id": analysis_id, "stage": "cleaning_failed", "last_error": str(exc)},
                error=str(exc),
            )
            if flow:
                save_analysis_trace(analysis_id, flow)
            raise
    flow_trace.note_stage_duration(flow, "approve", elapsed_ms(started))

    if isinstance(result, dict) and result.get("status") == "cleaning_review":
        proposal = result.get("proposal", [])
        flow_trace.note(flow, stage="cleaning_review", proposed_steps=len(proposal))
        if flow:
            save_analysis_trace(analysis_id, flow)
        return {
            "analysis_id": analysis_id,
            "status": "cleaning_review",
            "message": "Review the next proposed cleaning steps before continuing",
            "cleaning_proposal": proposal,
        }

    analysis = get_analysis(analysis_id)
    preprocessing = analysis.get("eda", {}).get("preprocessing", {})
    flow_trace.note(flow, stage="eda_completed", cleaned_rows=preprocessing.get("cleaned_rows"))
    if flow:
        save_analysis_trace(analysis_id, flow)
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

    ensure_record_access(analysis, token_data)

    return {
        "analysis_id": analysis_id,
        "job_id": analysis.get("job_id"),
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


def _load_analysis_tables(analysis: dict):
    job_id = analysis.get("job_id")
    if not job_id:
        return {}, None
    job_data = get_job_data(job_id)
    if not job_data:
        return {}, None
    tables = load_job_tables(job_data)
    if not tables:
        return {}, None
    primary = job_data.get("primary_table")
    if primary not in tables:
        primary = None
        registry = job_data.get("tables")
        if isinstance(registry, dict):
            for name, meta in registry.items():
                if isinstance(meta, dict) and meta.get("primary") and name in tables:
                    primary = name
                    break
    if primary not in tables:
        primary = next(iter(tables))
    return tables, primary


def _load_analysis_df(analysis: dict):
    tables, primary = _load_analysis_tables(analysis)
    return tables.get(primary) if tables else None


def _trace_code_output(output: dict) -> dict:
    meta = output.get("meta") or {}
    return {
        "type": output.get("type"),
        "rows": len(output["rows"]) if output.get("rows") is not None else None,
        "columns": output.get("columns"),
        "runner": meta.get("runner"),
        "duration_ms": meta.get("duration_ms"),
    }


@traced(
    name="chat.execute_code",
    run_type="tool",
    process_inputs=lambda inputs: {"code": inputs.get("code")},
    process_outputs=_trace_code_output,
)
def _execute_code(
    code: str,
    tables: Any,
    primary: str | None = None,
    timeout_s: float | None = None,
    memory_mb: int | None = None,
) -> dict:
    try:
        return run_code(
            code,
            tables,
            primary=primary,
            timeout_s=settings.SANDBOX_TIMEOUT_SECONDS if timeout_s is None else timeout_s,
            memory_mb=settings.SANDBOX_MEMORY_MB if memory_mb is None else memory_mb,
        )
    except Exception as exc:
        return {"type": "error", "value": f"Sandbox error: {exc}"}


def _extract_code_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, re.DOTALL)


def _trace_chat_inputs(inputs: dict) -> dict:
    request = inputs.get("request")
    history = getattr(request, "history", None) or []
    return {
        "analysis_id": inputs.get("analysis_id"),
        "message": getattr(request, "message", None),
        "history_turns": len(history),
    }


def _trace_chat_outputs(output: dict) -> dict:
    return {
        "reply_chars": len(output.get("reply", "") or ""),
        "code_blocks": len(_extract_code_blocks(output.get("reply", "") or "")),
        "code_results": len(output.get("code_results", []) or []),
    }


@traced(
    name="api.chat",
    run_type="chain",
    process_inputs=_trace_chat_inputs,
    process_outputs=_trace_chat_outputs,
)
async def _chat_traced(analysis_id: str, request: ChatRequest, analysis: dict):
    add_trace_tags("api", "chat")
    add_trace_metadata(analysis_id=analysis_id, job_id=analysis.get("job_id"), history_turns=len(request.history))

    with trace_stage("chat.build_context"):
        context = _build_chat_context(analysis)
        eda = analysis.get("eda", {}) or {}
        add_trace_metadata(
            schema_cols=len(eda.get("columns", []) or []),
            context_chars=len(context),
            history_turns=len(request.history),
        )

    system_prompt = f"""You are a data analyst assistant. The user has uploaded a dataset and completed an analysis. You have access to the cleaned DataFrame as `df`.

{context}

Rules:
- Answer based on the analysis data above. Be specific — reference actual column names, values, and numbers.
- When the user asks a question that needs computation (groupby, filter, aggregation, comparison), write pandas code in a ```python block.
- In your code, `df` is the primary cleaned DataFrame (read-only — use `df.copy()` before modifying it). For multi-table datasets, `tables` is a read-only dict mapping table name to DataFrame. Use `pd` and `np` as needed.
- Only pandas, numpy and selected safe standard modules (math, statistics, datetime, re, json, collections, itertools, functools, decimal, fractions, random, string, csv, io) can be imported. There is no network, filesystem, or subprocess access.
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
    prompt_chars = len(system_prompt) + sum(len(m["content"]) for m in messages)
    add_trace_metadata(
        prompt_chars=prompt_chars,
        system_prompt_chars=len(system_prompt),
        context_chars=len(context),
        model=get_llm_model(),
    )

    try:
        client = get_llm_client()
        resp = client.messages.create(
            model=get_llm_model(),
            max_tokens=1500,
            system=system_prompt,
            messages=messages,
            langsmith_extra=llm_trace_extra(
                "chat reply",
                prompt_chars=prompt_chars,
                history_turns=len(request.history),
            ),
        )
    except Exception as e:
        add_trace_metadata(**llm_error_metadata("chat reply", e))
        error_text = str(e).lower()
        if "429" in error_text or "resource_exhausted" in error_text or "quota" in error_text or "rate limit" in error_text:
            raise HTTPException(
                status_code=429,
                detail="AI provider rate limit reached. Please wait a moment and try again.",
            )
        print(f"Chat LLM call failed: {e}")
        raise HTTPException(status_code=502, detail="AI provider request failed. Please try again.")

    reply_text = resp.content[0].text
    code_blocks = _extract_code_blocks(reply_text)
    code_results = []

    if code_blocks:
        tables, primary = _load_analysis_tables(analysis)
        if tables:
            for code in code_blocks:
                code_results.append(_execute_code(code, tables, primary=primary))

    add_trace_metadata(
        code_blocks=len(code_blocks),
        code_results=len(code_results),
        code_errors=sum(1 for item in code_results if item.get("type") == "error"),
    )
    return {"reply": reply_text, "code_results": code_results}


@router.post("/{analysis_id}/chat")
async def chat_with_analysis(analysis_id: str, request: ChatRequest, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")

    ensure_record_access(analysis, token_data)

    if not is_llm_configured():
        raise HTTPException(status_code=503, detail="AI service not configured")

    # Chat messages are child spans of the flow root; the root is finalised
    # when insights finish (or on a fatal error), so don't update it here.
    flow = flow_trace.for_analysis(analysis_id, analysis)
    with flow_trace.bind(flow):
        response = await _chat_traced(analysis_id=analysis_id, request=request, analysis=analysis)
    return response
