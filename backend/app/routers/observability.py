"""Observability summary API and small HTML dashboard."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.core.observability import get_observability_summary, render_dashboard_html

router = APIRouter()


@router.get("/summary")
def get_summary():
    """Return per-stage latency/error rates and LLM token/cost summaries."""
    return get_observability_summary()


@router.get("/dashboard", response_class=HTMLResponse)
def get_dashboard():
    """Render a dependency-free HTML overview of pipeline and LLM metrics."""
    return HTMLResponse(render_dashboard_html())