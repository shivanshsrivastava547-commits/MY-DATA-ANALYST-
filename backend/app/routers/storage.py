"""Storage stats and retention cleanup API."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core import storage
from app.core.security import TokenData, get_current_user

router = APIRouter()


class CleanupRequest(BaseModel):
    retention_days: int | None = None
    dry_run: bool = False


@router.get("/stats")
def get_storage_stats(token_data: TokenData = Depends(get_current_user)):
    """Return storage backend type and jobs_data footprint."""
    return storage.storage_stats()


@router.post("/cleanup")
def cleanup_storage(
    request: CleanupRequest | None = None,
    token_data: TokenData = Depends(get_current_user),
):
    """Remove jobs older than the retention window and their storage artifacts."""
    req = request or CleanupRequest()
    return storage.cleanup_expired_jobs(
        retention_days=req.retention_days,
        dry_run=req.dry_run,
    )