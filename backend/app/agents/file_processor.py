from app.celery_app import celery_app
from app.core.job_manager_file import (
    update_job_status,
    save_job_data,
)
from app.core.tracing import add_trace_metadata, add_trace_tags, traced
import pandas as pd
import io
from datetime import datetime


def _trace_file_inputs(inputs: dict) -> dict:
    """Keep raw file bytes out of the trace - only log lightweight metadata."""
    content = inputs.get("content") or b""
    return {
        "job_id": inputs.get("job_id"),
        "filename": inputs.get("filename"),
        "size_bytes": len(content) if hasattr(content, "__len__") else None,
    }


@celery_app.task(bind=True)
def process_file(self, job_id: str, content: bytes, filename: str):
    return _process_file(job_id=job_id, content=content, filename=filename)


@traced(name="upload.process_file", run_type="chain", process_inputs=_trace_file_inputs)
def _process_file(job_id: str, content: bytes, filename: str):
    try:
        add_trace_tags("upload", "file")
        add_trace_metadata(job_id=job_id, filename=filename, size_bytes=len(content))

        update_job_status(job_id, "processing", progress=10)

        if filename.endswith(".csv"):
            try:
                df = pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding="utf-8")
            except UnicodeDecodeError:
                df = pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding="latin-1")
        elif filename.endswith((".xlsx", ".xls")):
            df = pd.read_excel(io.BytesIO(content))
        else:
            raise ValueError("Unsupported file format")

        if df.empty or len(df.columns) == 0:
            raise ValueError("File is empty or has no readable data")

        update_job_status(job_id, "processing", progress=50)

     
        save_job_data(
            job_id,
            {
                "filename": filename,
                "data": df.to_dict(orient="list"),
                "columns": list(df.columns),
                "rows": len(df),
                "file_size": len(content),
                "uploaded_at": datetime.utcnow().isoformat(),
                "source": "file",
            },
        )

        add_trace_metadata(rows=len(df), columns=len(df.columns))
        update_job_status(job_id, "completed", progress=100)

    except Exception as e:
        update_job_status(job_id, "failed", progress=0)
        raise e
