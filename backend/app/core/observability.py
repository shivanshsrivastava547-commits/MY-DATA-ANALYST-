"""Lightweight observability summary over pipeline stages and LLM calls.

Pipeline stages record latency/status/cache hits in memory; LLM calls already
record per-stage latency, tokens, estimated cost, errors, fallbacks and cache
hits in ``app.core.llm_reliability``. This module combines both into one small
JSON summary and a dependency-free HTML dashboard.
"""

from __future__ import annotations

import html
import threading
from datetime import datetime, timezone
from typing import Any

from app.core.llm_reliability import get_llm_stats

_LOCK = threading.RLock()
_MAX_RECENT_RUNS = 20
_MAX_RECENT_EVENTS = 50
_STATE: dict[str, Any] = {}


def _blank_stage() -> dict[str, Any]:
    return {
        "runs": 0,
        "completed": 0,
        "failed": 0,
        "blocked": 0,
        "cache_hits": 0,
        "total_ms": 0.0,
        "max_ms": 0.0,
        "last_ms": 0.0,
        "last_status": None,
    }


def _ensure_state() -> dict[str, Any]:
    if not _STATE:
        _STATE.update({"stages": {}, "pipeline_runs": [], "recent_events": []})
    return _STATE


def reset_observability() -> None:
    """Clear in-memory stage observability (used by tests)."""
    with _LOCK:
        _STATE.clear()
        _ensure_state()


def record_stage(
    stage: str,
    duration_ms: float,
    status: str,
    *,
    job_id: str | None = None,
    cached: bool = False,
    error: str | None = None,
) -> None:
    """Record one pipeline stage execution (or cache hit / blocked skip)."""
    with _LOCK:
        state = _ensure_state()
        stats = state["stages"].setdefault(stage, _blank_stage())
        if cached:
            stats["cache_hits"] += 1
            return
        duration = round(float(duration_ms or 0.0), 1)
        stats["runs"] += 1
        if status == "completed":
            stats["completed"] += 1
        elif status == "failed":
            stats["failed"] += 1
        elif status == "blocked":
            stats["blocked"] += 1
        stats["total_ms"] = round(stats["total_ms"] + duration, 1)
        stats["max_ms"] = max(stats["max_ms"], duration)
        stats["last_ms"] = duration
        stats["last_status"] = status
        state["recent_events"].append({
            "at": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            "job_id": job_id,
            "status": status,
            "duration_ms": duration,
            "error": (str(error)[:200] if error else None),
        })
        state["recent_events"] = state["recent_events"][-_MAX_RECENT_EVENTS:]


def record_pipeline_run(
    job_id: str,
    status: str,
    duration_ms: float,
    *,
    stages_completed: int = 0,
    stages_cached: int = 0,
    model_version: str | None = None,
) -> None:
    """Record a completed/failed pipeline invocation for recent-runs display."""
    with _LOCK:
        state = _ensure_state()
        state["pipeline_runs"].append({
            "job_id": job_id,
            "status": status,
            "duration_ms": round(float(duration_ms or 0.0), 1),
            "stages_completed": int(stages_completed),
            "stages_cached": int(stages_cached),
            "model_version": model_version,
            "at": datetime.now(timezone.utc).isoformat(),
        })
        state["pipeline_runs"] = state["pipeline_runs"][-_MAX_RECENT_RUNS:]


def get_observability_summary() -> dict[str, Any]:
    """Aggregate pipeline stage latency/error rates and LLM tokens/cost/errors."""
    with _LOCK:
        state = _ensure_state()
        stage_summary: dict[str, Any] = {}
        for name, stats in state["stages"].items():
            runs = stats["runs"]
            stage_summary[name] = {
                **stats,
                "avg_ms": round(stats["total_ms"] / runs, 1) if runs else 0.0,
                "error_rate": round(stats["failed"] / runs, 4) if runs else 0.0,
            }
        recent_runs = list(state["pipeline_runs"])
        recent_events = list(state["recent_events"])

    llm = get_llm_stats()
    try:
        from app.core.pipeline import STAGE_ORDER
        stage_order = list(STAGE_ORDER)
    except Exception:
        stage_order = sorted(stage_summary)
    total_stage_runs = sum(item["runs"] for item in stage_summary.values())
    total_stage_errors = sum(item["failed"] for item in stage_summary.values())
    total_stage_ms = round(sum(item["total_ms"] for item in stage_summary.values()), 1)
    completed_runs = sum(1 for run in recent_runs if run["status"] == "completed")
    failed_runs = sum(1 for run in recent_runs if run["status"] == "failed")
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stages": stage_summary,
        "stage_order": stage_order,
        "pipeline_runs": {
            "total": len(recent_runs),
            "completed": completed_runs,
            "failed": failed_runs,
            "recent": recent_runs,
        },
        "llm": llm,
        "recent_events": recent_events,
        "totals": {
            "stage_runs": total_stage_runs,
            "stage_errors": total_stage_errors,
            "stage_error_rate": round(total_stage_errors / total_stage_runs, 4) if total_stage_runs else 0.0,
            "stage_total_ms": total_stage_ms,
            "llm_requests": llm["requests"],
            "llm_provider_calls": llm["provider_calls"],
            "llm_errors": llm["errors"],
            "llm_error_rate": llm["error_rate"],
            "llm_total_tokens": llm["total_tokens"],
            "llm_cost_usd": llm["cost_usd"],
        },
    }


def render_dashboard_html(summary: dict[str, Any] | None = None) -> str:
    """Render a small dependency-free HTML observability dashboard."""
    data = summary or get_observability_summary()
    esc = html.escape
    stage_rows = "".join(
        "<tr>"
        f"<td>{esc(str(name))}</td>"
        f"<td>{stats['runs']}</td>"
        f"<td>{stats['completed']}</td>"
        f"<td>{stats['failed']}</td>"
        f"<td>{stats['blocked']}</td>"
        f"<td>{stats['cache_hits']}</td>"
        f"<td>{stats['avg_ms']}</td>"
        f"<td>{stats['max_ms']}</td>"
        f"<td>{stats['error_rate']:.2%}</td>"
        "</tr>"
        for name, stats in data["stages"].items()
    ) or '<tr><td colspan="9">No pipeline stages recorded yet.</td></tr>'
    llm = data["llm"]
    llm_stage_rows = "".join(
        "<tr>"
        f"<td>{esc(str(name))}</td>"
        f"<td>{stats['requests']}</td>"
        f"<td>{stats['provider_calls']}</td>"
        f"<td>{stats['errors']}</td>"
        f"<td>{stats['cache_hits']}</td>"
        f"<td>{stats['input_tokens']}</td>"
        f"<td>{stats['output_tokens']}</td>"
        f"<td>${stats['cost_usd']:.6f}</td>"
        f"<td>{stats['avg_latency_ms']} ms</td>"
        f"<td>{stats['error_rate']:.2%}</td>"
        "</tr>"
        for name, stats in llm.get("by_stage", {}).items()
    ) or '<tr><td colspan="10">No LLM calls recorded yet.</td></tr>'
    run_rows = "".join(
        "<tr>"
        f"<td>{esc(str(run.get('job_id')))}</td>"
        f"<td>{esc(str(run.get('status')))}</td>"
        f"<td>{run.get('duration_ms')} ms</td>"
        f"<td>{run.get('stages_completed')}</td>"
        f"<td>{run.get('stages_cached')}</td>"
        f"<td>{esc(str(run.get('model_version') or ''))}</td>"
        "</tr>"
        for run in data["pipeline_runs"]["recent"]
    ) or '<tr><td colspan="6">No pipeline runs recorded yet.</td></tr>'
    totals = data["totals"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Pipeline Observability</title>
<style>
body {{ font-family: Arial, sans-serif; margin: 24px; color: #1f2937; background: #f8fafc; }}
h1 {{ font-size: 22px; }} h2 {{ font-size: 16px; margin-top: 28px; }}
table {{ border-collapse: collapse; width: 100%; background: white; margin-top: 8px; }}
th, td {{ border: 1px solid #e2e8f0; padding: 6px 9px; text-align: left; font-size: 13px; }}
th {{ background: #eef2ff; }} .muted {{ color: #64748b; font-size: 12px; }}
.cards {{ display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; }}
.card {{ background: white; border: 1px solid #e2e8f0; border-radius: 6px; padding: 10px 14px; min-width: 150px; }}
.card b {{ display: block; font-size: 18px; }}
</style></head><body>
<h1>Pipeline Observability</h1>
<p class="muted">Generated {esc(str(data.get('generated_at')))}</p>
<div class="cards">
<div class="card"><b>{totals['stage_runs']}</b>stage runs</div>
<div class="card"><b>{totals['stage_error_rate']:.2%}</b>stage error rate</div>
<div class="card"><b>{llm['requests']}</b>LLM requests</div>
<div class="card"><b>{llm['total_tokens']:,}</b>LLM tokens</div>
<div class="card"><b>${llm['cost_usd']:.4f}</b>estimated LLM cost</div>
<div class="card"><b>{llm['error_rate']:.2%}</b>LLM error rate</div>
<div class="card"><b>{llm['cache_hit_rate']:.2%}</b>LLM cache hit rate</div>
<div class="card"><b>{llm['fallbacks']}</b>LLM fallbacks</div>
</div>
<h2>Pipeline stages</h2>
<table><thead><tr><th>Stage</th><th>Runs</th><th>Completed</th><th>Failed</th><th>Blocked</th>
<th>Cache hits</th><th>Avg ms</th><th>Max ms</th><th>Error rate</th></tr></thead>
<tbody>{stage_rows}</tbody></table>
<h2>LLM by stage</h2>
<table><thead><tr><th>Stage</th><th>Requests</th><th>Provider calls</th><th>Errors</th><th>Cache hits</th>
<th>Input tokens</th><th>Output tokens</th><th>Cost (USD)</th><th>Avg latency</th><th>Error rate</th></tr></thead>
<tbody>{llm_stage_rows}</tbody></table>
<h2>Recent pipeline runs</h2>
<table><thead><tr><th>Job</th><th>Status</th><th>Duration</th><th>Completed stages</th>
<th>Cached stages</th><th>Model version</th></tr></thead>
<tbody>{run_rows}</tbody></table>
</body></html>"""