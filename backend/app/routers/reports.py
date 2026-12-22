"""Report builder API: structured report JSON, Markdown, charts and PDF export.

All endpoints are read-only and deterministic: DQ and metric reports are
reused from the job cache (lazily computed and persisted for legacy jobs) and
never re-run by the client. The structured JSON served by GET /jobs/{job_id}
keeps the gradeable `metrics`/`dq` top-level keys, so the report document is
exactly what the eval harness can score.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.core import metric_engine
from app.core.dq_engine import build_dq_report
from app.core.job_manager_file import get_job, save_job_dq, save_job_metrics
from app.core.security import TokenData, ensure_record_access, get_current_user
from app.core.report_builder import (
    build_report,
    chart_svg,
    iter_charts,
    render_markdown,
    structured_from_job,
)
from app.core.report_pdf import render_pdf

router = APIRouter()


def _require_job(job_id: str, token_data: TokenData) -> dict:
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    ensure_record_access(job, token_data)
    return job


def _report_for_job(job_id: str, job: dict, ruleset: str) -> dict:
    dq_report = job.get("dq")
    if not isinstance(dq_report, dict):
        dq_report = build_dq_report(job["data"])
        save_job_dq(job_id, dq_report)

    cached = job.get("metrics")
    if not isinstance(cached, dict) or not _is_cached(cached, ruleset):
        try:
            cached = metric_engine.compute_metrics(
                metric_engine.load_job_tables(job["data"]), ruleset
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        save_job_metrics(job_id, cached)

    structured = structured_from_job(job["data"], cached, dq_report)
    return build_report(structured)


def _is_cached(report: dict, ruleset: str) -> bool:
    rules_file = report.get("rules_file")
    return report.get("ruleset") == ruleset or (
        isinstance(rules_file, str) and rules_file.rsplit(".", 1)[0] == ruleset
    )


@router.get("/jobs/{job_id}")
def get_job_report(
    job_id: str,
    ruleset: str = Query(default=metric_engine.DEFAULT_RULESET),
    token_data: TokenData = Depends(get_current_user),
):
    """Return the structured analyst report JSON (gradeable by the eval harness)."""
    job = _require_job(job_id, token_data)
    return _report_for_job(job_id, job, ruleset)


@router.get("/jobs/{job_id}/markdown")
def get_job_report_markdown(
    job_id: str,
    ruleset: str = Query(default=metric_engine.DEFAULT_RULESET),
    token_data: TokenData = Depends(get_current_user),
):
    """Render the report as Markdown with chart links served by this API."""
    job = _require_job(job_id, token_data)
    report = _report_for_job(job_id, job, ruleset)
    chart_paths = {
        chart.get("id"): f"/reports/jobs/{job_id}/charts/{chart.get('id')}"
        for chart in iter_charts(report)
    }
    return Response(
        content=render_markdown(report, chart_paths),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="report_{job_id}.md"'},
    )


@router.get("/jobs/{job_id}/pdf")
def get_job_report_pdf(
    job_id: str,
    ruleset: str = Query(default=metric_engine.DEFAULT_RULESET),
    token_data: TokenData = Depends(get_current_user),
):
    """Export the report as a dependency-free PDF (vector charts, no raster)."""
    job = _require_job(job_id, token_data)
    report = _report_for_job(job_id, job, ruleset)
    return Response(
        content=render_pdf(report),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="report_{job_id}.pdf"'},
    )


@router.get("/jobs/{job_id}/charts/{chart_id}")
def get_report_chart(
    job_id: str,
    chart_id: str,
    token_data: TokenData = Depends(get_current_user),
):
    """Serve a single report chart as SVG (used by the Markdown export)."""
    job = _require_job(job_id, token_data)
    report = _report_for_job(job_id, job, metric_engine.DEFAULT_RULESET)
    chart = next(
        (item for item in iter_charts(report) if item.get("id") == chart_id),
        None,
    )
    if chart is None:
        raise HTTPException(status_code=404, detail="Chart not found")
    return Response(
        content=chart_svg(chart),
        media_type="image/svg+xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )