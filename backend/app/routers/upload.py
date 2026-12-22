from fastapi import APIRouter, UploadFile, File, HTTPException, Depends
from pydantic import BaseModel
from pathlib import PurePosixPath
from time import perf_counter
from app.agents.file_processor import process_file, process_files
from app.core.job_manager_file import (
    create_job,
    get_job,
    save_job_relationships,
    save_job_trace,
)
from app.core.multi_table import build_schema, expand_uploads
from app.core.config import settings
from app.core.security import (
    TokenData,
    current_user_key,
    ensure_record_access,
    get_current_user,
)
from app.core import flow as flow_trace
from app.core.tracing import add_trace_metadata, add_trace_tags, elapsed_ms, traced
import uuid

router = APIRouter()


class RelationshipDecision(BaseModel):
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    confirmed: bool = True


class RelationshipsUpdateRequest(BaseModel):
    relationships: list[RelationshipDecision]


def _trace_upload_inputs(inputs: dict) -> dict:
    file = inputs.get("file")
    return {
        "filename": getattr(file, "filename", None),
        "content_type": getattr(file, "content_type", None),
    }


def _trace_upload_files_inputs(inputs: dict) -> dict:
    return {"files": [getattr(file, "filename", None) for file in inputs.get("files") or []]}


@traced(name="api.upload", run_type="chain", process_inputs=_trace_upload_inputs)
async def _upload_and_process(file: UploadFile, job_id: str, content: bytes):
    add_trace_tags("api", "upload")
    add_trace_metadata(job_id=job_id, filename=file.filename, size_bytes=len(content))

    process_file(job_id, content, file.filename)


@traced(name="api.upload_files", run_type="chain", process_inputs=_trace_upload_files_inputs)
async def _upload_files_and_process(job_id: str, items: list[tuple[str, bytes]]):
    add_trace_tags("api", "upload", "multi")
    add_trace_metadata(job_id=job_id, file_count=len(items), filenames=[name for name, _ in items])

    process_files(job_id, items)


@router.post("")
async def upload_file(file: UploadFile = File(...), token_data: TokenData = Depends(get_current_user)):
    if not file.filename.endswith((".csv", ".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="Only CSV and Excel files supported")

    job_id = str(uuid.uuid4())
    content = await file.read()

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail=f"File too large. Maximum size is {settings.MAX_UPLOAD_SIZE_MB} MB")

    owner = current_user_key(token_data)
    create_job(job_id, user_id=owner)

    # Start the root run for this analysis flow. Every later request
    # (analyze, approve-cleaning, charts, insights, chat) attaches to it.
    # The root stays open until the flow is finalised (insights ready or a
    # fatal error), because LangSmith allows only one update per run.
    flow = flow_trace.start_job_flow(job_id, filename=file.filename, size_bytes=len(content))
    if flow:
        flow = flow_trace.add_metadata(flow, user_id=owner)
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


@router.post("/multi")
async def upload_multiple_files(files: list[UploadFile] = File(...), token_data: TokenData = Depends(get_current_user)):
    """Upload several tables at once, including folder selections and .zip archives."""
    if not files:
        raise HTTPException(status_code=400, detail="No files provided")

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    raw: list[tuple[str, bytes]] = []
    for upload in files:
        name = PurePosixPath((upload.filename or "").replace("\\", "/")).name
        if not name:
            raise HTTPException(status_code=400, detail="One of the uploaded files has no filename")
        content = await upload.read()
        if len(content) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File {name} too large. Maximum size is {settings.MAX_UPLOAD_SIZE_MB} MB",
            )
        raw.append((name, content))

    try:
        items = expand_uploads(raw, max_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = str(uuid.uuid4())
    owner = current_user_key(token_data)
    create_job(job_id, user_id=owner)

    total_bytes = sum(len(content) for _, content in items)
    filename_label = items[0][0] if len(items) == 1 else f"{items[0][0]} +{len(items) - 1} more"
    flow = flow_trace.start_job_flow(job_id, filename=filename_label, size_bytes=total_bytes)
    if flow:
        flow = flow_trace.add_metadata(flow, user_id=owner)
    started = perf_counter()
    try:
        with flow_trace.bind(flow):
            await _upload_files_and_process(job_id=job_id, items=items)
    except Exception as exc:
        flow_trace.note_stage_duration(flow, "upload", elapsed_ms(started))
        flow_trace.finalize(
            flow,
            outputs={"job_id": job_id, "filename": filename_label, "status": "upload_failed"},
            metadata={"stage": "upload_failed", "last_error": str(exc)},
            error=str(exc),
        )
        if flow:
            save_job_trace(job_id, flow)
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise

    flow_trace.note_stage_duration(flow, "upload", elapsed_ms(started))
    if flow:
        save_job_trace(job_id, flow)

    job = get_job(job_id) or {}
    schema = build_schema(job.get("data") or {})
    return {
        "job_id": job_id,
        "message": f"{len(schema['tables'])} tables uploaded and processed successfully",
        "tables": schema["tables"],
        "relationships": schema["relationships"],
    }


@router.get("/jobs/{job_id}/schema")
def get_job_schema(job_id: str, token_data: TokenData = Depends(get_current_user)):
    """Return the table registry and inferred relationships for a job."""
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    ensure_record_access(job, token_data)
    return {"job_id": job_id, **build_schema(job["data"])}


@router.put("/jobs/{job_id}/relationships")
def update_job_relationships(
    job_id: str,
    request: RelationshipsUpdateRequest,
    token_data: TokenData = Depends(get_current_user),
):
    """Confirm or reject inferred relationships, or add user-defined ones."""
    job = get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise HTTPException(status_code=404, detail="Job not found")
    ensure_record_access(job, token_data)

    schema = build_schema(job["data"])
    table_columns = {table["name"]: set(table["columns"]) for table in schema["tables"]}
    relationships = [dict(rel) for rel in schema["relationships"]]
    by_key = {
        (rel["from_table"], rel["from_column"], rel["to_table"], rel["to_column"]): rel
        for rel in relationships
    }

    for decision in request.relationships:
        for table, column in (
            (decision.from_table, decision.from_column),
            (decision.to_table, decision.to_column),
        ):
            if table not in table_columns or column not in table_columns[table]:
                raise HTTPException(status_code=400, detail=f"Unknown column {table}.{column}")
        if decision.from_table == decision.to_table:
            raise HTTPException(status_code=400, detail="Self-referencing relationships are not supported")

        key = (decision.from_table, decision.from_column, decision.to_table, decision.to_column)
        existing = by_key.get(key)
        if existing is not None:
            existing["confirmed"] = decision.confirmed
        else:
            entry = {
                "from_table": decision.from_table,
                "from_column": decision.from_column,
                "to_table": decision.to_table,
                "to_column": decision.to_column,
                "confidence": 1.0,
                "reason": "Added by user",
                "confirmed": decision.confirmed,
            }
            relationships.append(entry)
            by_key[key] = entry

    if not save_job_relationships(job_id, relationships):
        raise HTTPException(status_code=404, detail="Job data not available")

    return {
        "job_id": job_id,
        "tables": schema["tables"],
        "relationships": relationships,
    }
