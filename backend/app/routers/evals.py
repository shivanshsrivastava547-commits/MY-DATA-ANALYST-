"""Eval results API for the frontend score dashboard."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core import eval_results
from app.core.security import TokenData, get_current_user

router = APIRouter()


@router.get("/runs")
def list_eval_runs(
    limit: int = Query(default=20, ge=1, le=100),
    token_data: TokenData = Depends(get_current_user),
):
    """List stored evaluation runs with overall and per-section scores."""
    return {"results_dir": str(eval_results.RESULTS_DIR), "runs": eval_results.list_eval_results(limit)}


@router.get("/runs/{run_id}")
def get_eval_run(run_id: str, token_data: TokenData = Depends(get_current_user)):
    """Return the full stored result for one eval run."""
    try:
        return eval_results.get_eval_result(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc