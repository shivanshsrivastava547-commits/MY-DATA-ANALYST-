from app.celery_app import celery_app
from app.core.job_manager_file import (
    update_job_status,
    save_job_data,
)
from app.core.dq_engine import run_dq
from app.core.multi_table import build_job_data, logical_table_name
from app.core.tracing import add_trace_metadata, add_trace_tags, trace_stage, traced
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


def _trace_files_inputs(inputs: dict) -> dict:
    """Same lightweight trace view for multi-file uploads."""
    files = inputs.get("files") or []
    return {
        "job_id": inputs.get("job_id"),
        "files": [
            {"filename": filename, "size_bytes": len(content)}
            for filename, content in files
        ],
    }


def read_table(content: bytes, filename: str) -> pd.DataFrame:
    """Parse a CSV/Excel payload into a dataframe; shared by single and multi uploads."""
    lower = filename.lower()
    if lower.endswith(".csv"):
        try:
            df = pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding="utf-8")
        except UnicodeDecodeError:
            df = pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding="latin-1")
    elif lower.endswith((".xlsx", ".xls")):
        df = pd.read_excel(io.BytesIO(content))
    else:
        raise ValueError("Unsupported file format")

    if df.empty or len(df.columns) == 0:
        raise ValueError("File is empty or has no readable data")

    # Column names must be strings so JSON round-trips and table registry stay consistent.
    df.columns = [str(col) for col in df.columns]
    return df


@celery_app.task(bind=True)
def process_file(self, job_id: str, content: bytes, filename: str):
    return _process_file(job_id=job_id, content=content, filename=filename)


@celery_app.task(bind=True)
def process_files(self, job_id: str, files: list[tuple[str, bytes]]):
    return _process_files(job_id=job_id, files=files)


@traced(name="upload.process_file", run_type="chain", process_inputs=_trace_file_inputs)
def _process_file(job_id: str, content: bytes, filename: str):
    try:
        add_trace_tags("upload", "file")
        add_trace_metadata(job_id=job_id, filename=filename, size_bytes=len(content))

        update_job_status(job_id, "processing", progress=10)

        df = read_table(content, filename)

        update_job_status(job_id, "processing", progress=50)

        with trace_stage("dq.run"):
            dq_report = run_dq({logical_table_name(filename): df})
        add_trace_metadata(
            dq_issues=len(dq_report["issues"]),
            dq_high_severity=dq_report["summary"]["by_severity"].get("high", 0),
        )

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
            dq=dq_report,
        )

        add_trace_metadata(rows=len(df), columns=len(df.columns))
        update_job_status(job_id, "completed", progress=100)

    except Exception as e:
        update_job_status(job_id, "failed", progress=0)
        raise e


@traced(name="upload.process_files", run_type="chain", process_inputs=_trace_files_inputs)
def _process_files(job_id: str, files: list[tuple[str, bytes]]):
    try:
        add_trace_tags("upload", "multi_file")
        add_trace_metadata(
            job_id=job_id,
            file_count=len(files),
            total_bytes=sum(len(content) for _, content in files),
        )

        update_job_status(job_id, "processing", progress=10)
        loaded: list[tuple[str, bytes, pd.DataFrame]] = []
        total = max(len(files), 1)
        for index, (filename, content) in enumerate(files):
            try:
                df = read_table(content, filename)
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"Could not read {filename}: {exc}") from exc
            loaded.append((filename, content, df))
            update_job_status(job_id, "processing", progress=10 + int(70 * (index + 1) / total))

        payload = build_job_data(loaded)
        frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
        with trace_stage("dq.run"):
            dq_report = run_dq(frames, payload["relationships"])
        # save_job_data already marks the job completed at progress 100, so no
        # second read/write of the (potentially large) multi-table payload.
        save_job_data(job_id, payload, dq=dq_report)

        add_trace_metadata(
            tables=list(payload["tables"].keys()),
            primary_table=payload["primary_table"],
            rows=payload["rows"],
            columns=len(payload["columns"]),
            relationship_count=len(payload["relationships"]),
            dq_issues=len(dq_report["issues"]),
            dq_high_severity=dq_report["summary"]["by_severity"].get("high", 0),
        )
    except Exception as e:
        update_job_status(job_id, "failed", progress=0)
        raise e
