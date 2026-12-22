"""LLM explanation layer for deterministic DQ findings.

The LLM receives code-counted findings and must explain them without changing
any number. This module never detects or recounts issues.
"""

from __future__ import annotations

import json
from typing import Any

from app.core.llm import get_llm_client, get_llm_model, llm_trace_extra
from app.core.llm_reliability import DqExplanation

MAX_PROMPT_ISSUES = 70


def build_dq_prompt(report: dict[str, Any]) -> str:
    issues = []
    for issue in (report.get("issues") or [])[:MAX_PROMPT_ISSUES]:
        item = {
            key: issue.get(key)
            for key in ("issue", "severity", "table", "column", "count", "pct_of_rows")
        }
        details = issue.get("details") or {}
        if details:
            item["details"] = {key: details[key] for key in list(details)[:4]}
        samples = issue.get("samples") or []
        if samples:
            item["samples"] = samples[:3]
        issues.append(item)

    payload = {
        "summary": report.get("summary"),
        "tables": report.get("tables"),
        "issues": issues,
    }
    return (
        "You are a data quality analyst. A deterministic checker has already counted "
        "every finding below. Do not recount, alter, or invent any number; treat every "
        "count as final. Explain the findings for a business user and suggest fixes.\n\n"
        f"Deterministic DQ report:\n{json.dumps(payload, default=str)}\n\n"
        "Return ONLY a JSON object with these keys:\n"
        '- "summary": 2-4 plain-language sentences using the exact counts above\n'
        '- "table_notes": object mapping each table name to one sentence about its main issue\n'
        '- "priority_fixes": ordered array of at most 5 short actionable recommendations\n'
        '- "caveats": array of short strings for assumptions or expected-but-valid blanks\n'
        "No markdown fences, no extra text."
    )


def _parse_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw.strip("`")
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3].strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


def explain_dq_report(report: dict[str, Any]) -> dict[str, Any]:
    """Ask the configured LLM to explain a deterministic DQ report."""
    prompt = build_dq_prompt(report)
    client = get_llm_client()
    response = client.messages.create(
        model=get_llm_model(),
        max_tokens=1200,
        messages=[{"role": "user", "content": prompt}],
        langsmith_extra=llm_trace_extra("dq explanation", prompt_chars=len(prompt)),
        response_schema=DqExplanation,
    )
    text = response.content[0].text
    explanation = _parse_json_object(text)
    fallback = explanation is None
    if fallback:
        explanation = {"summary": text.strip()}
    return {
        "explanation": explanation,
        "model": get_llm_model(),
        "prompt_chars": len(prompt),
        "fallback": fallback,
    }
