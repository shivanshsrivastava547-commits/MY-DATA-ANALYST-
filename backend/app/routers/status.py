# app/routers/status.py
from fastapi import APIRouter, HTTPException, Depends
from app.core import job_manager_file as jm
from app.core.job_manager_file import get_status, get_analysis
from app.core.security import (
    TokenData,
    current_user_key,
    ensure_record_access,
    get_current_user,
)
from pathlib import Path
import json
from datetime import datetime

router = APIRouter()


@router.get("/job/{job_id}")
def get_job_status(job_id: str, token_data: TokenData = Depends(get_current_user)):
    job = jm.get_job_meta(job_id)
    if job is not None:
        ensure_record_access(job, token_data)
    status = get_status(job_id, entity_type="job")
    return status


@router.get("/analysis/{analysis_id}")
def get_analysis_status(analysis_id: str, token_data: TokenData = Depends(get_current_user)):
    analysis = get_analysis(analysis_id)
    if analysis is not None:
        ensure_record_access(analysis, token_data)
    status = get_status(analysis_id, entity_type="analysis")
    return status


@router.get("/analyses")
def list_recent_analyses(limit: int = 10, token_data: TokenData = Depends(get_current_user)):
    """List recent analyses for the authenticated user"""
    user_id = current_user_key(token_data)
    analyses = []
    jobs_dir = Path(jm.JOBS_DIR)

    if not jobs_dir.exists():
        return {"analyses": []}

    # Scan for analysis_* files
    for file_path in sorted(jobs_dir.glob("analysis_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # Only show analyses belonging to this user
            analysis_user_id = data.get("user_id")
            if analysis_user_id != user_id:
                continue

            analysis_id = file_path.stem.replace("analysis_", "")
            job_id = data.get("job_id", "")

            # Get job data for source info
            job_data = None
            if job_id:
                job_file = jobs_dir / f"{job_id}.json"
                if job_file.exists():
                    with open(job_file, 'r', encoding='utf-8') as f:
                        job_data = json.load(f).get("data", {})

            analysis = {
                "id": analysis_id,
                "name": f"Analysis - {job_data.get('filename', 'Unknown') if job_data else 'Unknown'}",
                "description": None,
                "source_type": job_data.get("source", "file") if job_data else "file",
                "source_name": job_data.get("filename", "Unknown") if job_data else "Unknown",
                "status": data.get("status", "unknown"),
                "created_at": datetime.fromtimestamp(file_path.stat().st_mtime).isoformat(),
                "updated_at": datetime.fromtimestamp(file_path.stat().st_mtime).isoformat(),
            }
            analyses.append(analysis)

            if len(analyses) >= limit:
                break
        except Exception as e:
            print(f"Error reading analysis {file_path}: {str(e)}")
            continue

    return {"analyses": analyses}