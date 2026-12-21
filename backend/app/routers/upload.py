from fastapi import APIRouter, UploadFile, File, HTTPException
from time import perf_counter
from app.agents.file_processor import process_file
from app.core.job_manager_file import create_job, save_job_trace
from app.core.config import settings
from app.core import flow as flow_trace
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, traced
import uuid

router = APIRouter()


def _trace_upload_inputs(inputs: dict) -> dict:
    file = inputs.get("file")
    return {
        "filename": getattr(file, "filename", None),
        "content_type": getattr(file, "content_type", None),
    }


@traced(name="api.upload", run_type="chain", process_inputs=_trace_upload_inputs)
async def _upload_and_process(file: UploadFile, job_id: str, content: bytes):
    add_trace_tags("api", "upload")
    add_trace_metadata(job_id=job_id, filename=file.filename, size_bytes=len(content))

    process_file(job_id, content, file.filename)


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

    # Start the root run for this analysis flow. Every later request
    # (analyze, approve-cleaning, charts, insights, chat) attaches to it.
    # The root stays open until the flow is finalised (insights ready or a
    # fatal error), because LangSmith allows only one update per run.
    flow = flow_trace.start_job_flow(job_id, filename=file.filename, size_bytes=len(content))
    started = perf_counter()
    try:
        with flow_trace.bind(flow):
            await _upload_and_process(file=file, job_id=job_id, content=content)
    except Exception as exc:
        flow_trace.note_stage_duration(flow, "upload", elapsed_ms(started))
        flow_trace.finalize(
            flow,
            outputs={"job_id": job_id, "filename": file.filename, "status": "upload_failed"},
            metadata={"stage": "upload_failed", "last_error": str(exc)},
            error=str(exc),
        )
        if flow:
            save_job_trace(job_id, flow)
        raise

    flow_trace.note_stage_duration(flow, "upload", elapsed_ms(started))
    if flow:
        save_job_trace(job_id, flow)

    return {
        "job_id": job_id,
        "message": "File uploaded and processed successfully"
    }
