from fastapi import APIRouter, UploadFile, File, HTTPException
from app.agents.file_processor import process_file
from app.core.job_manager_file import create_job
from app.core.config import settings
import uuid

router = APIRouter()

@router.post("")
async def upload_file(file: UploadFile = File(...)):
    if not file.filename.endswith((".csv", ".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="Only CSV and Excel files supported")

    job_id = str(uuid.uuid4())
    content = await file.read()

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail=f"File too large. Maximum size is {settings.MAX_UPLOAD_SIZE_MB} MB")

   
    create_job(job_id)

   
    process_file(job_id, content, file.filename)

    return {
        "job_id": job_id,
        "message": "File uploaded and processed successfully"
    }
